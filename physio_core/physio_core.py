"""
PhysioCore (Independent Version: 2.5.0)

Role:
- Orchestrate full physiological loop
- Glue layer between:
  Endocrine → Blood → Receptor → Reflex → Autonomic

STRICT RULES:
- No cognition
- No memory
- No persona logic
- **STRUCTURAL LOCK**: This system uses a dedicated `logic/` directory structure. DO NOT refactor into Module/Node hierarchy.
"""

import copy
import json
import math
import numbers
import os
import yaml
from pathlib import Path
from datetime import datetime, timedelta
from typing import Dict, Any, List, Union, Optional
from ._log import info, warn
from .bus import BUS_PHYSICAL, SYSTEM_PHYSIO

# --- Endocrine ---
from .logic.endocrine.EndocrineController import EndocrineController
from .logic.endocrine.HPARegulator import HPARegulator
from .logic.endocrine.CircadianController import CircadianController
from .logic.endocrine.glands import EndocrineGland

# --- Blood ---
from .logic.blood.BloodEngine import BloodEngine

# --- Receptor ---
from .logic.receptor.ReceptorEngine import ReceptorEngine

# --- Reflex ---
from .logic.reflex.FastReflexEngine import FastReflexEngine

# --- Autonomic ---
from .logic.autonomic.AutonomicResponseEngine import AutonomicResponseEngine

# --- Vitals (New) ---
from .logic.vitals.VitalsEngine import VitalsEngine


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def require_finite(section):
    """Raise ValueError unless `section` is a (nested) dict of finite numbers."""
    if not isinstance(section, dict):
        raise ValueError(f"expected an object, found {type(section).__name__}")
    for key, value in section.items():
        if isinstance(value, dict):
            require_finite(value)
        elif not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{key} is not a finite number: {value!r}")


