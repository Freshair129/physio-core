"""
ReceptorEngine
Ligand–Receptor Signal Transduction Layer (Full Implementation)
"""

from typing import Dict, Any
from .receptor_unit import ReceptorUnit


class ReceptorEngine:
    def __init__(self, full_config: Dict[str, Any]):
        self.receptors: Dict[str, Dict[str, ReceptorUnit]] = {}
        self._build_engine(full_config)

    def _build_engine(self, config):
        mapping = config.get('receptor_mapping', {})
        for h_id, systems in mapping.items():
            self.receptors[h_id] = {}
            for s_id, spec in systems.items():
                self.receptors[h_id][s_id] = ReceptorUnit(h_id, s_id, spec)

    def step(self, blood_concentrations: Dict[str, float], dt: float = 1.0, nerve_surges: Dict[str, float] = None):
        if nerve_surges is None:
            nerve_surges = {}

        results = {
            "signals": {},
            "sensitization": {},
            "occupation": {}
        }

        for h_id, systems in self.receptors.items():
            conc = blood_concentrations.get(h_id, 0.0)
            surge = nerve_surges.get(h_id, 0.0)

            for s_id, unit in systems.items():
                isr = unit.calculate_signal(conc, dt)
                total = isr + surge

                results.setdefault("signals", {}).setdefault(s_id, {})[h_id] = total
                results["sensitization"][f"{s_id}_{h_id}"] = unit.sensitization
                results["occupation"][f"{s_id}_{h_id}"] = unit.occupation_rate

        return results

    # ========================================================
    # Persistence (PhysioCore state save/load)
    # ========================================================
    def get_state(self) -> Dict[str, Dict[str, Dict[str, float]]]:
        """Sensitization is the one receptor property that actually accumulates
        over time (plasticity, see receptor_unit._update_plasticity) - restoring
        it is what makes desensitisation/recovery survive a restart."""
        return {
            h_id: {
                s_id: {"sensitization": unit.sensitization, "occupation_rate": unit.occupation_rate}
                for s_id, unit in systems.items()
            }
            for h_id, systems in self.receptors.items()
        }

    def load_state(self, state: Dict[str, Any]):
        for h_id, systems in (state or {}).items():
            for s_id, values in (systems or {}).items():
                unit = self.receptors.get(h_id, {}).get(s_id)
                if unit is None:
                    continue
                if "sensitization" in values:
                    unit.sensitization = float(values["sensitization"])
                if "occupation_rate" in values:
                    unit.occupation_rate = float(values["occupation_rate"])
