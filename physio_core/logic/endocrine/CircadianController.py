"""
CircadianController
Version: v9.0

Role:
- Circadian modulation of endocrine stimuli
- Light / activity driven
- Phase-based (24h)
- Output stimulus modifiers only

NO:
- hormone production
- blood / plasma mutation
- blood interaction
"""

import math
from datetime import datetime
from typing import Dict, Any, Optional


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


class CircadianController:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.circ = cfg.get("circadian", {})
        # mode "setpoint": the clock defines a smooth daily curve for each hormone's
        # resting level (see setpoint_level); it adds no stimulus drive. mode "legacy":
        # window amplitudes added to the gland stimulus every tick.
        self.mode = str(self.circ.get("mode", "legacy"))
        self.setpoints = self.circ.get("setpoints", {}) if self.mode == "setpoint" else {}

    def setpoint_ids(self):
        return list(self.setpoints.keys())

    @staticmethod
    def _hour(now: datetime) -> float:
        return now.hour + now.minute / 60.0 + now.second / 3600.0

    def setpoint_shape(self, h_id: str, now: datetime) -> float:
        """Position of the daily curve at `now`, 0 (trough) .. 1 (peak)."""
        sp = self.setpoints.get(h_id)
        if not sp:
            return 0.0
        hour = self._hour(now)
        if sp.get("shape", "cosine") == "window":
            d = abs((hour - float(sp["peak_hour"]) + 12.0) % 24.0 - 12.0)
            x = (d - float(sp["halfwidth_hours"])) / max(1e-6, float(sp.get("edge_hours", 0.5)))
            return 1.0 / (1.0 + math.exp(clamp(x, -50.0, 50.0)))
        c = (1.0 + math.cos(2.0 * math.pi * (hour - float(sp["peak_hour"])) / 24.0)) / 2.0
        return c ** float(sp.get("power", 2.0))

    def setpoint_level(self, h_id: str, now: datetime, baseline: float) -> float:
        """Resting plasma level the body is pulled toward at local time `now`.

        `ratio_*` curves scale the hormone's own baseline (cortisol); `*_level` curves
        give absolute levels (melatonin, growth hormone, whose baseline is ~0).
        """
        sp = self.setpoints.get(h_id)
        if not sp:
            return baseline
        s = self.setpoint_shape(h_id, now)
        if "ratio_max" in sp:
            lo, hi = float(sp.get("ratio_min", 1.0)), float(sp["ratio_max"])
            return baseline * (lo + (hi - lo) * s)
        lo, hi = float(sp["day_level"]), float(sp["night_level"])
        return lo + (hi - lo) * s

    # --------------------------------------------------
    # Main step
    # --------------------------------------------------

    def step(
        self,
        zeitgeber_inputs: Dict[str, float],
        now: datetime
    ) -> Dict[str, float]:
        """
        Returns:
          { hormone_id: stimulus_modifier }
        """

        if self.mode == "setpoint":
            return {}
        hour = now.hour + now.minute / 60.0
        outputs: Dict[str, float] = {}

        # -------------------------------
        # Zeitgeber aggregation
        # -------------------------------
        z_drive = 0.0

        zeitgebers = self.circ.get("zeitgebers", {})
        for group, signals in zeitgebers.items():
            if not isinstance(signals, dict): continue
            for k, w in signals.items():
                gain = w.get("gain", 1.0) if isinstance(w, dict) else w
                z_drive += zeitgeber_inputs.get(k, 0.0) * gain

        # -------------------------------
        # Hormone modulation
        # -------------------------------
        modulation = self.circ.get("hormone_modulation", {})
        for h_id, mod_cfg in modulation.items():
            value = 0.0

            # night / morning windows
            if isinstance(mod_cfg, dict):
                for window_name, win in mod_cfg.items():
                    if not isinstance(win, dict):
                        # Some might be direct gains
                        if window_name == "daylight_suppression" and zeitgeber_inputs.get("daylight"):
                            value += win
                        continue

                    if "start_hour" in win and "end_hour" in win:
                        if self._in_window(hour, win["start_hour"], win["end_hour"]):
                            value += win.get("amplitude", 0.0)

            value += z_drive
            
            # Resilient clamp
            output_cfg = self.circ.get("output", {})
            clamp_range = output_cfg.get("clamp", [0.0, 5.0])
            
            value = clamp(value, clamp_range[0], clamp_range[1])
            outputs[h_id] = value

        return outputs

    # --------------------------------------------------
    # Readout (monitoring, read-only)
    # --------------------------------------------------
    def get_readout(self, now: datetime, zeitgeber_inputs: Dict[str, float] = None) -> Dict[str, Any]:
        """Circadian phase for the dashboard: clock fraction + active hormone windows."""
        hour = now.hour + now.minute / 60.0
        z = zeitgeber_inputs or {}
        active = []
        for h_id, mod_cfg in self.circ.get("hormone_modulation", {}).items():
            if not isinstance(mod_cfg, dict):
                continue
            for window_name, win in mod_cfg.items():
                if isinstance(win, dict) and "start_hour" in win and "end_hour" in win:
                    if self._in_window(hour, win["start_hour"], win["end_hour"]):
                        active.append(f"{h_id}:{window_name}")
        if z.get("daylight"):
            phase = "day"
        elif z.get("darkness") or z.get("blue_light"):
            phase = "night"
        else:
            phase = "day" if 6 <= hour < 18 else "night"
        return {
            "hour": round(hour, 2),
            "phase": phase,
            "clock_fraction": round(hour / 24.0, 3),
            "active_windows": active,
        }

    # --------------------------------------------------
    # Helpers
    # --------------------------------------------------

    def _in_window(self, hour, start, end):
        if start <= end:
            return start <= hour < end
        else:
            # wrap around midnight
            return hour >= start or hour < end
