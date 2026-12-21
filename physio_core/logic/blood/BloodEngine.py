# ============================================================
# BloodEngine.py
# Compatible with:
# Circulation & Blood Physiology Configuration (cleaned v1.2)
# ============================================================

import time
import math
import yaml
from collections import defaultdict
from typing import Any, Dict, List

LN2 = math.log(2)

def clamp(x, lo, hi):
    return max(lo, min(hi, x))

class BloodEngine:
    def __init__(self, config: dict, state_store: Any = None):
        self.cfg = config
        self.state_store = state_store

        # ---------------- Runtime ----------------
        rt = self.cfg.get("runtime", {})
        self.max_dt = rt.get("max_dt_sec", 60.0)
        self.lazy_eval = rt.get("lazy_evaluation", True)

        self.last_update_ts = time.time()

        # When a caller drives simulated time explicitly through step(dt) (PhysioCore
        # does), read paths must not ALSO decay by wall-clock time: the same elapsed
        # interval was then applied twice per turn (once on read, once in step), halving
        # every effective half-life. Standalone use keeps the lazy wall-clock decay.
        self.wall_clock_decay = True

        # ---------------- Blood ------------------
        blood_cfg = self.cfg.get("blood", {"total_volume_ml": 5000})
        self.total_blood_ml = float(blood_cfg["total_volume_ml"])

        # ---------------- Flow -------------------
        flow_cfg = self.cfg.get("flow", {"base_cardiac_output_ml_sec": 80.0, "safety": {"min_flow_ml_sec": 40.0, "max_flow_ml_sec": 300.0}})
        self.base_flow_ml_sec = float(flow_cfg["base_cardiac_output_ml_sec"])
        self.min_flow = flow_cfg["safety"]["min_flow_ml_sec"]
        self.max_flow = flow_cfg["safety"]["max_flow_ml_sec"]

        # ---------------- Hormone Transport ------
        ht = self.cfg.get("hormone_transport", {"distribution_volume_ml": 3000, "clearance": {"clearance_flow_coupling": False}})
        self.dist_volume_ml = ht["distribution_volume_ml"]
        self.dist_volume_ml = ht["distribution_volume_ml"]
        self.clearance_cfg = ht["clearance"]
        
        # Digestion / Uptake Delay (RIS Config Activation)
        # digestion_delay_ms is optional; 0 when the blood config does not set it.
        self.digestion_delay_sec = float(self.cfg.get("digestion_delay_ms", 0.0)) / 1000.0
        self.influx_queue = [] # List of (release_time, hormone_id, mass_pg)

        # ---------------- Safety ----------------
        safety_cfg = self.cfg.get("safety", {}).get("concentration", {"min_floor": 0.0, "max_cap": 10000.0})
        self.conc_min = float(safety_cfg["min_floor"])
        self.conc_max = float(safety_cfg["max_cap"])

        # ---------------- Plasma State ----------
        self.plasma = defaultdict(float)          # hormone_id -> concentration
        self.last_decay_ts = defaultdict(lambda: time.time())

        # injected externally
        self.hormone_specs = {}

        # Dashboard streaming
        self.CORE_HORMONES = [
            "ESC_H01_ADRENALINE",
            "ESC_H02_CORTISOL",
            "ESC_H05_DOPAMINE",
            "ESC_H06_SEROTONIN",
            "ESC_H09_OXYTOCIN"
        ]

    # ========================================================
    # External Setup
    # ========================================================
    @staticmethod
    def resolve_baseline(spec: dict) -> float:
        """Resting plasma level for a hormone spec (pg/mL, as the engine treats all units).

        Explicit `baseline`, else `ranges.min`, else `ranges.basal`. Plasma starts here,
        and PhysioCore sizes basal secretion so this is also the equilibrium level.
        """
        ranges = spec.get("ranges", {}) or {}
        baseline = spec.get("baseline", ranges.get("min", ranges.get("basal", 0.0)))
        if isinstance(baseline, dict):
            baseline = list(baseline.values())[0] if baseline else 0.0
        elif isinstance(baseline, list):
            baseline = baseline[0] if baseline else 0.0
        try:
            return float(baseline)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def resolve_peak(spec: dict) -> float:
        """Highest physiological level the spec documents (pg/mL as the engine treats all
        units): the largest of ranges.max / morning_max / night_max / day_max, else 0.0."""
        ranges = spec.get("ranges", {}) or {}
        peaks = []
        for key in ("max", "morning_max", "night_max", "day_max"):
            try:
                peaks.append(float(ranges[key]))
            except (KeyError, TypeError, ValueError):
                continue
        return max(peaks) if peaks else 0.0

    def decay_constant(self, h_id: str, flow: float = None) -> float:
        """Per-second elimination constant k for a hormone (0.0 if it has no spec)."""
        spec = self.hormone_specs.get(h_id)
        if not spec:
            return 0.0
        physical = spec.get("physical", {})
        if isinstance(physical, dict):
            half_life = float(physical.get("half_life_sec", 300.0))
        else:
            half_life = float(spec.get("half_life_sec", 300.0))
        k = LN2 / max(1.0, half_life)
        if self.clearance_cfg.get("clearance_flow_coupling", False):
            flow_norm = clamp((flow if flow is not None else self.base_flow_ml_sec) / self.base_flow_ml_sec, 0.5, 4.0)
            k *= flow_norm
        return k

    def load_hormone_specs(self, hormone_specs: dict):
        """
        hormone_specs[hormone_id] = {
            "baseline": float,
            "half_life_sec": float,
            "ranges": {"min": ..., "basal": ...}
        }
        """
        self.hormone_specs = hormone_specs
        now = time.time()

        for h_id, spec in hormone_specs.items():
            # Support explicit 'baseline' or fallback to ranges (min/basal)
            self.plasma[h_id] = self.resolve_baseline(spec)
            self.last_decay_ts[h_id] = now

    # ========================================================
    # Core Update
    # ========================================================
    def step(self, dt: float, flow_factor: float = 1.0, production_pg_sec: Dict[str, float] = None):
        """
        dt: time delta in seconds
        flow_factor: external modifier
        production_pg_sec: continuous secretion per hormone (pg/s) over this dt. It is
            integrated together with elimination, c' = c*e^(-k*dt) + (P/V/k)*(1-e^(-k*dt)),
            so a rate sized as k*baseline*V holds the level at baseline for ANY dt. Adding
            the mass as a lump before decay under-shoots badly once dt approaches the
            half-life (a long gap between turns).
        """
        now = time.time()
        self.last_update_ts = now

        # ---- clamp flow ----
        eff_flow = clamp(
            self.base_flow_ml_sec * flow_factor,
            self.min_flow,
            self.max_flow
        )

        # ---- passive decay ----
        for h_id in list(self.plasma.keys()):
            self._apply_decay_with_dt(h_id, now, eff_flow, dt)
            
        # ---- continuous production (basal secretion) ----
        if production_pg_sec and dt > 0:
            for h_id, rate in production_pg_sec.items():
                if h_id not in self.plasma or rate <= 0:
                    continue
                k = self.decay_constant(h_id, eff_flow)
                if k > 0:
                    gain = (rate / self.dist_volume_ml) / k * (1.0 - math.exp(-k * dt))
                else:
                    gain = (rate / self.dist_volume_ml) * dt
                self.plasma[h_id] = clamp(self.plasma[h_id] + gain, self.conc_min, self.conc_max)

        # ---- Process Influx Queue (Digestion) ----
        remaining_queue = []
        for release_ts, h_id, mass in self.influx_queue:
            if now >= release_ts:
                self.apply_hormone_influx(h_id, mass)
            else:
                remaining_queue.append((release_ts, h_id, mass))
        self.influx_queue = remaining_queue

        return {
            "timestamp": now,
            "effective_flow_ml_sec": eff_flow,
            "plasma": dict(self.plasma)
        }

    def update(self, flow_factor: float = 1.0):
        """Legacy / BG loop update"""
        now = time.time()
        dt = clamp(now - self.last_update_ts, 0.0, self.max_dt)
        return self.step(dt, flow_factor)

    # ========================================================
    # Hemodynamics (Blood Pressure)
    # ========================================================
    def compute_hemodynamics(self, eff_flow_ml_sec: float, bpm: float,
                             ans_state: dict, adrenaline_pg_ml: float) -> dict:
        """
        Derive live blood pressure (systolic/diastolic/MAP) from real hemodynamics.

        MAP rises with sympathetic tone + adrenaline (vasoconstriction) and cardiac
        output; pulse pressure comes from stroke volume / arterial compliance, widened
        by heart rate. Inputs already exist at runtime:
          - eff_flow_ml_sec: live cardiac output (BloodEngine.step -> effective_flow_ml_sec)
          - compartment resistance/compliance and stroke_volume from self.cfg
          - ans_state (sympathetic/parasympathetic) and adrenaline plasma level

        NOTE: the calibration constants below are PROVISIONAL (build-to-measure, like
        8-8-8 / H6) and should be promoted to config once tuned against data.
        """
        comp = self.cfg.get("compartments", {})
        hemo = self.cfg.get("hemodynamics", {})

        co_ml_sec = clamp(float(eff_flow_ml_sec), 1.0, 400.0)
        co_norm = clamp(co_ml_sec / 80.0, 0.6, 1.8)  # relative to ~80 ml/sec resting CO

        symp = float(ans_state.get("sympathetic", 0.5))
        para = float(ans_state.get("parasympathetic", 0.5))
        adr_boost = clamp(adrenaline_pg_ml / 200.0, 0.0, 1.0)

        # Mean Arterial Pressure (additive model; neutral ANS ~0.5 -> ~117/75)
        map_mmhg = clamp(
            82.0 + (symp * 26.0) - (para * 12.0) + (adr_boost * 16.0) + ((co_norm - 1.0) * 12.0),
            40.0, 180.0
        )

        # Pulse pressure from stroke volume / arterial compliance, widened by HR
        sv_ml = float(hemo.get("stroke_volume_ml", 70.0))
        art_compliance = float(comp.get("arterial", {}).get("compliance", 1.5))
        hr_factor = clamp(bpm / 70.0, 0.6, 2.2)
        pulse_pressure = clamp(
            (sv_ml / max(0.1, art_compliance)) * 0.9 * hr_factor,
            20.0, 90.0
        )

        systolic = clamp(map_mmhg + (2.0 * pulse_pressure / 3.0), 60.0, 220.0)
        diastolic = clamp(map_mmhg - (pulse_pressure / 3.0), 30.0, 140.0)

        return {
            "bp": f"{int(round(systolic))}/{int(round(diastolic))}",
            "systolic_mmhg": round(systolic, 1),
            "diastolic_mmhg": round(diastolic, 1),
            "map_mmhg": round(map_mmhg, 1),
            "pulse_pressure_mmhg": round(pulse_pressure, 1),
        }

    # ========================================================
    # Plasma protein binding (free vs bound hormone)
    # ========================================================
    _BINDING_ESC = {
        "testosterone": "ESC_H06_TESTOSTERONE",
        "cortisol": "ESC_H02_CORTISOL",
        "estrogen": "ESC_H07_ESTROGEN",
    }

    def compute_binding(self, plasma: dict = None) -> dict:
        """
        Free vs protein-bound fraction for hormones carried by plasma proteins.

        free_fraction = 1 / (1 + [albumin]/albumin_kd + [specific]/specific_kd)
        (simplified law-of-mass-action; config values in `plasma_proteins` / `binding`
        are PROVISIONAL/abstract — promote/tune later, same build-to-measure stance as BP.)

        Reads `self.cfg["plasma_proteins"]` (albumin/shbg/cbg) and `self.cfg["binding"]`.
        """
        plasma = self.plasma if plasma is None else plasma
        proteins = self.cfg.get("plasma_proteins", {})
        binding = self.cfg.get("binding", {})

        def _conc(d):
            if isinstance(d, dict):
                for v in d.values():
                    try:
                        return float(v)
                    except (TypeError, ValueError):
                        continue
            try:
                return float(d)
            except (TypeError, ValueError):
                return 0.0

        albumin = _conc(proteins.get("albumin", 4.0))
        out = {}
        for hormone, kds in binding.items():
            if not isinstance(kds, dict):
                continue
            alb_kd = float(kds.get("albumin_kd", 1.0)) or 1.0
            # specific carrier = the non-albumin *_kd key (e.g. shbg_kd -> shbg)
            spec_name = next((k[:-3] for k in kds if k.endswith("_kd") and k != "albumin_kd"), None)
            spec_conc = _conc(proteins.get(spec_name, 0.0)) if spec_name else 0.0
            spec_kd = (float(kds.get(f"{spec_name}_kd", 1.0)) if spec_name else 1.0) or 1.0

            free_frac = 1.0 / (1.0 + (albumin / alb_kd) + (spec_conc / spec_kd))
            total = float(plasma.get(self._BINDING_ESC.get(hormone, ""), 0.0))
            free = total * free_frac
            out[hormone] = {
                "free_pct": round(free_frac * 100.0, 1),
                "free": round(free, 2),
                "bound": round(total - free, 2),
                "total": round(total, 2),
            }
        return out

    # ========================================================
    # Hormone Influx (from organs)
    # ========================================================
    def apply_hormone_influx(self, hormone_id: str, mass_pg: float):
        """
        Inject hormone mass into blood plasma.
        """
        now = time.time()
        self._apply_decay(hormone_id, now, flow=self.base_flow_ml_sec)

        delta_conc = mass_pg / self.dist_volume_ml
        self.plasma[hormone_id] += delta_conc

        self.plasma[hormone_id] = clamp(
            self.plasma[hormone_id],
            self.conc_min,
            self.conc_max
        )

    def apply_delayed_influx(self, hormone_id: str, mass_pg: float, delay_sec: float = None):
        """
        Schedule a hormone influx after a delay (e.g. oral ingestion).
        Uses config 'digestion_delay_ms' as default base if delay_sec not provided.
        """
        if delay_sec is None:
            delay_sec = self.digestion_delay_sec
            
        release_time = time.time() + delay_sec
        self.influx_queue.append((release_time, hormone_id, mass_pg))

    # ========================================================
    # Read API
    # ========================================================
    def get_concentrations(self) -> Dict[str, float]:
        """
        Return all hormone concentrations after decay update.
        """
        now = time.time()
        for h_id in list(self.plasma.keys()):
            self._apply_decay(h_id, now, flow=self.base_flow_ml_sec)
        return dict(self.plasma)

    def read_hormone(self, hormone_id: str) -> float:
        now = time.time()
        self._apply_decay(hormone_id, now, flow=self.base_flow_ml_sec)
        return float(self.plasma.get(hormone_id, 0.0))

    # ========================================================
    # Persistence (PhysioCore state save/load)
    # ========================================================
    def get_state(self) -> Dict[str, Any]:
        """Plasma concentrations only. influx_queue and per-hormone decay
        timestamps are short-lived bookkeeping that correctly re-establish
        themselves from the next step() call; not worth persisting."""
        return {"plasma": dict(self.plasma)}

    def load_state(self, state: Dict[str, Any]):
        for h_id, level in (state.get("plasma") or {}).items():
            try:
                self.plasma[h_id] = float(level)
            except (TypeError, ValueError):
                continue

    # ========================================================
    # Internal: Decay / Clearance
    # ========================================================
    def _apply_decay(self, hormone_id: str, now: float, flow: float):
        if not self.wall_clock_decay:
            return
        last_ts = self.last_decay_ts[hormone_id]
        dt = now - last_ts
        self._apply_decay_with_dt(hormone_id, now, flow, dt)

    def _apply_decay_with_dt(self, hormone_id: str, now: float, flow: float, dt: float):
        spec = self.hormone_specs.get(hormone_id)
        if not spec:
            return
        
        if dt <= 0:
            return

        # Handle physical/half_life_sec or half_life_sec directly
        physical = spec.get("physical", {})
        if isinstance(physical, dict):
            half_life = float(physical.get("half_life_sec", 300.0))
        else:
            half_life = float(spec.get("half_life_sec", 300.0))
            
        # ---- clearance rate ----
        # Base decay constant k
        k = LN2 / max(1.0, half_life)

        # optional: flow-coupled clearance (Active Clearance)
        if self.clearance_cfg.get("clearance_flow_coupling", False):
            # As blood flow increases, clearance rate k increases
            flow_norm = clamp(flow / self.base_flow_ml_sec, 0.5, 4.0)
            k *= flow_norm

        current = self.plasma[hormone_id]

        # ---- PURE EXPONENTIAL DECAY ----
        # No more baseline target here. We decay strictly toward 0.0.
        # Homeostasis is now achieved by Basal Production in the Gland layer.
        if current > 0:
            current = current * math.exp(-k * dt)
        
        # Micro-floor for stability
        if current < self.conc_min:
            current = self.conc_min

        self.plasma[hormone_id] = clamp(
            current,
            self.conc_min,
            self.conc_max
        )
        self.last_decay_ts[hormone_id] = now
