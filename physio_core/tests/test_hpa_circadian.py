"""HPA as a delayed cascade and circadian rhythm as a set-point (review P1-C / P1-D).

Before: the HPA output was a per-tick EMA whose resting drive (0.084) sat above the
cortisol gland's activation threshold, so cortisol crept up at rest; circadian windows
added +0.15 drive to melatonin, cortisol and growth hormone at every hour and tripped the
melatonin surge; neither had real time constants.
"""
import contextlib
import copy
import io
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import physio_core.physio_core as pc
from physio_core.bus import LocalBus
from physio_core.logic.endocrine.CircadianController import CircadianController
from physio_core.logic.endocrine.HPARegulator import HPARegulator

CONFIG = ROOT / "physio_core" / "configs" / "PhysioCore_configs.yaml"
COR = "ESC_H02_CORTISOL"
MEL = "ESC_H14_MELATONIN"
GH = "ESC_H15_GROWTH_HORMONE"
STRESSOR = {"acute_threat": 0.9, "stress_signal": 0.9}


def _quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def _body(tmp_path, start_hour=20, config_path=None):
    """A fresh PhysioCore whose clock reads `start_hour` local time."""
    start = datetime(2026, 12, 7, start_hour, 0, 0)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return start

    real = pc.datetime
    pc.datetime = Clock
    try:
        body = _quiet(pc.PhysioCore, config_path=str(config_path or CONFIG), bus=LocalBus(), base_path=tmp_path)
    finally:
        pc.datetime = real
    return body, start


def _turn(body, chunks, gap, now):
    return _quiet(body.step_turn, chunks, {"active": 0.5}, gap, now=now)


def _cortisol_curve(tmp_path, offsets, start_hour=20):
    body, now = _body(tmp_path, start_hour)
    _turn(body, [{}], 0, now)
    now += timedelta(seconds=15)
    _turn(body, [STRESSOR], 15, now)
    t = 0
    out = {}
    for target in offsets:
        gap = target - t
        now += timedelta(seconds=gap)
        _turn(body, [{}], gap, now)
        t = target
        out[target] = (body.blood.get_concentrations()[COR], body._setpoint_rest[COR])
    return out


@pytest.mark.parametrize("hour", [3, 8, 14, 20])
def test_rest_is_a_fixed_point_at_every_hour_and_gap(tmp_path, hour):
    body, now = _body(tmp_path, hour)
    _turn(body, [{}], 0, now)
    for gap in (15, 300, 3600, 6 * 3600, 86400):
        now += timedelta(seconds=gap)
        out = _turn(body, [{}], gap, now)
        cor = body.blood.get_concentrations()[COR]
        # plasma tracks the clock, and activation reads zero against it
        assert cor == pytest.approx(body._setpoint_rest[COR], rel=0.03), (hour, gap)
        assert body.hpa.get_state()["cortisol_drive"] == 0.0
        act = body.compute_receptor_activation(out["signals"])
        assert abs(act[COR]) < 0.05, (hour, gap, act[COR])


def test_daily_curves_match_the_documented_ranges():
    cfg = yaml.safe_load(open(CONFIG, encoding="utf-8"))["subsystems"]["endocrine_regulation"]
    circ = CircadianController(cfg)
    at = lambda h: datetime(2026, 12, 7, h, 0, 0)
    assert 60.0 <= circ.setpoint_level(MEL, at(3), 0.0) <= 200.0
    assert circ.setpoint_level(MEL, at(13), 0.0) < 10.0
    assert circ.setpoint_level(MEL, at(22), 0.0) >= 60.0
    morning, evening = circ.setpoint_level(COR, at(8), 5.0), circ.setpoint_level(COR, at(20), 5.0)
    assert 2.0 <= morning / evening <= 4.0
    assert 5.0 <= evening and morning <= 23.0
    assert circ.setpoint_level(GH, at(1), 0.1) > circ.setpoint_level(GH, at(14), 0.1) * 5
    # activity adds no drive to every hormone any more
    assert circ.step({"active": 0.5}, at(14)) == {}


def test_a_stressor_moves_cortisol_slowly_then_it_recovers(tmp_path):
    curve = _cortisol_curve(tmp_path, [30, 900, 1800, 2700, 3600, 6 * 3600])
    base30 = curve[30][1]
    assert curve[30][0] == pytest.approx(base30, rel=0.02)        # nothing within seconds
    peak_t = max((t for t in curve if t <= 2 * 3600), key=lambda t: curve[t][0])
    assert 900 <= peak_t <= 2400 + 600                           # peaks at 15-45 min
    peak = curve[peak_t][0]
    assert peak > 1.3 * curve[peak_t][1] and peak <= 23.0        # clear but physiological
    assert curve[6 * 3600][0] == pytest.approx(curve[6 * 3600][1], rel=0.10)


def test_the_cascade_curve_does_not_depend_on_how_it_is_sampled(tmp_path):
    def sampled(step):
        body, now = _body(tmp_path / str(step))
        _turn(body, [{}], 0, now)
        now += timedelta(seconds=15)
        _turn(body, [STRESSOR], 15, now)
        for _ in range(1800 // step):
            now += timedelta(seconds=step)
            _turn(body, [{}], step, now)
        return body.blood.get_concentrations()[COR]
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
    coarse, fine = sampled(600), sampled(30)
    assert coarse == pytest.approx(fine, rel=0.03)


def test_a_bigger_stressor_gives_a_bigger_cortisol_response(tmp_path):
    peaks = []
    for i, intensity in enumerate((0.3, 0.9)):
        d = tmp_path / str(i)
        d.mkdir()
        body, now = _body(d)
        _turn(body, [{}], 0, now)
        now += timedelta(seconds=15)
        _turn(body, [{"stress_signal": intensity}], 15, now)
        now += timedelta(seconds=2400)
        _turn(body, [{}], 2400, now)
        peaks.append(body.blood.get_concentrations()[COR])
    assert peaks[1] > peaks[0] > 5.0


def test_legacy_modes_keep_the_old_behaviour(tmp_path):
    cfg = yaml.safe_load(open(CONFIG, encoding="utf-8"))
    reg = copy.deepcopy(cfg["subsystems"]["endocrine_regulation"])
    reg["HPA_axis"]["mode"] = "legacy"
    reg["circadian"]["mode"] = "legacy"
    hpa = HPARegulator(reg)
    out = hpa.step({}, {COR: 5.0}, 15.0)
    assert out[COR] > 0.0                 # legacy resting drive (the one that crept cortisol up)
    circ = CircadianController(reg)
    assert circ.step({"active": 0.5}, datetime(2026, 12, 7, 14, 0, 0)).get("COR", 0.0) > 0.0


def test_cascade_state_round_trips():
    cfg = yaml.safe_load(open(CONFIG, encoding="utf-8"))["subsystems"]["endocrine_regulation"]
    a = HPARegulator(cfg)
    a.step({"stress_signal": 1.0}, {COR: 5.0}, 5.0)
    b = HPARegulator(cfg)
    b.load_state(a.get_state())
    assert b.get_state() == a.get_state()
