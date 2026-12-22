"""
FastReflexEngine (IRE v7.1)
Immediate neural reflex surge engine
"""

import numpy as np
import yaml
import os
from typing import Dict, Union

class FastReflexEngine:
    def __init__(self, config_source: Union[str, Dict] = None):
        """
        config_source: Can be a file path (str) or a loaded config dict.
        """
        self.config = {}

        if isinstance(config_source, dict):
             self.config = config_source
        elif isinstance(config_source, str):
             if os.path.exists(config_source):
                 with open(config_source, "r", encoding="utf-8") as f:
                     self.config = yaml.safe_load(f)
        
        # Fallback defaults
        if not self.config:
            default_path = os.path.join(os.path.dirname(__file__), "reflex_config.yaml")
            if os.path.exists(default_path):
                 with open(default_path, "r", encoding="utf-8") as f:
                     self.config = yaml.safe_load(f)
            else:
                 self.config = {
                    "tuning": {
                        "Gain_Factor": 2.5,
                        "Saturation_Cutoff": 1.2,
                        "Reflex_Decay_Rate": 0.9,
                        "Inhibition_Threshold": 0.05
                    },
                    "pathway_mapping": []
                }

        self.tuning = self.config.get("tuning", {})
        self.pathways = self.config.get("pathway_mapping", [])
        self.current_surges: Dict[str, float] = {}
        # Intensity of each stimulus type on the previous tick (onset detection).
        self.held: Dict[str, float] = {}

    def calculate_surges(
        self,
        stimuli: Dict[str, float],
        gland_status: Dict[str, Dict[str, float]],
        dt: float
    ) -> Dict[str, float]:

        new_surges: Dict[str, float] = {}
        held: Dict[str, float] = {}
        continuing = set()  # receptors whose stimulus is still present

        for path in self.pathways:
            stim_type = path.get("stimulus_type")
            target_receptor = path.get("target_receptor")
            # modifier = path.get("gain_modifier", 1.0) # Moved inside else block

            intensity = stimuli.get(stim_type, 0.0)
            if intensity <= 0.0:
                continue
            # A surge belongs to the event, not to the tick: only the rise above
            # what was already present adds to it.
            held[stim_type] = intensity
            before = self.held.get(stim_type, 0.0)
            if before > 0.0:
                continuing.add(target_receptor)
            rise = intensity - before
            if rise <= 0.0:
                continue

            status = gland_status.get(target_receptor, {})
            # Use inventory_pct from gland status (Value is 0-100)
            inv_pct = status.get("inventory_pct", 100.0) / 100.0
            threshold = self.tuning.get("Inhibition_Threshold", 0.05)

            if inv_pct < threshold:
                surge = 0.0
            else:
                modifier = path.get("gain_modifier", 1.0)
                gain = self.tuning.get("Gain_Factor", 2.5) * modifier
                surge = inv_pct * rise * gain

            # A negative gain_modifier is an inhibitory pathway (e.g. loss lowers the
            # dopamine signal): the surge is signed and bounded on both sides.
            cutoff = self.tuning.get("Saturation_Cutoff", 1.2)
            surge = max(-cutoff, min(surge, cutoff))
            new_surges[target_receptor] = new_surges.get(target_receptor, 0.0) + surge

        self.held = held
        decay = self.tuning.get("Reflex_Decay_Rate", 0.9)
        combined: Dict[str, float] = {}

        for r_id in set(self.current_surges) | set(new_surges):
            prev = self.current_surges.get(r_id, 0.0)
            inc = new_surges.get(r_id, 0.0)
            # The surge holds while its stimulus is present and decays once it is gone.
            updated = inc + (prev if r_id in continuing else prev * (decay ** dt))
            cutoff = self.tuning.get("Saturation_Cutoff", 1.2)
            updated = max(-cutoff, min(updated, cutoff))
            self.current_surges[r_id] = updated
            combined[r_id] = updated

        return combined

    def release_held(self):
        """End the current event: the next stimulus counts as a new onset."""
        self.held = {}

    def get_state(self) -> Dict[str, float]:
        return dict(self.current_surges)

    def load_state(self, state: Dict[str, float]):
        self.current_surges.update(state)
