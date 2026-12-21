"""Smoke test: PhysioCore boots from its real config and reports a body state."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from physio_core.bus import LocalBus
from physio_core.physio_core import PhysioCore


class TestPhysioCoreInitialization(unittest.TestCase):
    def test_boots_from_real_config_and_exposes_hormones(self):
        import tempfile
        tmp = tempfile.mkdtemp()  # isolate persisted body state from the repo
        physio = PhysioCore(
            base_path=Path(tmp),
            config_path=str(ROOT / "physio_core" / "configs" / "PhysioCore_configs.yaml"),
            state_store=None,
            bus=LocalBus(),
        )
        snapshot = physio.get_snapshot()
        self.assertIsInstance(snapshot, dict)
        self.assertTrue(snapshot, "PhysioCore snapshot must not be empty after boot")
        state = physio.get_state()
        self.assertTrue(state, "PhysioCore state must not be empty after boot")


if __name__ == "__main__":
    unittest.main()
