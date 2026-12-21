"""
VitalsEngine
Version: v1.0

Role:
- Calculate Heart Rate (BPM) and Respiration Rate (RPM)
- Implement Respiratory Sinus Arrhythmia (RSA) coupling
- Simulate breathing phase (sinusoidal)
"""

import math
import random

class VitalsEngine:
    def __init__(self, config: dict = None):
        self.cfg = config or {}
        
        # Internal states
        self.bpm = 70.0
        self.rpm = 14.0
        self.breath_phase = 0.0 # 0.0 to 2*PI
        
        # Coherence tracking (for Vagus Feedback)
        self.vagus_tone = 0.5
        
        # Baselines
        # mode "time_constant": rates relax towards their target with real time
        # constants (HR rises fast, recovers over tens of seconds) and the reported
        # heart rate is the mean rate, with the respiratory arrhythmia kept separate.
        # mode "legacy": fixed per-call alpha, RSA folded into the reported rate.
        self.mode = str(self.cfg.get("mode", "legacy"))
        self.base_hr = float(self.cfg.get("base_hr", 65.0))
        self.base_rr = float(self.cfg.get("base_rr", 12.0))
        tau = self.cfg.get("tau_sec", {})
        self.tau_hr_rise = float(tau.get("hr_rise", 3.0))
        self.tau_hr_decay = float(tau.get("hr_decay", 45.0))
        self.tau_rr_rise = float(tau.get("rr_rise", 10.0))
        self.tau_rr_decay = float(tau.get("rr_decay", 30.0))

    def step(self, ans_state: dict, adrenaline_level: float, dt: float) -> dict:
        """
        Calculate vitals based on Autonomic state and Hormones.
        """
        symp = ans_state.get("sympathetic", 0.5)
        para = ans_state.get("parasympathetic", 0.5)
        
        # 1. Calculate Target Rates
        # Adrenaline provides a direct multiplier boost to HR/RR
        # We assume 100 pg/mL is a "baseline" for adrenaline in this context
        adr_boost = max(0, (adrenaline_level / 150.0)) 
        
        # Heart Rate Model
        # Range: ~50 (Deep Calm) to ~180 (Panic/Exertion)
        target_bpm = self.base_hr + (symp * 80) - (para * 20) + (adr_boost * 40)
        
        # Respiration Model
        # Range: ~8 to ~40 RPM
        target_rpm = self.base_rr + (symp * 20) - (para * 4) + (adr_boost * 10)
        
        # 2. Smooth Transition (Metabolic Inertia)
        if self.mode == "time_constant":
            a_hr = 1.0 - math.exp(-max(0.0, dt) / (self.tau_hr_rise if target_bpm > self.bpm else self.tau_hr_decay))
            a_rr = 1.0 - math.exp(-max(0.0, dt) / (self.tau_rr_rise if target_rpm > self.rpm else self.tau_rr_decay))
            self.bpm += (target_bpm - self.bpm) * a_hr
            self.rpm += (target_rpm - self.rpm) * a_rr
        else:
            alpha = 0.05 # Adjust for responsiveness
            self.bpm = (alpha * target_bpm) + ((1 - alpha) * self.bpm)
            self.rpm = (alpha * target_rpm) + ((1 - alpha) * self.rpm)
        
        # 3. Breathing Cycle (Phase)
        # 1 RPM = 1 cycle per 60s = speed of 2*PI / 60 radians per sec
        phase_speed = (self.rpm * 2 * math.pi) / 60.0
        self.breath_phase = (self.breath_phase + phase_speed * dt) % (2 * math.pi)
        
        # 4. RSA (Respiratory Sinus Arrhythmia)
        # Heart Rate increases slightly during inhalation (first half of phase)
        # and decreases during exhalation.
        rsa_amplitude = 5.0 * (1.0 - symp) + 2.0 # More RSA when calm (para dominance)
        rsa_offset = math.sin(self.breath_phase) * rsa_amplitude
        
        # Final display values
        display_bpm = self.bpm if self.mode == "time_constant" else self.bpm + rsa_offset
        display_rpm = self.rpm
        
        # 5. Calculate Vagus Tone (Feedback Signal)
        # Vagus tone is high when breathing is slow AND BPM is relatively low/stable
        # This is a simplified proxy for HRV-based vagal modulation
        raw_vagus = (1.0 - (self.rpm / 40.0)) * (1.0 + (para * 0.5))
        self.vagus_tone = max(0, min(1.0, raw_vagus))
        
        return {
            "bpm": round(display_bpm, 1),
            "rpm": round(display_rpm, 1),
            "vagus_tone": self.vagus_tone,
            "breath_phase": self.breath_phase,
            "bpm_instant": round(self.bpm + rsa_offset, 1),
            "hrv_index": rsa_amplitude / 10.0 # Proxy for variability
        }

    # ========================================================
    # Persistence (PhysioCore state save/load)
    # ========================================================
    def get_state(self) -> dict:
        return {"bpm": self.bpm, "rpm": self.rpm, "breath_phase": self.breath_phase, "vagus_tone": self.vagus_tone}

    def load_state(self, state: dict):
        self.bpm = float(state.get("bpm", self.bpm))
        self.rpm = float(state.get("rpm", self.rpm))
        self.breath_phase = float(state.get("breath_phase", self.breath_phase))
        self.vagus_tone = float(state.get("vagus_tone", self.vagus_tone))
