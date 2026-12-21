"""
HPARegulator
Version: v9.0

Role:
- Model HPA axis (Stress → CRH → ACTH → Cortisol)
- Produce stimulus modifier for Cortisol gland ONLY
- Read-only access to plasma snapshot (optional)

NO:
- hormone production
- gland state mutation
- blood interaction
"""

import math
from typing import Dict, Any, Optional


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def sigmoid(x):
    # Protect against overflow
    if x < -50: return 0.0
    if x > 50: return 1.0
    return 1.0 / (1.0 + math.exp(-x))


class HPARegulator:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.hpa = cfg.get("HPA_axis", {})

        # Resilient config access
        self.alpha = cfg.get("global", {}).get("smoothing", {}).get("alpha", 0.05)
        if "dynamics" not in self.hpa:
             # Fallback to local default if hpa axis block is missing
             self.hpa["dynamics"] = {
                 "hypothalamus": {"input": {"stress_signal": 1.0}, "gain": 1.0, "baseline": 0.1},
                 "pituitary": {"gain": 0.9},
                 "adrenal": {"gain": 1.0}
             }

        # Target gland. EndocrineController keys its stimuli by hormone id, so
        # emitting the short code "COR" meant the HPA output was silently dropped -
        # the axis computed a cortisol drive that reached no gland.
        self.target_hormone = self.hpa.get("target_hormone", "ESC_H02_CORTISOL")

        # mode "cascade": CRH -> ACTH -> adrenal are three first-order lags with real
        # time constants, the output is the EXCESS above the resting drive (so a rested
        # body has none) and it modulates cortisol production instead of driving the
        # gland. mode "legacy": per-tick EMA whose resting drive (0.084) sat above the
        # gland's activation threshold and pushed cortisol up at rest.
        self.mode = str(self.hpa.get("mode", "legacy"))
        dyn = self.hpa["dynamics"]
        hypo, pit, adr = dyn.get("hypothalamus", {}), dyn.get("pituitary", {}), dyn.get("adrenal", {})
        self.tau_crh = max(1.0, float(hypo.get("tau_sec", 180.0)))
        self.tau_acth = max(1.0, float(pit.get("tau_sec", 600.0)))
        self.tau_adr = max(1.0, float(adr.get("tau_sec", 300.0)))
        # Seconds of perceived stressor one message stands for. A message is a point
        # event of a few seconds (reaction latency) but the appraisal that follows it
        # drives CRH for longer; without this a spoken threat would be too short to
        # move a 10-minute axis at all. Interpolated, not measured.
        self.appraisal_sec = float(self.hpa.get("appraisal_sec", 120.0))
        # Production multiplier = 1 + gain_max * x / (x + half_excess), x = excess drive:
        # ACTH receptors saturate, so a modest excess already moves cortisol and a
        # sustained maximal one tops out at 1 + gain_max times baseline.
        self.cortisol_gain_max = float(self.hpa.get("cortisol_gain_max", 3.0))
        self.cortisol_half_excess = max(1e-6, float(self.hpa.get("cortisol_half_excess", 0.02)))

        # internal virtual hormone states
        self._crh = 0.0
        self._acth = 0.0
        self._adr = 0.0
        self._cortisol_drive = 0.0  # last adrenal output (for readout)
        if self.mode == "cascade":
            self._crh, self._acth, self._adr = self._rest_levels()

    # --------------------------------------------------
    # Main step
    # --------------------------------------------------

    def production_multiplier(self, excess: float) -> float:
        x = max(0.0, float(excess))
        return 1.0 + self.cortisol_gain_max * x / (x + self.cortisol_half_excess)

    def _rest_levels(self):
        dyn = self.hpa["dynamics"]
        crh = float(dyn["hypothalamus"].get("baseline", 0.1))
        acth = crh * float(dyn["pituitary"].get("gain", 0.9))
        adr = acth * float(dyn["adrenal"].get("gain", 1.0))
        return crh, acth, adr

    def _step_cascade(self, stress_inputs, plasma_snapshot, dt, event_ref_sec):
        dyn = self.hpa["dynamics"]
        hypo, pit, adr_cfg = dyn["hypothalamus"], dyn["pituitary"], dyn["adrenal"]
        crh_rest, acth_rest, adr_rest = self._rest_levels()
        pit_gain = float(pit.get("gain", 0.9))
        adr_gain = float(adr_cfg.get("gain", 1.0))
        dt = max(0.0, float(dt))

        drive = 0.0
        for k, w in hypo.get("input", {}).items():
            drive += stress_inputs.get(k, 0.0) * w
        if drive > 0.0:
            # Event dose: hold the drive for `appraisal_sec`, shared among the chunks of
            # one message in proportion to their share of the reaction latency.
            share = 1.0 if not event_ref_sec else min(1.0, dt / max(1e-6, event_ref_sec))
            hold = self.appraisal_sec * share
            target = crh_rest + float(hypo.get("gain", 1.0)) * drive
            self._crh += (target - self._crh) * (1.0 - math.exp(-hold / self.tau_crh))

        # Relax with no input over dt. Exact exponential steps of at most 10 s keep the
        # lag chain accurate for any dt (sampling a day in 1 or 100 turns agrees); once
        # dt spans many time constants the cascade is simply at rest.
        if dt > 8.0 * (self.tau_crh + self.tau_acth + self.tau_adr):
            self._crh, self._acth, self._adr = crh_rest, acth_rest, adr_rest
        else:
            n = max(1, int(math.ceil(dt / 10.0)))
            h = dt / n
            a_c = 1.0 - math.exp(-h / self.tau_crh)
            a_p = 1.0 - math.exp(-h / self.tau_acth)
            a_a = 1.0 - math.exp(-h / self.tau_adr)
            for _ in range(n):
                self._crh += (crh_rest - self._crh) * a_c
                self._acth += (self._crh * pit_gain - self._acth) * a_p
                self._adr += (self._acth * adr_gain - self._adr) * a_a

        excess = max(0.0, self._adr - adr_rest)
        if plasma_snapshot:
            fb_cfg = self.hpa.get("negative_feedback", {}).get("cortisol_inhibition", {})
            if fb_cfg:
                source = fb_cfg.get("source", self.target_hormone)
                cor_level = plasma_snapshot.get(source, 0.0)
                inhibition = sigmoid((cor_level - fb_cfg.get("threshold", 1.0)) * fb_cfg.get("sensitivity", 5.0))
                excess *= (1.0 - fb_cfg.get("strength", 0.7) * inhibition)
        self._cortisol_drive = excess
        return {self.target_hormone: excess}

    def step(
        self,
        stress_inputs: Dict[str, float],
        plasma_snapshot: Optional[Dict[str, float]],
        dt: float,
        event_ref_sec: Optional[float] = None
    ) -> Dict[str, float]:
        """
        Returns:
          legacy:  { cortisol id: stimulus_modifier }
          cascade: { cortisol id: excess adrenal drive above rest } (>= 0), used by
                   PhysioCore as a production multiplier, not as a gland stimulus.
        """
        if self.mode == "cascade":
            return self._step_cascade(stress_inputs, plasma_snapshot, dt, event_ref_sec)

        # -------------------------------
        # 1) Hypothalamus (Stress → CRH)
        # -------------------------------
        hypo_cfg = self.hpa["dynamics"]["hypothalamus"]

        drive = 0.0
        for k, w in hypo_cfg.get("input", {}).items():
            drive += stress_inputs.get(k, 0.0) * w

        target_crh = hypo_cfg.get("baseline", 0.1) + hypo_cfg.get("gain", 1.0) * drive
        self._crh = self._ema(self._crh, target_crh)

        # -------------------------------
        # 2) Pituitary (CRH → ACTH)
        # -------------------------------
        pit_cfg = self.hpa["dynamics"]["pituitary"]
        target_acth = self._crh * pit_cfg.get("gain", 0.9)
        self._acth = self._ema(self._acth, target_acth)

        # -------------------------------
        # 3) Adrenal drive (ACTH → COR)
        # -------------------------------
        adrenal_cfg = self.hpa["dynamics"]["adrenal"]
        cortisol_drive = self._acth * adrenal_cfg.get("gain", 1.0)

        # -------------------------------
        # 4) Negative feedback (COR ⟂ HPA)
        # -------------------------------
        if plasma_snapshot:
            # Safely get negative feedback config
            fb_cfg = self.hpa.get("negative_feedback", {}).get("cortisol_inhibition", {})
            if fb_cfg:
                # The feedback source must be a plasma key. It was "COR", which never
                # exists in plasma (keyed by hormone id), so the loop never closed and
                # the axis had no negative feedback at all.
                source = fb_cfg.get("source", self.target_hormone)
                cor_level = plasma_snapshot.get(source, 0.0)
                threshold = fb_cfg.get("threshold", 1.0)
                strength = fb_cfg.get("strength", 0.7)
                # Slope of the inhibition curve, in plasma units. The old hard-coded
                # 5.0 was calibrated for a 0-1 signal, not for ug/dL: against a
                # cortisol baseline of 5.0 it saturated instantly, so feedback would
                # have been pinned at maximum rather than tracking the level.
                sensitivity = fb_cfg.get("sensitivity", 5.0)
                inhibition = sigmoid((cor_level - threshold) * sensitivity)
                cortisol_drive *= (1.0 - strength * inhibition)

        # Bound the output
        clamp_cfg = self.cfg.get("global", {}).get("clamp", {})
        min_v = clamp_cfg.get("stimulus_min", 0.0)
        max_v = clamp_cfg.get("stimulus_max", 5.0)
        
        cortisol_drive = clamp(cortisol_drive, min_v, max_v)
        self._cortisol_drive = cortisol_drive

        return {self.target_hormone: cortisol_drive}

    # --------------------------------------------------
    # Readout (monitoring, read-only)
    # --------------------------------------------------
    def get_readout(self) -> Dict[str, Any]:
        """HPA cascade state for the dashboard: CRH -> ACTH -> cortisol drive + stage."""
        drive = self._cortisol_drive
        activation = clamp(drive / (0.5 if self.mode == "cascade" else 2.0), 0.0, 1.0)
        if activation < 0.15:
            stage = "resting"
        elif activation < 0.45:
            stage = "elevated"
        else:
            stage = "active"
        return {
            "crh": round(self._crh, 3),
            "acth": round(self._acth, 3),
            "cortisol_drive": round(drive, 3),
            "activation": round(activation, 3),
            "stage": stage,
        }

    # --------------------------------------------------
    # Persistence (PhysioCore state save/load)
    # --------------------------------------------------
    def get_state(self) -> Dict[str, float]:
        """Raw (unrounded) integrator state - get_readout() rounds for display and
        is not precise enough to resume the EMA cascade exactly."""
        return {"crh": self._crh, "acth": self._acth, "adrenal": self._adr,
                "cortisol_drive": self._cortisol_drive}

    def load_state(self, state: Dict[str, float]):
        self._crh = float(state.get("crh", self._crh))
        self._acth = float(state.get("acth", self._acth))
        self._adr = float(state.get("adrenal", self._adr))
        self._cortisol_drive = float(state.get("cortisol_drive", self._cortisol_drive))

    # --------------------------------------------------
    # Internal
    # --------------------------------------------------

    def _ema(self, prev, target):
        return (self.alpha * target) + ((1 - self.alpha) * prev)
