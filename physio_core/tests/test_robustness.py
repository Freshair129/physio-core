"""Bad input, damaged state files and misuse must not harm a body or leak outside it."""

import json
import logging
import math
import os
import random
from datetime import datetime
from pathlib import Path

import pytest

import physio_core
from physio_core import BUS_PHYSICAL, DEFAULT_CONFIG, LocalBus, PhysioCore

ADRENALINE = "ESC_H01_ADRENALINE"
CORTISOL = "ESC_H02_CORTISOL"
Z = {"active": 0.5}
NOW = datetime(2026, 1, 5, 14, 0)


def make_body(base_path=None, **kwargs):
    return PhysioCore(config_path=DEFAULT_CONFIG, base_path=base_path, **kwargs)


def turn(body, stimulus, gap=0.0):
    return body.step_turn([stimulus], Z, gap, now=NOW)


def near(values):
    """Two bodies built a moment apart wake at slightly different circadian set-points."""
    return pytest.approx(values, rel=1e-2)


# ---- where state lives ----

def test_without_base_path_nothing_is_written(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a body without base_path must not write state")

    monkeypatch.setattr(os, "replace", refuse)
    monkeypatch.setattr(Path, "mkdir", refuse)
    body = make_body()
    assert body.state_file is None
    assert turn(body, {"acute_threat": 0.9})["blood"][ADRENALINE] > 11.0


def test_state_left_in_the_old_default_location_is_reported(monkeypatch, tmp_path, caplog):
    old = tmp_path / "consciousness" / "state_memory" / "physio_core_state.json"
    old.parent.mkdir(parents=True)
    old.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(PhysioCore, "LEGACY_BASE_PATH", tmp_path)
    make_body()
    assert str(tmp_path) in caplog.text


def test_tenant_id_is_checked_and_reported_without_base_path_too(monkeypatch, tmp_path, caplog):
    turn(make_body(tmp_path, tenant_id="a"), {})
    monkeypatch.setattr(PhysioCore, "LEGACY_BASE_PATH", tmp_path)
    make_body(tenant_id="a")
    assert str(tmp_path) in caplog.text
    with pytest.raises(ValueError):
        make_body(tenant_id="../a")


def test_unknown_constructor_argument_is_an_error(tmp_path):
    with pytest.raises(TypeError):
        PhysioCore(config_path=DEFAULT_CONFIG, basepath=tmp_path)


@pytest.mark.parametrize("tenant", ["../other", "..", ".", "a/b", "a\\b", "C:x", "", "acme.", "acme "])
def test_tenant_id_must_be_one_plain_folder_name(tmp_path, tenant):
    with pytest.raises(ValueError):
        make_body(tmp_path, tenant_id=tenant)


def test_tenants_keep_separate_bodies(tmp_path):
    turn(make_body(tmp_path, tenant_id="a@example.com"), {"acute_threat": 0.9})
    assert make_body(tmp_path, tenant_id="a@example.com").blood.plasma[ADRENALINE] > 11.0
    assert make_body(tmp_path, tenant_id="b").blood.plasma[ADRENALINE] == pytest.approx(10.0)


# ---- stimulus values ----

@pytest.mark.parametrize("bad", [math.inf, -math.inf, math.nan, "0.8", None])
@pytest.mark.parametrize("trigger", ["stress_signal", "acute_threat"])
def test_an_unusable_intensity_is_ignored_with_a_warning(tmp_path, caplog, trigger, bad):
    hurt, calm = make_body(tmp_path / "hurt"), make_body(tmp_path / "calm")
    assert turn(hurt, {trigger: bad})["blood"] == near(turn(calm, {})["blood"])
    assert trigger in caplog.text
    # The stress axis still answers a real stressor afterwards.
    for body in (hurt, calm):
        turn(body, {"stress_signal": 0.9})
    assert hurt.hpa.get_state() == near(calm.hpa.get_state())
    assert all(math.isfinite(v) for v in hurt.hpa.get_state().values())


def test_intensity_above_one_counts_as_one(tmp_path):
    over, full = make_body(tmp_path / "over"), make_body(tmp_path / "full")
    for body, value in ((over, 5.0), (full, 1.0)):
        turn(body, {"stress_signal": value, "acute_threat": value})
    assert over.hpa.get_state() == near(full.hpa.get_state())
    assert dict(over.blood.plasma) == near(dict(full.blood.plasma))


def test_unknown_trigger_warns_once_and_metadata_does_not(tmp_path, caplog):
    body = make_body(tmp_path)
    for _ in range(3):
        turn(body, {"acute_treat": 0.9, "tags": ["x"], "salience_anchor": "the door"})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "acute_treat" in warnings[0]


def test_every_configured_trigger_is_known(tmp_path, caplog):
    body = make_body(tmp_path)
    turn(body, {name: 0.1 for name in body.known_triggers()})
    assert {"acute_threat", "stress_signal", ADRENALINE} <= body.known_triggers()
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_non_finite_time_is_an_error(tmp_path, bad):
    body = make_body(tmp_path)
    with pytest.raises(ValueError):
        body.step({}, Z, bad)
    with pytest.raises(ValueError):
        body.step_turn([{}], Z, bad)


# ---- damaged state files ----

def saved(tmp_path):
    body = make_body(tmp_path)
    turn(body, {"acute_threat": 0.9})
    return body, json.loads(body.state_file.read_text(encoding="utf-8"))


def test_interrupted_save_keeps_the_previous_state(tmp_path, monkeypatch):
    body, before = saved(tmp_path)

    def cut_short(data, handle, **kwargs):
        handle.write('{"blood": ')
        raise OSError("disk full")

    monkeypatch.setattr(json, "dump", cut_short)
    turn(body, {"acute_threat": 0.9}, gap=60)
    assert json.loads(body.state_file.read_text(encoding="utf-8")) == before
    assert [p.name for p in body.state_file.parent.iterdir()] == [body.state_file.name]


def test_unreadable_state_is_kept_aside(tmp_path):
    body, _ = saved(tmp_path)
    broken = body.state_file.read_text(encoding="utf-8")[:500]
    body.state_file.write_text(broken, encoding="utf-8")
    fresh = make_body(tmp_path)
    turn(fresh, {})
    kept = [p for p in body.state_file.parent.iterdir() if p.name != body.state_file.name]
    assert [p.read_text(encoding="utf-8") for p in kept] == [broken]


@pytest.mark.parametrize("damage", [[1, 2], "x", {"ESC_H01_ADRENALINE": [1]}, {"crh": math.nan}])
@pytest.mark.parametrize("section", ["endocrine", "receptor", "reflex", "hpa", "autonomic"])
def test_a_damaged_section_does_not_cost_the_others(tmp_path, section, damage):
    body, data = saved(tmp_path)
    data[section] = damage
    body.state_file.write_text(json.dumps(data), encoding="utf-8")
    again = make_body(tmp_path)
    assert again.blood.plasma[ADRENALINE] == data["blood"]["plasma"][ADRENALINE]
    assert again.vitals.bpm == data["vitals"]["bpm"]
    result = turn(again, {"stress_signal": 0.9}, gap=60)
    assert all(math.isfinite(v) for v in result["blood"].values())
    assert all(math.isfinite(v) for v in again.hpa.get_state().values())


def test_state_from_2_4_3_without_a_version_still_loads(tmp_path):
    body, data = saved(tmp_path)
    assert data.pop("state_version") == 1
    for state in data["endocrine"].values():
        state.pop("held_input")
    body.state_file.write_text(json.dumps(data), encoding="utf-8")
    assert make_body(tmp_path).blood.plasma[ADRENALINE] == data["blood"]["plasma"][ADRENALINE]


def test_state_from_a_newer_format_is_not_overwritten(tmp_path):
    body, data = saved(tmp_path)
    data["state_version"] = 999
    body.state_file.write_text(json.dumps(data), encoding="utf-8")
    turn(make_body(tmp_path), {})
    kept = [p for p in body.state_file.parent.iterdir() if p.name != body.state_file.name]
    assert [json.loads(p.read_text(encoding="utf-8"))["state_version"] for p in kept] == [999]


# ---- isolation from the host program ----

def test_snapshot_is_a_copy(tmp_path):
    body = make_body(tmp_path)
    turn(body, {})
    snapshot = body.get_snapshot()
    snapshot["blood"][ADRENALINE] = 999.0
    snapshot["regulation"]["hpa"]["crh"] = 999.0
    assert body.blood.plasma[ADRENALINE] < 100.0
    assert body.get_snapshot()["regulation"]["hpa"]["crh"] < 100.0


def test_the_global_random_stream_is_untouched(tmp_path):
    random.seed(1)
    before = random.getstate()
    turn(make_body(tmp_path), {"acute_threat": 0.9})
    assert random.getstate() == before


# ---- published payload vs shipped schema ----

TYPES = {"object": dict, "string": str, "number": (int, float), "array": list}


def check(schema, value, where="payload"):
    """The small part of JSON Schema the shipped file uses."""
    if "type" in schema:
        assert isinstance(value, TYPES[schema["type"]]) and not isinstance(value, bool), where
    if "minimum" in schema:
        assert value >= schema["minimum"], where
    if "maximum" in schema:
        assert value <= schema["maximum"], where
    if isinstance(value, dict):
        props, extra = schema.get("properties", {}), schema.get("additionalProperties", True)
        assert set(schema.get("required", [])) <= set(value), where
        for key, item in value.items():
            if key in props:
                check(props[key], item, f"{where}.{key}")
            elif isinstance(extra, dict):
                check(extra, item, f"{where}.{key}")
            else:
                assert extra, f"{where}.{key} is not in the schema"


def test_published_payload_matches_the_shipped_schema(tmp_path):
    root = Path(physio_core.__file__).parent
    schema = json.loads((root / "schema" / "Physio_Payload_Schema_v2.json").read_text(encoding="utf-8"))
    bus, seen = LocalBus(), []
    body = make_body(tmp_path, bus=bus)
    bus.subscribe(BUS_PHYSICAL, seen.append)
    turn(body, {"acute_threat": 0.9}, gap=60)
    assert len(seen) == 2
    for payload in seen:
        check(schema, payload)
