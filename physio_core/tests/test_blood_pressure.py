"""
Blood pressure wiring test for PhysioCore.

Verifies that `BloodEngine.compute_hemodynamics()` exposes a live `bp` in the
vitals output, that BP responds to an acute-threat stimulus, stays within
physiological bounds, and that MAP is coherent with systolic/diastolic.

Mirrors the integration style of tests/biological/verify_physio_loop.py.
Run: python -m pytest physio_core/tests/test_blood_pressure.py -q
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from physio_core.physio_core import PhysioCore

CONFIG = str(ROOT / "physio_core" / "configs" / "PhysioCore_configs.yaml")


def _vitals(physio):
    return physio.get_state().get("vitals", {})


def test_bp_present_and_coherent(tmp_path):
    # base_path=tmp_path: PhysioCore persists/resumes its body state under base_path, so a
    # shared repo path made this test depend on what earlier runs left behind.
    physio = PhysioCore(config_path=CONFIG, base_path=tmp_path)
    physio.step(stimuli={}, zeitgebers={}, dt=1.0)  # one calm tick
    v = _vitals(physio)

    assert "bp" in v and "/" in v["bp"], f"bp missing from vitals: {v}"
    sys_mm = v["systolic_mmhg"]
    dia_mm = v["diastolic_mmhg"]
    map_mm = v["map_mmhg"]

    assert 60 <= sys_mm <= 220, f"systolic out of bounds: {sys_mm}"
    assert 30 <= dia_mm <= 140, f"diastolic out of bounds: {dia_mm}"
    assert sys_mm > dia_mm, f"systolic must exceed diastolic: {sys_mm}/{dia_mm}"

    # MAP coherence: MAP == (SYS + 2*DIA) / 3 (within rounding/clamp tolerance)
    expected_map = (sys_mm + 2 * dia_mm) / 3.0
    assert abs(map_mm - expected_map) <= 3.0, f"MAP incoherent: {map_mm} vs {expected_map}"


def test_bp_rises_under_threat(tmp_path):
    # base_path=tmp_path: PhysioCore persists/resumes its body state under base_path, so a
    # shared repo path made this test depend on what earlier runs left behind.
    physio = PhysioCore(config_path=CONFIG, base_path=tmp_path)
    physio.step(stimuli={}, zeitgebers={}, dt=1.0)
    calm_sys = _vitals(physio)["systolic_mmhg"]

    for _ in range(5):
        physio.step(
            stimuli={"acute_threat": 1.0, "panic_event": 1.0},
            zeitgebers={}, dt=1.0,
        )
    threat_sys = _vitals(physio)["systolic_mmhg"]

    assert threat_sys > calm_sys, f"BP did not rise under threat: {calm_sys} -> {threat_sys}"


if __name__ == "__main__":
    test_bp_present_and_coherent()
    test_bp_rises_under_threat()
    print("[OK] blood pressure tests passed")
