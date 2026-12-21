"""PhysioCore gland magnitude calibration (global.gland_scaling = pool_relative).

Before calibration a stimulated gland could move its hormone by only ~1-2% (adrenaline
10 -> ~10.2 pg/mL on a threat) while others overshot their documented range many-fold,
because gland magnitudes (pg) were authored independently of the blood pool they feed
(plasma volume x elimination). Calibration scales each gland so that its maximum output,
sustained, settles plasma at the hormone's own documented peak.
"""
import contextlib
import io
import json
import math
import shutil
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from physio_core.bus import LocalBus
from physio_core.logic.blood.BloodEngine import BloodEngine
from physio_core.physio_core import PhysioCore

CONFIG_DIR = ROOT / "physio_core" / "configs"
CONFIG = str(CONFIG_DIR / "PhysioCore_configs.yaml")
ADR = "ESC_H01_ADRENALINE"
CRITICAL_ADR = 400.0


def _body(base_path, config=CONFIG):
    with contextlib.redirect_stdout(io.StringIO()):
        physio = PhysioCore(config_path=config, bus=LocalBus(), base_path=base_path)
    physio.circadian.step = lambda zeitgebers, now: {}  # keep wall-clock hour out of it
    return physio


def _tick(physio, stimuli, dt):
    with contextlib.redirect_stdout(io.StringIO()):
        physio.step(stimuli, {"light": 1.0}, dt)


def _legacy_config(tmp_path):
    cfg_dir = tmp_path / "configs"
    shutil.copytree(CONFIG_DIR, cfg_dir)
    path = cfg_dir / "PhysioCore_configs.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["global"]["gland_scaling"] = "legacy"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return str(path)


def test_max_output_settles_plasma_at_the_documented_peak(tmp_path):
    physio = _body(tmp_path)
    V = physio.blood.dist_volume_ml
    checked = 0
    for h_id, spec in physio.endo_cfg["chemical_specs"].items():
        gland = physio.endocrine.glands.get(h_id)
        headroom = BloodEngine.resolve_peak(spec) - BloodEngine.resolve_baseline(spec)
        k = physio.blood.decay_constant(h_id)
        if gland is None or k <= 0.0 or headroom <= 0.0 or gland.max_rate_sec <= 0.0:
            continue
        steady_rise = gland.max_rate_sec / (V * k)  # saturating drive, steady state
        assert steady_rise == pytest.approx(headroom, rel=1e-6), h_id
        checked += 1
    assert checked >= 15, "calibration should cover most glands"


def test_scaling_keeps_authored_timescales(tmp_path):
    scaled = _body(tmp_path / "a")
    legacy = _body(tmp_path / "b", _legacy_config(tmp_path))
    compared = 0
    for h_id, g in scaled.endocrine.glands.items():
        base = legacy.endocrine.glands[h_id]
        if base.max_rate_sec <= 0.0 or base.refill_rate <= 0.0:
            continue
        # seconds of full output and seconds to refill are unchanged by a pure rescale
        assert g.inventory_max / g.max_rate_sec == pytest.approx(base.inventory_max / base.max_rate_sec)
        assert g.inventory_max / g.refill_rate == pytest.approx(base.inventory_max / base.refill_rate)
        compared += 1
    assert compared > 0


def test_legacy_mode_keeps_authored_magnitudes(tmp_path):
    legacy = _body(tmp_path, _legacy_config(tmp_path))
    assert legacy.gland_scaling_mode == "legacy"
    assert all(scale == 1.0 for scale in legacy.gland_pool_scale.values())
    assert all(g.pool_scale == 1.0 for g in legacy.endocrine.glands.values())


def test_resting_body_still_holds_baseline_and_inventory(tmp_path):
    physio = _body(tmp_path)
    start = dict(physio.blood.plasma)
    for _ in range(5):
        _tick(physio, {}, 60.0)
    for h_id, level in start.items():
        assert physio.blood.plasma[h_id] == pytest.approx(level, rel=0.05, abs=0.05), h_id
    for h_id, gland in physio.endocrine.glands.items():
        assert physio.endocrine.states[h_id]["inventory"] == pytest.approx(gland.inventory_max), h_id


def test_threat_raises_adrenaline_clearly_but_below_critical(tmp_path):
    physio = _body(tmp_path)
    rest = physio.blood.plasma[ADR]
    peak = rest
    for _ in range(30):
        _tick(physio, {ADR: 1.0}, 10.0)
        peak = max(peak, physio.blood.plasma[ADR])
    assert peak > 1.5 * rest, f"a threat must be clearly visible (rest {rest:.1f}, peak {peak:.1f})"
    assert peak < CRITICAL_ADR


def test_sustained_threat_cannot_exceed_the_documented_peak(tmp_path):
    physio = _body(tmp_path)
    spec = physio.endo_cfg["chemical_specs"][ADR]
    for _ in range(200):
        _tick(physio, {ADR: 1.0}, 60.0)
    assert physio.blood.plasma[ADR] <= BloodEngine.resolve_peak(spec) * 1.05


def test_old_saved_inventory_is_rescaled_not_left_exhausted(tmp_path):
    first = _body(tmp_path)
    first._save_state()
    state = json.loads(first.state_file.read_text(encoding="utf-8"))
    scale = first.gland_pool_scale[ADR]
    assert scale != 1.0, "adrenaline is expected to be rescaled"
    # Emulate a file written before calibration: no marker, inventory in legacy pg at 60% full.
    legacy_max = first.endocrine.glands[ADR].inventory_max / scale
    state.pop("gland_pool_scale")
    state["endocrine"][ADR]["inventory"] = 0.6 * legacy_max
    first.state_file.write_text(json.dumps(state), encoding="utf-8")

    second = _body(tmp_path)
    inventory = second.endocrine.states[ADR]["inventory"]
    assert inventory == pytest.approx(0.6 * second.endocrine.glands[ADR].inventory_max, rel=1e-6)


def test_saved_state_at_current_scale_round_trips(tmp_path):
    first = _body(tmp_path)
    first.endocrine.states[ADR]["inventory"] = 0.25 * first.endocrine.glands[ADR].inventory_max
    first._save_state()
    second = _body(tmp_path)
    assert second.endocrine.states[ADR]["inventory"] == pytest.approx(
        0.25 * second.endocrine.glands[ADR].inventory_max, rel=1e-6
    )
    assert math.isclose(second.gland_pool_scale[ADR], first.gland_pool_scale[ADR])
