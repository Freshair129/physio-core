"""PhysioCore hormone homeostasis: regression tests for the Phase 3 fixes.

Each test pins one defect that made hormones numerically inert:
basal secretion applied twice (and draining gland inventory), elimination applied
twice per turn, a baseline clamp that made any decrease impossible, baseline-less
hormones decaying to zero, and circadian output that never reached a gland.
"""
import contextlib
import io
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from physio_core.bus import LocalBus
from physio_core.physio_core import PhysioCore

CONFIG = str(ROOT / "physio_core" / "configs" / "PhysioCore_configs.yaml")
OXT = "ESC_H04_OXYTOCIN"
ADR = "ESC_H01_ADRENALINE"


def _body(tmp_path, circadian=False):
    """Build a PhysioCore. The circadian drive depends on the wall-clock hour (melatonin
    rises at night, cortisol in the morning) so it is silenced unless a test asks for it;
    otherwise "a resting body holds still" would pass or fail with the time of day."""
    with contextlib.redirect_stdout(io.StringIO()):
        physio = PhysioCore(config_path=CONFIG, bus=LocalBus(), base_path=tmp_path)
    if not circadian:
        physio.circadian.step = lambda zeitgebers, now: {}
    return physio


def _tick(physio, stimuli, dt):
    with contextlib.redirect_stdout(io.StringIO()):
        physio.step(stimuli, {"light": 1.0}, dt)


@pytest.mark.parametrize("dt", [1.0, 60.0, 3600.0])
def test_resting_body_holds_every_hormone_at_its_starting_level(tmp_path, dt):
    physio = _body(tmp_path)
    start = dict(physio.blood.plasma)
    for _ in range(5):
        _tick(physio, {}, dt)
    for h_id, level in start.items():
        # With circadian silenced (see _body) nothing may drift or collapse.
        assert physio.blood.plasma[h_id] == pytest.approx(level, rel=0.05, abs=0.05), h_id


def test_basal_secretion_does_not_drain_gland_inventory(tmp_path):
    physio = _body(tmp_path)
    for _ in range(5):
        _tick(physio, {}, 60.0)
    for h_id, gland in physio.endocrine.glands.items():
        inventory = physio.endocrine.states[h_id]["inventory"]
        assert inventory == pytest.approx(gland.inventory_max), f"{h_id} inventory drained at rest"


def test_hormones_without_explicit_baseline_do_not_decay_to_zero(tmp_path):
    physio = _body(tmp_path)
    no_baseline = [h for h, spec in physio.endo_cfg["chemical_specs"].items() if "baseline" not in spec]
    assert no_baseline, "expected hormones that rest at ranges.min"
    for _ in range(10):
        _tick(physio, {}, 600.0)
    resting = {h: physio.blood.resolve_baseline(physio.endo_cfg["chemical_specs"][h]) for h in no_baseline}
    assert sum(1 for v in resting.values() if v > 0) >= 10, "most of them rest at a non-zero level"
    for h_id, level in resting.items():
        assert physio.blood.plasma[h_id] >= 0.5 * level, h_id


def test_reading_plasma_does_not_decay_it_when_physio_drives_time(tmp_path):
    physio = _body(tmp_path)
    physio.blood.plasma[ADR] = 100.0
    physio.blood.last_decay_ts[ADR] -= 300.0  # pretend 5 minutes of wall clock passed
    assert physio.blood.get_concentrations()[ADR] == 100.0


def test_elimination_is_applied_once_per_step(tmp_path):
    physio = _body(tmp_path)
    k = physio.blood.decay_constant(ADR)
    physio.blood.plasma[ADR] = 100.0
    physio.blood.last_decay_ts[ADR] -= 300.0
    physio.blood.get_concentrations()       # a read must not consume the interval...
    physio.blood.step(300.0)                # ...so step applies it exactly once
    assert physio.blood.plasma[ADR] == pytest.approx(100.0 * math.exp(-k * 300.0), rel=1e-6)


def test_standalone_bloodengine_keeps_lazy_wall_clock_decay(tmp_path):
    physio = _body(tmp_path)
    physio.blood.wall_clock_decay = True
    physio.blood.plasma[ADR] = 100.0
    physio.blood.last_decay_ts[ADR] -= 300.0
    assert physio.blood.get_concentrations()[ADR] < 100.0


def test_negative_stimulus_lowers_a_hormone_and_it_recovers(tmp_path):
    physio = _body(tmp_path)
    baseline = physio.blood.plasma[OXT]
    _tick(physio, {OXT: -1.0}, 60.0)
    lowered = physio.blood.plasma[OXT]
    assert 0.0 < lowered < baseline, "suppression must reduce the level (it used to be clamped back up)"
    for _ in range(60):
        _tick(physio, {}, 60.0)
    assert physio.blood.plasma[OXT] == pytest.approx(baseline, rel=0.02), "level must recover to baseline"


def test_positive_stimulus_raises_a_hormone(tmp_path):
    physio = _body(tmp_path)
    baseline = physio.blood.plasma[OXT]
    _tick(physio, {OXT: 1.0}, 60.0)
    assert physio.blood.plasma[OXT] > baseline


def test_circadian_keys_map_to_real_glands(tmp_path):
    physio = _body(tmp_path)
    for short, h_id in PhysioCore.CIRCADIAN_KEYS.items():
        assert h_id in physio.endocrine.glands, f"{short} -> {h_id} is not a gland"


def test_circadian_drive_reaches_the_gland(tmp_path):
    physio = _body(tmp_path)
    melatonin = PhysioCore.CIRCADIAN_KEYS["MEL"]
    physio.circadian.step = lambda zeitgebers, now: {"MEL": 1.0}
    assert physio.endocrine.states[melatonin]["drive"] == 0.0
    _tick(physio, {}, 60.0)
    assert physio.endocrine.states[melatonin]["last_flux_pg"] > 0.0, "circadian drive must stimulate the gland"
