"""
AutonomicResponseEngine (ANS Layer)
Integrates receptor signals (ISR) and reflex surges (IRE)
into autonomic nervous system states.
"""

import math
from typing import Dict


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


class AutonomicResponseEngine:
    def __init__(self, config: dict):
        self.cfg = config
        self.weights = config.get("hormone_weights", {})
        # mode "tonic_relative": the body sits at a resting tone and responds to the
        # CHANGE of each hormone from its own rest (activation, signed), smoothed with
        # real time constants. mode "legacy": absolute receptor signals, per-tick alpha.
        self.mode = str(config.get("mode", "legacy"))
        tonic = config.get("tonic", {})
        self.tonic = {
            "sympathetic": float(tonic.get("sympathetic", 0.30)),
            "parasympathetic": float(tonic.get("parasympathetic", 0.50)),
        }
        tau = config.get("tau_sec", {})
        self.tau = {
            "sympathetic_rise": float(tau.get("sympathetic_rise", 2.0)),
            "sympathetic_decay": float(tau.get("sympathetic_decay", 90.0)),
            "parasympathetic_rise": float(tau.get("parasympathetic_rise", 20.0)),
            "parasympathetic_decay": float(tau.get("parasympathetic_decay", 60.0)),
        }
        if self.mode == "tonic_relative":
            self.state = dict(self.tonic)
        else:
            self.state = {"sympathetic": 0.0, "parasympathetic": 0.0}

    def get_state(self) -> Dict[str, float]:
        """Return current autonomic state."""
        return self.state

    def step(
        self,
        receptor_signals: Dict[str, Dict[str, float]],
        reflex_surges: Dict[str, float],
        dt: float,
        activations: Dict[str, float] = None
    ) -> Dict[str, float]:
        """
        Args:
            receptor_signals: { system_id: { hormone_id: signal } }
            reflex_surges: { hormone_or_receptor: surge_value }
            activations: { hormone_id: baseline-relative activation in [-1, 1] }
        Returns:
            Autonomic state vector
        """
        if self.mode == "tonic_relative" and activations is not None:
            return self._step_tonic(activations, dt)

        symp = 0.0
        para = 0.0

        # --- Integrate receptor-based signals (slow) ---
        for system, signals in receptor_signals.items():
            for h_id, val in signals.items():
                w = self.weights.get(h_id, {})
                symp += val * w.get("sympathetic", 0.0)
                para += val * w.get("parasympathetic", 0.0)

        # --- Integrate reflex surges (fast) ---
        for h_id, surge in reflex_surges.items():
            w = self.weights.get(h_id, {})
            symp += surge * w.get("sympathetic", 0.0)
            para += surge * w.get("parasympathetic", 0.0)

        # --- Normalize and smooth ---
        symp = clamp(symp, 0.0, 1.0)
        para = clamp(para, 0.0, 1.0)

        alpha = self.cfg.get("smoothing", {}).get("alpha", 0.2)
        self.state["sympathetic"] = (alpha * symp) + ((1 - alpha) * self.state["sympathetic"])
        self.state["parasympathetic"] = (alpha * para) + ((1 - alpha) * self.state["parasympathetic"])

        return dict(self.state)

    def _step_tonic(self, activations: Dict[str, float], dt: float) -> Dict[str, float]:
        """Resting tone + signed, baseline-relative hormone effects.

        Direction lives in `hormone_weights` only: a hormone above rest (activation > 0)
        pushes by its weight, a hormone below rest pushes the other way. The previous
        absolute formulation multiplied a NEGATIVE receptor signal (inhibitory
        receptors have negative efficacy) by the weight, so GABA, whose weight already
        says "lowers sympathetic, raises parasympathetic", was applied with the sign
        flipped and drove parasympathetic tone to zero. Reflex surges are already part
        of the receptor signals behind the activation, so they are not added again.
        """
        symp = self.tonic["sympathetic"]
        para = self.tonic["parasympathetic"]
        for h_id, a in activations.items():
            w = self.weights.get(h_id, {})
            symp += a * w.get("sympathetic", 0.0)
            para += a * w.get("parasympathetic", 0.0)
        symp = clamp(symp, 0.0, 1.0)
        para = clamp(para, 0.0, 1.0)

        for key, target in (("sympathetic", symp), ("parasympathetic", para)):
            cur = self.state[key]
            tau = self.tau[f"{key}_rise"] if target > cur else self.tau[f"{key}_decay"]
            alpha = 1.0 - math.exp(-max(0.0, dt) / max(1e-6, tau))
            self.state[key] = cur + (target - cur) * alpha
        return dict(self.state)

    def get_state(self):
        return dict(self.state)

    # ========================================================
    # Persistence (PhysioCore state save/load)
    # ========================================================
    def load_state(self, state: Dict[str, float]):
        self.state["sympathetic"] = float(state.get("sympathetic", self.state["sympathetic"]))
        self.state["parasympathetic"] = float(state.get("parasympathetic", self.state["parasympathetic"]))
