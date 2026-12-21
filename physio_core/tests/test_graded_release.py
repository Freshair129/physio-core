"""Graded release and threat wiring (review P0-C / P0-D).

Before: adrenaline surged only above intensity 0.8 and a weaker threat gave MORE hormone
(adaptation cut before secretion), noradrenaline never rose under terror, 7 of 9 reflex
pathways were keyed by names the stimulus catalog does not contain.
"""
import contextlib
import io
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from physio_core.bus import LocalBus
from physio_core.physio_core import PhysioCore

CONFIG = ROOT / "physio_core" / "configs" / "PhysioCore_configs.yaml"
ADR, NE = "ESC_H01_ADRENALINE", "ESC_N01_NORADRENALINE"


def _quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def _body(overrides=None):
    tmp = Path(tempfile.mkdtemp())
    cfg_path = CONFIG
    if overrides:
        cfg = yaml.safe_load(open(CONFIG, encoding="utf-8"))
        cfg["global"].update(overrides)
        cfg_path = tmp / "physio.yaml"
        cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
        shutil.copy(CONFIG.parent / "hormone_spec_ml.yaml", tmp / "hormone_spec_ml.yaml")
    bus = LocalBus()
    physio = _quiet(PhysioCore, config_path=str(cfg_path), bus=bus, base_path=tmp)
    physio.circadian.step = lambda zeitgebers, now: {}
    _quiet(physio.step, [{}], {"active": 0.5}, 15.0)
    return physio


def _event(stim, overrides=None, dt=15.0):
    physio = _body(overrides)
    _quiet(physio.step, [stim], {"active": 0.5}, dt)
    return physio, physio.blood.get_concentrations()


def test_dose_response_is_monotonic_without_cliff():
    levels = [_event({"acute_threat": i / 20})[1][ADR] for i in range(1, 21)]
    assert levels == sorted(levels)
    rise = levels[-1] - levels[0]
    assert all(b - a < 0.25 * rise for a, b in zip(levels, levels[1:]))


def test_threat_raises_noradrenaline_too():
    physio = _body()
    rest = physio.blood.get_concentrations()[NE]
    _, blood = _event({"acute_threat": 0.9})
    assert blood[NE] > rest + 1.5


def test_legacy_surge_mode_keeps_the_cliff():
    graded = _event({"acute_threat": 0.7})[1][ADR]
    legacy = _event({"acute_threat": 0.7}, {"surge_mode": "legacy"})[1][ADR]
    assert graded > legacy + 1.5


def test_safety_does_not_cancel_a_threat_in_the_same_chunk():
    alone = _event({"acute_threat": 0.9})[1][ADR]
    calm = _event({"acute_threat": 0.9, "safety_signal": 0.8})[1][ADR]
    assert calm == pytest.approx(alone, rel=0.05)
    net = _event({"acute_threat": 0.9, "safety_signal": 0.8}, {"stimulus_combination": "net"})[1][ADR]
    assert net < calm


def test_every_reflex_pathway_is_reachable_from_the_catalog():
    physio = _body()
    for path in physio.reflex.pathways:
        assert path["stimulus_type"] in physio.stimulus_map, path["path_id"]


def test_plasma_never_exceeds_critical_under_repeated_maximal_events():
    physio = _body()
    crit = {h: s["ranges"]["critical"] for h, s in physio.endo_specs.items() if "ranges" in s} \
        if hasattr(physio, "endo_specs") else {ADR: 400.0, NE: 200.0}
    for _ in range(30):
        _quiet(physio.step, [{"acute_threat": 1.0, "panic_event": 1.0}], {"active": 0.5}, 5.0)
        blood = physio.blood.get_concentrations()
        assert blood[ADR] < crit.get(ADR, 400.0) and blood[NE] < crit.get(NE, 200.0)
