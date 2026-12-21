"""Baseline-relative receptor activation and the tonic autonomic layer.

PhysioCore publishes `receptor_activation` per hormone, relative to the resting signal,
for a downstream consumer. Only the PhysioCore side is tested here: the tests that read
the psychological axes from that consumer are not part of this package; see NOTES.md.
"""
import contextlib
import io
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from physio_core.bus import LocalBus
from physio_core.logic.autonomic.AutonomicResponseEngine import AutonomicResponseEngine
from physio_core.physio_core import PhysioCore

CONFIG = str(ROOT / "physio_core" / "configs" / "PhysioCore_configs.yaml")
ADR = "ESC_H01_ADRENALINE"
GABA = "ESC_N05_GABA"


def _quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


@pytest.fixture
def physio(tmp_path):
    body = _quiet(PhysioCore, config_path=CONFIG, bus=LocalBus(), base_path=tmp_path)
    body.circadian.step = lambda zeitgebers, now: {}
    return body


def _step(physio, stimuli, dt):
    return _quiet(physio.step, stimuli, {"active": 0.5}, dt)


def test_rest_is_a_fixed_point(physio):
    for _ in range(40):
        out = _step(physio, [{}], 15.0)
    assert out["autonomic"]["sympathetic"] == pytest.approx(0.30, abs=0.03)
    assert out["autonomic"]["parasympathetic"] == pytest.approx(0.50, abs=0.03)
    assert 60 <= out["vitals"]["bpm"] <= 80
    assert 12 <= out["vitals"]["rpm"] <= 16


def test_threat_registers_in_the_same_turn(physio):
    _step(physio, [{}], 15.0)
    rest_bpm = physio.vitals.bpm
    out = _step(physio, [{"acute_threat": 0.9, "stress_signal": 0.9}], 15.0)
    assert out["vitals"]["bpm"] - rest_bpm > 10


def test_activation_is_zero_at_rest_and_bounded(physio):
    out = _step(physio, [{}], 15.0)
    act = physio.compute_receptor_activation(out["signals"])
    assert act, "no activation reference was built"
    assert all(abs(v) < 0.05 for v in act.values())
    out = _step(physio, [{"acute_threat": 1.0}], 15.0)
    act = physio.compute_receptor_activation(out["signals"])
    assert 0.1 < act[ADR] <= 1.0
    assert all(-1.0 <= v <= 1.0 for v in act.values())


def test_autonomic_gaba_lowers_sympathetic_and_raises_parasympathetic():
    cfg = yaml.safe_load(open(CONFIG, encoding="utf-8"))["subsystems"]["autonomic"]
    ans = AutonomicResponseEngine(cfg)
    for _ in range(200):
        state = ans.step({}, {}, 15.0, activations={GABA: 1.0})
    # GABA weights: sympathetic -0.2, parasympathetic +0.9, on top of the resting tone.
    assert state["sympathetic"] < 0.30
    assert state["parasympathetic"] > 0.50


def test_legacy_autonomic_mode_keeps_the_old_behaviour():
    cfg = yaml.safe_load(open(CONFIG, encoding="utf-8"))["subsystems"]["autonomic"]
    cfg["mode"] = "legacy"
    ans = AutonomicResponseEngine(cfg)
    assert ans.get_state() == {"sympathetic": 0.0, "parasympathetic": 0.0}