def finite_seconds(name, value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number of seconds, not {value}")
    return value


class PhysioCore:
    """
    Full physiological pipeline controller

    base_path: folder the body is saved under and resumed from. Without it the body
        lives in memory only and nothing is written.
    tenant_id: name of a separate body under the same base_path (one plain folder name).
    """

    # Format of the state file; a file with a higher number is left alone.
    STATE_VERSION = 1
    # Where versions before 2.5.0 saved the body when base_path was not given.
    LEGACY_BASE_PATH = Path(__file__).resolve().parent.parent

    def __init__(
        self,
        config_path: str,
        state_store: Any = None,
        bus: Any = None,
        base_path: Optional[Path] = None,
        tenant_id: Optional[str] = None,
    ):
        self.state_store = state_store
        self.bus = bus
        self.config_path = config_path
        self.base_path = Path(base_path) if base_path is not None else None
        # [Persistence] state_ownership: physio_core_state.json (registry). PhysioCore
        # previously had no _save_state/_load_state at all - every restart rebuilt
        # gland states, plasma, receptor sensitisation and the HPA integrators from
        # config defaults, discarding whatever biological history the organism had
        # accumulated. Default (tenant_id=None) stays ONE shared file - a single
        # continuous body. An opt-in tenant_id instead nests state under its own
        # subdirectory, so separate bodies never share history.
        # No base_path means no file at all: an implicit location (it used to be the
        # folder holding the package) is shared by every program in the environment.
        self.state_file = (
            self._state_path(self.base_path, tenant_id) if self.base_path is not None else None)
        self._legacy_state_file = self._state_path(self.LEGACY_BASE_PATH, tenant_id)
        # Real elapsed time between reactive ticks (see _compute_reactive_dt). None
        # until the first tick this process, or restored from a persisted state.
        self._last_tick_at: Optional[datetime] = None
        # Opt-in observer (trace console): callable(dict) per emitted tick; None = off.
        self.trace_sink = None

        # Bus subscription (signal-first)
        # NOTE: BUS_PHYSICAL / SYSTEM_PHYSIO are imported at module scope because
        # _run_tick() publishes with them too.
        if self.bus:
            info(f"Subscribing to channel: {BUS_PHYSICAL}")
            self.bus.subscribe(BUS_PHYSICAL, self._handle_bus_signal,
                                system_id=SYSTEM_PHYSIO)

        # 1. Load Unified Config
        info(f"Loading config: {config_path}")
        with open(config_path, encoding='utf-8') as f:
            self.config = yaml.safe_load(f)
        
        # 2. Extract Subsystem Configs
        subsystems = self.config.get("subsystems", {})
        self.blood_cfg = subsystems.get("blood", {})
        self.autonomic_cfg = subsystems.get("autonomic", {})
        self.reg_cfg = subsystems.get("endocrine_regulation", {})
        self.receptor_cfg = subsystems.get("receptors", {}) # Used for receptors
        self.reflex_cfg = subsystems.get("reflex", {})      # Used for reflexes
        
        # 3. Load External Hormone Specs
        spec_path_str = self.config.get("model_parameters", {}).get("hormone_specs", "hormone_spec_ml.yaml")
        # Resolve relative to main config
        base_dir = Path(config_path).parent
        spec_full_path = base_dir / spec_path_str
        
        with open(spec_full_path, encoding='utf-8') as f:
            self.endo_cfg = yaml.safe_load(f)

        # Streaming definitions
        self.CORE_HORMONES = [
            "ESC_H01_ADRENALINE",
            "ESC_H02_CORTISOL",
            "ESC_N02_DOPAMINE",
            "ESC_N03_SEROTONIN",
            "ESC_H04_OXYTOCIN"
        ]

        # --------------------------------------------------
        # Build Endocrine & Calibrate Basals
        # --------------------------------------------------
        import math
        LN2 = math.log(2)
        dist_vol = float(self.blood_cfg.get("hormone_transport", {}).get("distribution_volume_ml", 5000))
        
        gland_data = self.endo_cfg.get("chemical_specs", {}) # Hormone Spec has 'chemical_specs' root
        # Fallback to old keys just in case
        if not gland_data:
             gland_data = self.endo_cfg.get("glands", {})

        glands = {}
        self.gland_basal_rates = {}

        for h_id, spec in gland_data.items():
            gland = EndocrineGland(h_id, spec)
            gland.surge_mode = str(self.config.get("global", {}).get("surge_mode", "legacy"))
            gland.surge_fraction = float(self.config.get("global", {}).get("surge_fraction", 0.40))
            glands[h_id] = gland
            
            # Basal secretion is sized after the BloodEngine exists (it owns the
            # distribution volume and the resting level); see below.

        # --------------------------------------------------
        # RIS UPDATE: Stimulus Mapping (Activate Ghost Keys)
        # --------------------------------------------------
        self.stimulus_map: Dict[str, List[tuple]] = {} # trigger -> [(h_id, weight), ...]
        for h_id, spec in gland_data.items():
            mappings = spec.get("stimulus_mapping", {})
            for trigger, weight in mappings.items():
                if trigger not in self.stimulus_map:
                    self.stimulus_map[trigger] = []
                self.stimulus_map[trigger].append((h_id, float(weight)))
        
        info(f"Mapped {len(self.stimulus_map)} stimulus triggers.")

        self.endocrine = EndocrineController(glands)
        # NOTE: glands deliberately keep basal_rate_pg_sec = 0. Basal secretion used to be
        # applied twice - drawn from gland inventory here AND as a free influx in
        # PhysioCore - and the inventory draw (e.g. adrenaline 192 pg/s against a 1500 pg
        # inventory) emptied every gland in the first tick, leaving nothing for stimulated
        # release or the nerve surge. Basal is now a single continuous production term
        # (self.gland_basal_rates) integrated by BloodEngine.step; gland inventory is
        # reserved for stimulated release.

        self.hpa = HPARegulator(self.reg_cfg)
        self.circadian = CircadianController(self.reg_cfg)

        self.blood = BloodEngine(self.blood_cfg, state_store=self.state_store)
        self.blood.load_hormone_specs(gland_data)
        # PhysioCore drives time explicitly with step(dt); reads must not decay again.
        self.blood.wall_clock_decay = False

        # Basal production that exactly offsets elimination at the resting level:
        # P = k * baseline * V. Hormones with no explicit `baseline` rest at their
        # initial plasma level (ranges.min), the same value BloodEngine starts them at;
        # before, those 18 hormones started there and then decayed toward zero.
        self.gland_basal_rates = {}
        for h_id, spec in gland_data.items():
            k = self.blood.decay_constant(h_id)
            self.gland_basal_rates[h_id] = k * BloodEngine.resolve_baseline(spec) * self.blood.dist_volume_ml
        
        # Gland magnitude calibration (see global.gland_scaling in PhysioCore_configs.yaml).
        self.time_model = str(self.config.get("global", {}).get("time_model", "legacy"))
        self.stimulus_combination = str(self.config.get("global", {}).get("stimulus_combination", "net"))
        self.gland_scaling_mode = str(self.config.get("global", {}).get("gland_scaling", "pool_relative"))
        self.gland_pool_scale = {h_id: 1.0 for h_id in glands}
        if self.gland_scaling_mode == "pool_relative":
            self._calibrate_glands_to_pool(gland_data)

        # Receptor Engine needs config format it expects
        # We might need to wrap it if it expects root structure
        # Assuming ReceptorEngine handles the dict fragment:
        self.receptor = ReceptorEngine(self.receptor_cfg)
        self.receptor_scaling_mode = str(self.config.get("global", {}).get("receptor_scaling", "spec_relative"))
        self.receptor_kd_scale = {}
        if self.receptor_scaling_mode == "spec_relative":
            self._calibrate_receptors_to_range(gland_data)
        self._build_activation_reference(gland_data)

        self.reflex = FastReflexEngine(self.reflex_cfg)
        self.autonomic = AutonomicResponseEngine(self.autonomic_cfg)

        self._known_triggers = (
            set(self.stimulus_map) | set(glands)
            | set(self.hpa.hpa["dynamics"].get("hypothalamus", {}).get("input", {}))
            | {path.get("stimulus_type") for path in self.reflex.pathways}
        )
        self._warned = set()  # stimulus problems already reported

        # --- Vitals Integration ---
        self.vitals = VitalsEngine(subsystems.get("vitals", {}))
        self._last_hemo = {}        # last computed blood pressure / hemodynamics
        self._last_binding = {}     # last computed free-vs-bound hormone fractions
        self._last_regulation = {}  # last HPA cascade + circadian phase readout

        # Circadian set-points: the daily curve of each hormone's resting level. The
        # body's rest, the basal production that holds it and the activation reference
        # all follow it, so a rested body is a fixed point at every hour.
        self._setpoint_base = {
            h_id: BloodEngine.resolve_baseline(gland_data[h_id])
            for h_id in self.circadian.setpoint_ids() if h_id in gland_data
        }
        self._setpoint_levels = {}
        # Where an undisturbed body would be: the set-point filtered through the same
        # half-life as the plasma. Plasma lags a moving set-point (cortisol after its
        # morning peak), and that lag must not read as activation, so the activation
        # reference follows this shadow, not the set-point itself.
        self._setpoint_rest = {}
        self._resumed = False

        # [Persistence] Resume from the last saved body, if one exists.
        self._load_state()
        if self._setpoint_base and not self._resumed:
            # A fresh body wakes at the set-point of the local time, not at the trough.
            for h_id, level in self._current_setpoints(datetime.now()).items():
                self.blood.plasma[h_id] = level
        for h_id in self._setpoint_base:
            self._setpoint_rest.setdefault(h_id, self.blood.plasma.get(h_id, 0.0))

        info("Pipeline initialized.")

    # CircadianController output names -> gland ids
    CIRCADIAN_KEYS = {
        "MEL": "ESC_H14_MELATONIN",
        "COR": "ESC_H02_CORTISOL",
        "GH": "ESC_H15_GROWTH_HORMONE",
    }

    @staticmethod
    def _state_path(base_path: Path, tenant_id: Optional[str] = None) -> Path:
        folder = base_path / "consciousness" / "state_memory"
        if tenant_id is not None:
            # One plain folder name: anything else could leave base_path or land on
            # another body (Windows drops trailing dots and spaces).
            if (not isinstance(tenant_id, str) or not tenant_id
                    or tenant_id[-1] in ". " or any(c in tenant_id for c in "/\\:\0")):
                raise ValueError(f"tenant_id must be one plain folder name, not {tenant_id!r}")
            folder = folder / tenant_id
        return folder / "physio_core_state.json"

    def known_triggers(self) -> set:
        """Every stimulus name this body reacts to (triggers and hormone ids)."""
        return set(self._known_triggers)

    def _warn_once(self, key, message):
        # Capped, so names made up by a caller cannot grow the set or flood the log.
        if key not in self._warned and len(self._warned) < 100:
            self._warned.add(key)
            warn(message)

    def _clean_stimuli(self, stimuli) -> Dict[str, float]:
        """The part of `stimuli` the body can use: known names, finite numbers, within
        [-1, 1]. One infinite value would otherwise turn the HPA integrators into NaN for
        good. Non-numeric values under other names are metadata and pass silently."""
        clean = {}
        for name, value in (stimuli.items() if isinstance(stimuli, dict) else ()):
            known = name in self._known_triggers
            number = isinstance(value, numbers.Real) and not isinstance(value, bool)
            if known and number and math.isfinite(value):
                clean[name] = clamp(float(value), -1.0, 1.0)
            elif known:
                self._warn_once((name, "value"), f"Ignored stimulus {name}={value!r}: not a finite number")
            elif number:
                self._warn_once(name, f"Ignored unknown stimulus {name!r}; see PhysioCore.known_triggers()")
        return clean

    def step(self, stimuli, zeitgebers, dt):
        dt = finite_seconds("dt", dt)
        now = datetime.now()
        # Any caller that advances the body (the 30 Hz dashboard loop included) owns that
        # span of time, so the next turn's recovery does not apply it a second time.
        self._last_tick_at = now
        
        # Multi-Stage Chunking: an emotional sequence is digested one beat at a time,
        # each beat landing on the body state the previous one produced.
        #
        # dt is SPLIT across the chunks rather than applied in full to each. Running a
        # full dt per chunk made total elapsed time depend on how finely the LLM chose
        # to divide the input: three chunks meant three times the decay and three times
        # the basal secretion for the same utterance.
        if isinstance(stimuli, list):
            chunks = [c for c in stimuli if isinstance(c, dict)] or [{}]
            slice_dt = dt / len(chunks)

            final_state = {}
            for chunk in chunks:
                 final_state = self._run_tick(chunk, zeitgebers, slice_dt, now)

            return final_state

        return self._run_tick(stimuli, zeitgebers, dt, now)

    def step_turn(self, chunks, zeitgebers, gap_sec: float, now=None):
        """One conversational turn as recover-then-event (global.time_model).

        Phase R: the body lives through the real gap since the last turn with no
        stimulus (hormones, glands, HPA, autonomic, vitals recover; circadian phase is
        sampled across the gap). It is advanced in silent sub-steps and published once
        with dt = gap so subscribers relax over the same time.
        Phase E: the message is a point event. Chunks share a short fixed reaction
        latency (`reaction_latency_sec`), NOT the measured LLM latency, so the body
        does not depend on the provider's speed. The tail of the response is recovered
        in the next turn's Phase R.
        """
        gap_sec = finite_seconds("gap_sec", gap_sec)
        cfg = self.config.get("global", {}).get("recovery", {})
        max_gap = float(cfg.get("max_gap_sec", 2592000.0))      # 30 days, numeric hygiene
        max_steps = int(cfg.get("max_substeps", 240))
        step_sec = float(cfg.get("substep_sec", 30.0))
        latency = float(self.config.get("global", {}).get("reaction_latency_sec", 5.0))

        now = now or datetime.now()
        gap = max(0.0, min(gap_sec, max_gap))
        if gap > 0.0:
            n = int(max(1, min(max_steps, -(-gap // step_sec))))
            h = gap / n
            for i in range(n):
                t = now - timedelta(seconds=gap - (i + 1) * h)
                last = i == n - 1
                self._run_tick({}, zeitgebers, h, t, emit=last, emit_dt=gap if last else None)

        chunk_list = [c for c in (chunks if isinstance(chunks, list) else [chunks]) if isinstance(c, dict)] or [{}]
        # The chunks are beats of one message: together they last one reaction latency,
        # however finely the message was split.
        slice_dt = latency / len(chunk_list)
        self._end_event()
        out = {}
        for chunk in chunk_list:
            out = self._run_tick(chunk, zeitgebers, slice_dt, now)
        return out

    def _run_tick(self, stimuli, zeitgebers, dt, now, emit=True, emit_dt=None):
        stimuli = self._clean_stimuli(stimuli)

        # 1. Endocrine Regulation (HPA/Circadian)
        plasma_snapshot = self.blood.get_concentrations()
        hpa_mod = self.hpa.step(stimuli, plasma_snapshot, dt, event_ref_sec=self._reaction_latency())
        circ_mod = self.circadian.step(zeitgebers, now)
        hpa_excess = 0.0
        if self.hpa.mode == "cascade":
            # The cascade modulates cortisol production (below); it is not a gland drive.
            hpa_excess = float(hpa_mod.pop(self.hpa.target_hormone, 0.0))
        self._setpoint_levels = self._current_setpoints(now)
        for h_id, level in self._setpoint_levels.items():
            rest = self._setpoint_rest.get(h_id, self.blood.plasma.get(h_id, level))
            decay = math.exp(-self.blood.decay_constant(h_id) * max(0.0, dt))
            self._setpoint_rest[h_id] = level + (rest - level) * decay
        # The circadian controller keys its output by short names (MEL/COR/GH) while
        # glands are keyed ESC_*; unmapped, EndocrineController never read it.
        circ_mod = {self.CIRCADIAN_KEYS.get(k, k): v for k, v in circ_mod.items()}
        
        # Positive (drive) and negative (suppression) contributions are kept apart so a
        # calming trigger in the same chunk cannot cancel a threat (see
        # global.stimulus_combination).
        pos_stim: Dict[str, float] = {}
        neg_stim: Dict[str, float] = {}

        def _add(h_id, value):
            bucket = pos_stim if value >= 0.0 else neg_stim
            bucket[h_id] = bucket.get(h_id, 0.0) + value

        for k in set(hpa_mod.keys()) | set(circ_mod.keys()):
            _add(k, hpa_mod.get(k, 0.0) + circ_mod.get(k, 0.0))

        # --------------------------------------------------
        # RIS UPDATE: Apply Direct Stimulus Mappings
        # --------------------------------------------------
        for stim_id, intensity in stimuli.items():
            if stim_id in self.stimulus_map:
                # Semantic trigger -> weighted hormone response
                for h_id, weight in self.stimulus_map[stim_id]:
                    _add(h_id, intensity * weight)
            elif stim_id in self.endocrine.glands:
                # Direct chemical impact (the `bio_impacts` channel). Previously
                # unreachable: bio_impacts was a nested dict that nothing unpacked.
                _add(stim_id, intensity)

        endo_stimuli = {}
        suppress = {}
        if self.stimulus_combination == "positive_part":
            # Glands are driven by the positive part only. Suppression of basal
            # production is what is left of the negative part after the drive, and
            # production never falls below (1 - max_basal_suppression) of basal.
            floor = -float(self.config.get("global", {}).get("max_basal_suppression", 0.7))
            for k in set(pos_stim) | set(neg_stim):
                pos = clamp(pos_stim.get(k, 0.0), 0.0, 1.0)
                neg = clamp(neg_stim.get(k, 0.0), -1.0, 0.0)
                endo_stimuli[k] = pos
                suppress[k] = max(floor, neg * (1.0 - pos))
        else:
            for k in set(pos_stim) | set(neg_stim):
                net = clamp(pos_stim.get(k, 0.0) + neg_stim.get(k, 0.0), -1.0, 1.0)
                endo_stimuli[k] = net
                suppress[k] = min(0.0, net)

        # 2. Vitals & Vagus Feedback
        # Vagus tone is derived from current vitals state
        vagus_inhibition = self.vitals.vagus_tone # 0.0 to 1.0
        
        # 3. Endocrine Production (With Inhibition)
        endo_out = self.endocrine.step(endo_stimuli, dt, inhibition=vagus_inhibition)
        for h_id, mass_pg in endo_out.get("released_pg", {}).items():
            self.blood.apply_hormone_influx(h_id, mass_pg)
        
        # ---- Basal secretion (continuous production, pg/s) ----
        # A negative stimulus suppresses basal secretion in proportion (-1.0 stops it), so
        # "lowers X" triggers act on the body. They used to be no-ops: glands ignore
        # negative drive, and a baseline clamp below pushed every level back up anyway.
        # How far a level can fall is bounded by its half-life - suppression stops
        # production, it does not delete hormone already in the blood.
        production = {
            h_id: rate * clamp(1.0 + suppress.get(h_id, 0.0), 0.0, 1.0)
            for h_id, rate in self.gland_basal_rates.items()
        }
        # Set-point hormones: production that exactly balances elimination at the
        # set-point level of the local time (k * level * V), so the plasma level follows
        # the daily curve with the hormone's own half-life, integrated across any gap.
        for h_id, level in self._setpoint_levels.items():
            k = self.blood.decay_constant(h_id)
            production[h_id] = k * level * self.blood.dist_volume_ml * clamp(
                1.0 + suppress.get(h_id, 0.0), 0.0, 1.0)
        if hpa_excess > 0.0 and self.hpa.target_hormone in production:
            production[self.hpa.target_hormone] *= self.hpa.production_multiplier(hpa_excess)

        # 4. Blood Transport (Coupled to Heart Rate)
        # We use vitals.bpm to drive flow
        hr_factor = self.vitals.bpm / 70.0 # Normal relative to 70 BPM
        flow_modifier = clamp(hr_factor, 0.5, 4.0)
        
        blood_out = self.blood.step(dt, flow_factor=flow_modifier, production_pg_sec=production)
        blood_levels = blood_out.get("plasma", {})

        # 4b. Plasma protein binding (free vs bound hormone)
        binding_state = self.blood.compute_binding(blood_levels)
        self._last_binding = binding_state

        # 5. Fast Reflex
        reflex_surges = self.reflex.calculate_surges(stimuli, self.endocrine.get_status_report(), dt)

        # 6. Receptor Transduction
        receptor_out = self.receptor.step(blood_levels, dt, reflex_surges)
        receptor_signals = receptor_out.get("signals", {})

        # 7. Autonomic Integration
        receptor_activation = self.compute_receptor_activation(receptor_signals)
        ans_state = self.autonomic.step(receptor_signals, reflex_surges, dt, activations=receptor_activation)
        
        # 8. Update Vitals for NEXT frame (Feedback Loop)
        adr = blood_levels.get("ESC_H01_ADRENALINE", 0.0)
        vitals_state = self.vitals.step(ans_state, adr, dt)

        # 8b. Hemodynamics: derive live blood pressure from CO x resistance
        hemo = self.blood.compute_hemodynamics(
            blood_out.get("effective_flow_ml_sec", self.blood.base_flow_ml_sec),
            self.vitals.bpm, ans_state, adr
        )
        vitals_state.update(hemo)
        self._last_hemo = hemo

        # 8c. Endocrine regulation readout (HPA cascade + circadian phase)
        regulation_state = {
            "hpa": self.hpa.get_readout(),
            "circadian": self.circadian.get_readout(
                now, zeitgebers if isinstance(zeitgebers, dict) else {}
            ),
        }
        self._last_regulation = regulation_state

        sink = getattr(self, "trace_sink", None)
        if emit and sink is not None:
            try:
                sink({
                    "endo_stimuli": dict(endo_stimuli), "suppress": dict(suppress),
                    "production_pg_s": dict(production), "hpa_excess": hpa_excess,
                    "released_pg": dict(endo_out.get("released_pg", {})),
                    "surge_pg": dict(endo_out.get("surge_pg", {})),
                    "reflex": dict(reflex_surges), "stimuli": dict(stimuli),
                    "dt": dt, "setpoint_levels": dict(self._setpoint_levels),
                    "flow_factor": flow_modifier,
                })
            except Exception:
                pass  # an observer must never change the body

        if not emit:
            # Silent recovery sub-step: the body advances, nothing is published or saved.
            return {
                "autonomic": ans_state, "blood": blood_levels, "signals": receptor_signals,
                "vitals": vitals_state, "binding": binding_state, "regulation": regulation_state,
            }

        # --- Broadcasting & Persistence ---
        physio_payload = {
            "autonomic": ans_state,
            "blood": blood_levels,
            "vitals": vitals_state,
            "binding": binding_state,
            "regulation": regulation_state,
            "receptor_signals": receptor_signals,
            "receptor_activation": receptor_activation,
            "dt": emit_dt if emit_dt is not None else dt,
            "timestamp": datetime.now().isoformat()
        }

        # 1. Publish to the bus
        if self.bus:
            self.bus.publish(BUS_PHYSICAL, physio_payload,
                              system_id=SYSTEM_PHYSIO)

        # 2. Optional legacy state-store hook (any object with set_active_state)
        if self.state_store:
            self.state_store.set_active_state("physio_state", physio_payload)

        # 3. Persist the body. Every tick, so a crash loses
        # at most one tick of biological history instead of everything since boot.
        self._save_state()

        return {
            "autonomic": ans_state,
            "blood": blood_levels,
            "signals": receptor_signals,
            "vitals": vitals_state,
            "binding": binding_state,
            "regulation": regulation_state
        }

    def get_snapshot(self) -> Dict[str, Any]:
        """The body's current state, as a copy: changing it does not change the body."""
        vitals_data = {
            "bpm": round(self.vitals.bpm, 1),
            "rpm": round(self.vitals.rpm, 1),
            "vagus_tone": round(self.vitals.vagus_tone, 2)
        }
        vitals_data.update(self._last_hemo)  # bp / systolic / diastolic / map
        return copy.deepcopy({
            "autonomic": self.autonomic.state,
            "blood": dict(self.blood.plasma),
            "vitals": vitals_data,
            "binding": self._last_binding,
            "regulation": self._last_regulation
        })

    def get_state(self) -> Dict[str, Any]:
        """Backward-compatible alias of get_snapshot()."""
        return self.get_snapshot()

    def _end_event(self):
        """Forget which stimuli were present, so the next one surges as a new onset."""
        self.endocrine.release_held()
        self.reflex.release_held()

    # --------------------------------------------------
    # Gland magnitude calibration
    # --------------------------------------------------
    def _calibrate_glands_to_pool(self, gland_data: dict) -> None:
        """Rescale every gland so its maximum stimulated output settles plasma at the
        hormone's documented peak: max_output = k * V * (peak - baseline). A hormone with
        no documented peak above its baseline keeps its authored magnitudes."""
        V = self.blood.dist_volume_ml
        for h_id, spec in gland_data.items():
            gland = self.endocrine.glands.get(h_id)
            if gland is None or gland.max_rate_sec <= 0.0:
                continue
            k = self.blood.decay_constant(h_id)
            headroom = BloodEngine.resolve_peak(spec) - BloodEngine.resolve_baseline(spec)
            if k <= 0.0 or headroom <= 0.0:
                continue
            gland.scale_to_pool((k * V * headroom) / gland.max_rate_sec)
            self.gland_pool_scale[h_id] = gland.pool_scale
            # A new body starts with full inventory at the new capacity.
            self.endocrine.states[h_id]["inventory"] = gland.inventory_max

    # --------------------------------------------------
    def _reaction_latency(self):
        return float(self.config.get("global", {}).get("reaction_latency_sec", 5.0))

    def _current_setpoints(self, now) -> dict:
        return {h_id: self.circadian.setpoint_level(h_id, now, base)
                for h_id, base in self._setpoint_base.items()}

    def _build_activation_reference(self, specs: dict) -> None:
        """Reference receptor signals used to express a hormone as activation.

        The psychological layer should react to CHANGE from the body's own resting
        state, not to absolute receptor occupancy: a tonic occupancy of 0.3 is normal
        for one hormone and a strong signal for another. For each hormone this stores
        the flattened receptor signal at its resting level (`rest`) and at a
        full-scale level (`full`); activation is (signal - rest) / (full - rest).

        full-scale level = baseline + f * (peak - baseline), f = global
        `activation_full_scale_fraction`. f < 1 is a calibration choice, not
        physiology: with the present glands a normal acute event reaches only a
        fraction of the documented peak, so f = 1 would leave every activation near
        zero. Raise f toward 1 once glands are calibrated to a canonical maximal event.
        """
        frac = float(self.config.get("global", {}).get("activation_full_scale_fraction", 0.25))
        self.activation_ref = {}
        self.activation_units = {}
        self.activation_sign = {}
        for h_id, units in self.receptor.receptors.items():
            spec = specs.get(h_id)
            if not spec or not units:
                continue
            baseline = BloodEngine.resolve_baseline(spec)
            peak = BloodEngine.resolve_peak(spec)
            if peak <= baseline:
                continue  # no documented rise above baseline: nothing to scale to
            full_conc = baseline + frac * (peak - baseline)
            rest = max(abs(u.signal_at(baseline)) for u in units.values())
            full = max(abs(u.signal_at(full_conc)) for u in units.values())
            if full - rest > 1e-9:
                self.activation_ref[h_id] = (rest, full)
                self.activation_units[h_id] = (units, baseline, full_conc)
                # Sign of the dominant receptor: +1 for excitatory hormones, -1 for
                # inhibitory ones (GABA). Strength is measured along that sign, so a
                # signal pushed BELOW rest reads as negative activation instead of
                # |signal| (which made a lowered endorphin signal look like a rise).
                lead = max(units.values(), key=lambda u: abs(u.signal_at(full_conc)))
                self.activation_sign[h_id] = -1.0 if lead.signal_at(full_conc) < 0 else 1.0

    def compute_receptor_activation(self, receptor_signals: dict) -> dict:
        """Baseline-relative activation per hormone, in [-1, 1].

        0 = at rest, 1 = at the full-scale level, negative = below rest. Uses the
        strongest receptor system per hormone. Hormones without a
        reference (no documented rise above baseline) are omitted.
        """
        flat = {}
        for h_map in (receptor_signals or {}).values():
            if isinstance(h_map, dict):
                for h_id, val in h_map.items():
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        s = float(val) * self.activation_sign.get(h_id, 1.0)
                        flat[h_id] = max(flat.get(h_id, float("-inf")), s)
        out = {}
        for h_id, (rest, full) in self.activation_ref.items():
            level = self._setpoint_rest.get(h_id) if self._setpoint_levels else None
            if level is not None:
                # Rest moves with the clock: "activated" means above today's set-point.
                units, baseline, full_conc = self.activation_units[h_id]
                shifted = level + (full_conc - baseline)
                rest = max(abs(u.signal_at(level)) for u in units.values())
                full = max(abs(u.signal_at(shifted)) for u in units.values())
                if full - rest <= 1e-9:
                    continue
            out[h_id] = clamp((flat.get(h_id, rest) - rest) / (full - rest), -1.0, 1.0)
        return out

    # --------------------------------------------------
    def _calibrate_receptors_to_range(self, specs: dict) -> None:
        """Move a hormone's receptor Kd values into its own documented range.

        Kd was authored in a different numeric scale from plasma (spec units are mixed:
        ug/dL, ng/mL, pmol/mL...), leaving some receptors with Kd far above the hormone's
        documented peak, so they never respond. For each hormone whose lowest Kd is above
        its peak, all of its receptors are scaled by one factor (keeping their relative
        order) so that their mean Kd sits midway between baseline and peak. Hormones whose
        Kd already lies inside the range, and those with no peak above baseline, are kept.
        """
        for h_id, units in self.receptor.receptors.items():
            spec = specs.get(h_id)
            if not spec or not units:
                continue
            baseline = BloodEngine.resolve_baseline(spec)
            peak = BloodEngine.resolve_peak(spec)
            kds = [u.kd for u in units.values()]
            if peak <= baseline or min(kds) <= peak:
                continue
            factor = (0.5 * (baseline + peak)) / (sum(kds) / len(kds))
            for unit in units.values():
                unit.kd *= factor
            self.receptor_kd_scale[h_id] = factor

    # --------------------------------------------------
    # Persistence (state_ownership: physio_core_state.json)
    # --------------------------------------------------
    def _save_state(self):
        """Persist the biological subsystems that actually accumulate history:
        gland states (inventory/refractory), plasma levels, receptor
        sensitisation, the reflex surge cache, autonomic tone, the HPA
        integrators, and vitals. Circadian phase is derived from the wall clock
        and CircadianController is stateless, so nothing to save there.

        The file is written beside the old one and then swapped in, so a crash or a
        full disk in the middle of a save leaves the previous state intact."""
        if self.state_file is None:
            return
        tmp = self.state_file.with_name(f"{self.state_file.name}.{os.getpid()}.tmp")
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "state_version": self.STATE_VERSION,
                "endocrine": self.endocrine.export_states(),
                "gland_pool_scale": dict(self.gland_pool_scale),
                "blood": self.blood.get_state(),
                "receptor": self.receptor.get_state(),
                "reflex": self.reflex.get_state(),
                "autonomic": self.autonomic.get_state(),
                "hpa": self.hpa.get_state(),
                "setpoint_rest": dict(self._setpoint_rest),
                "vitals": self.vitals.get_state(),
                "last_hemo": self._last_hemo,
                "last_binding": self._last_binding,
                "last_regulation": self._last_regulation,
                "last_tick_at": self._last_tick_at.isoformat() if self._last_tick_at else None,
                "saved_at": datetime.now().isoformat(),
            }
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False)
            os.replace(tmp, self.state_file)
        except Exception as e:
            warn(f"Could not save state to {self.state_file}: {e}")
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _load_state(self):
        """Restore the body from its last save, if one exists. A missing or damaged
        section is skipped, not fatal: that subsystem keeps its config-derived
        defaults and the others are still restored. A file that cannot be used at all
        is renamed, never overwritten."""
        if self.state_file is None:
            old = self._legacy_state_file
            if old.exists():
                warn(f"This body is not saved because no base_path was given. Versions before "
                     f"2.5.0 saved it to {old}; pass base_path={str(self.LEGACY_BASE_PATH)!r} to keep using it.")
            return
        if not self.state_file.exists():
            return
        try:
            with open(self.state_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
            version = data.get("state_version", 0)  # absent before 2.5.0
            if not isinstance(version, int) or version > self.STATE_VERSION:
                raise ValueError(f"unsupported state_version {version!r}")
        except Exception as e:
            self._set_state_aside(e)
            return

        def load_endocrine(states):
            # Inventories are saved in pg at the scale in force when saved (absent
            # marker = legacy 1.0). Convert to the current scale so a body saved
            # before calibration does not wake up "exhausted".
            saved_scale = data.get("gland_pool_scale") or {}
            converted = {}
            for h_id, state in states.items():
                state = dict(state)
                old = float(saved_scale.get(h_id, 1.0)) or 1.0
                new = float(self.gland_pool_scale.get(h_id, 1.0)) or 1.0
                if abs(old - new) > 1e-12 and "inventory" in state:
                    state["inventory"] = float(state["inventory"]) * new / old
                converted[h_id] = state
            self.endocrine.load_states(converted)

        def restore(name, load):
            section = data.get(name)
            if not section:
                return False
            try:
                require_finite(section)
                load(section)
                return True
            except Exception as e:
                warn(f"Skipped the damaged '{name}' section of {self.state_file}: {e}")
                return False

        restore("endocrine", load_endocrine)
        # Without saved plasma a body starts like a fresh one, at the set-point.
        self._resumed = restore("blood", self.blood.load_state)
        for name in ("receptor", "reflex", "autonomic", "hpa", "vitals"):
            restore(name, getattr(self, name).load_state)
        restore("setpoint_rest", self._setpoint_rest.update)
        self._end_event()  # after a restart the next stimulus is a new event

        for name in ("last_hemo", "last_binding", "last_regulation"):
            value = data.get(name)
            setattr(self, f"_{name}", value if isinstance(value, dict) else {})
        if data.get("last_tick_at"):
            try:
                self._last_tick_at = datetime.fromisoformat(data["last_tick_at"])
            except (TypeError, ValueError):
                self._last_tick_at = None
        info(f"Resumed biological state from {self.state_file.name}")

    def _set_state_aside(self, reason):
        """Rename a state file this version cannot use, so the next save does not destroy it."""
        kept = self.state_file.with_name(
            f"{self.state_file.name}.unusable-{datetime.now():%Y%m%dT%H%M%S%f}")
        try:
            os.replace(self.state_file, kept)
            warn(f"Starting a fresh body: {self.state_file} is unusable ({reason}). Kept as {kept.name}.")
        except OSError as e:
            warn(f"Starting a fresh body: {self.state_file} is unusable ({reason}) and could not be renamed: {e}")

    # --------------------------------------------------
    # Signal Handlers (bus)
    # --------------------------------------------------
    def _elapsed_since_last_tick(self) -> float:
        """Real seconds since the last turn (0 on the first turn: start from rest, no smear)."""
        now = datetime.now()
        gap = 0.0 if self._last_tick_at is None else max(0.0, (now - self._last_tick_at).total_seconds())
        self._last_tick_at = now
        return gap

    def _compute_reactive_dt(self) -> float:
        """
        Real elapsed time since the last reactive tick, bounded.

        Previously _handle_bus_signal used a hard-coded dt=60.0 on every turn
        regardless of actual elapsed time - the same stimulus at t0 and at t+1h
        produced identical decay, so biological history did not matter despite the
        architecture's own claim that it should (TEMPORAL_CAUSALITY_GAP).
        """
        cfg = (self.config or {}).get("global", {}).get("reactive_tick", {})
        min_dt = float(cfg.get("min_dt_sec", 0.5))
        max_dt = float(cfg.get("max_dt_sec", 3600.0))
        first_dt = float(cfg.get("first_tick_dt_sec", 60.0))

        now = datetime.now()
        if self._last_tick_at is None:
            dt = first_dt
        else:
            dt = (now - self._last_tick_at).total_seconds()
            dt = max(min_dt, min(dt, max_dt))
        self._last_tick_at = now
        return dt


    def _handle_bus_signal(self, payload: Dict[str, Any]):
        """
        React to signals on the bus.
        Triggers physiological step if a stimulus is perceived.
        """
        metadata = payload.get("__metadata__", {})
        channel = metadata.get("channel")
        event_type = payload.get("event_type")

        if event_type == "STIMULUS_PERCEIVED":
            # Preferred: pre-normalised chunks from the CNS, each carrying a flat
            # {trigger_or_hormone_id: magnitude} map this engine can actually consume.
            chunks = payload.get("stimulus_chunks") or []
            signals = [
                c.get("physio_signal", {})
                for c in chunks
                if isinstance(c, dict) and c.get("physio_signal")
            ]

            if not signals:
                # Legacy path: a raw stimulus dict. Kept so older publishers still tick
                # the body, but note that unrecognised keys contribute nothing.
                stimulus = payload.get("stimulus")
                if stimulus is None:
                    return
                signals = [stimulus]

            if self.time_model == "recover_then_event":
                gap = self._elapsed_since_last_tick()
                info(
                    f"Signal received: STIMULUS_PERCEIVED "
                    f"({len(signals)} chunk(s), recover {gap:.1f}s then event). Triggering turn..."
                )
                self.step_turn(signals, {"active": 0.5}, gap)
                return

            dt = self._compute_reactive_dt()
            self._end_event()  # every bus message is a new event
            info(
                f"Signal received: STIMULUS_PERCEIVED "
                f"({len(signals)} chunk(s), dt={dt:.1f}s real elapsed). Triggering step..."
            )
            self.step(
                stimuli=signals,
                zeitgebers={"active": 0.5},
                dt=dt
            )
