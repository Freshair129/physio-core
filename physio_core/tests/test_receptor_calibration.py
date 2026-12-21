"""PhysioCore receptor Kd calibration (global.receptor_scaling = spec_relative).

Kd values were authored in a numeric scale unrelated to each hormone's plasma units, so
for several hormones the lowest Kd sat above the documented peak and the receptor never
responded (oxytocin occupancy <= 3% even at its peak).
"""
import contextlib
import io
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
OXT = "ESC_H04_OXYTOCIN"
ADR = "ESC_H01_ADRENALINE"


def _body(base_path, config=CONFIG):
    with contextlib.redirect_stdout(io.StringIO()):
        physio = PhysioCore(config_path=config, bus=LocalBus(), base_path=base_path)
    physio.circadian.step = lambda zeitgebers, now: {}
    return physio


def _legacy_config(tmp_path):
    cfg_dir = tmp_path / "configs"
    shutil.copytree(CONFIG_DIR, cfg_dir)
    path = cfg_dir / "PhysioCore_configs.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["global"]["receptor_scaling"] = "legacy"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return str(path)


def _occupancy(unit, level):
    return level ** unit.hill_n / (unit.kd ** unit.hill_n + level ** unit.hill_n)


def test_every_receptor_responds_within_its_hormones_documented_range(tmp_path):
    physio = _body(tmp_path)
    specs = physio.endo_cfg["chemical_specs"]
    checked = 0
    for h_id, units in physio.receptor.receptors.items():
        baseline = BloodEngine.resolve_baseline(specs[h_id])
        peak = BloodEngine.resolve_peak(specs[h_id])
        if peak <= baseline:
            continue  # no documented peak above baseline (adenosine): authored Kd kept
        for s_id, unit in units.items():
            assert _occupancy(unit, peak) >= 0.4, f"{h_id}/{s_id} barely responds even at its peak"
            if h_id in physio.receptor_kd_scale:  # authored tonic serotonin is left as written
                assert _occupancy(unit, peak) - _occupancy(unit, baseline) >= 0.25, (h_id, s_id)
            checked += 1
    assert checked >= 20


def test_kd_already_inside_the_range_is_left_alone(tmp_path):
    scaled = _body(tmp_path / "a")
    legacy = _body(tmp_path / "b", _legacy_config(tmp_path))
    for h_id in (ADR, "ESC_N01_NORADRENALINE", "ESC_H14_MELATONIN", "ESC_N03_SEROTONIN"):
        assert h_id not in scaled.receptor_kd_scale
        for s_id, unit in scaled.receptor.receptors[h_id].items():
            assert unit.kd == legacy.receptor.receptors[h_id][s_id].kd


def test_hormone_without_a_peak_above_baseline_keeps_authored_kd(tmp_path):
    scaled = _body(tmp_path / "a")
    legacy = _body(tmp_path / "b", _legacy_config(tmp_path))
    adenosine = "ESC_N06_ADENOSINE"
    for s_id, unit in scaled.receptor.receptors[adenosine].items():
        assert unit.kd == legacy.receptor.receptors[adenosine][s_id].kd


def test_scaling_keeps_the_relative_order_of_a_hormones_receptors(tmp_path):
    scaled = _body(tmp_path / "a")
    legacy = _body(tmp_path / "b", _legacy_config(tmp_path))
    assert OXT in scaled.receptor_kd_scale
    ratios = {
        s_id: unit.kd / legacy.receptor.receptors[OXT][s_id].kd
        for s_id, unit in scaled.receptor.receptors[OXT].items()
    }
    assert max(ratios.values()) == pytest.approx(min(ratios.values()))


def test_legacy_mode_keeps_authored_kd(tmp_path):
    legacy = _body(tmp_path, _legacy_config(tmp_path))
    assert legacy.receptor_scaling_mode == "legacy"
    assert legacy.receptor_kd_scale == {}
    assert legacy.receptor.receptors[OXT]["Hypothalamus"].kd == 300.0


def test_oxytocin_at_its_peak_now_gives_a_real_signal(tmp_path):
    physio = _body(tmp_path)
    unit = physio.receptor.receptors[OXT]["Hypothalamus"]
    assert unit.calculate_signal(10.0, 1.0) > 0.4
