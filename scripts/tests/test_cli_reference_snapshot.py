"""The headless observer must receive the same reference identity as the GUI recorder."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "runtime"))

import mujoco  # noqa: E402
import runtime_engine  # noqa: E402
from reference_replay import load_trajectory, set_replay_state  # noqa: E402


class CliReferenceSnapshotTests(unittest.TestCase):
    def test_viewport_snapshot_carries_reference_identity(self):
        model = mujoco.MjModel.from_xml_path(str(ROOT / "ur10/models/ur10_extfric.xml"))
        data = mujoco.MjData(model)
        trajectory = load_trajectory(0, include_recompute=False)
        set_replay_state(data, 0, 0.2, trajectory.duration_s)
        snapshot = runtime_engine._ViewportStateSnapshot(
            SimpleNamespace(state=[], state_sig=0), data, model)
        self.assertEqual(snapshot.reference_index, 0)
        self.assertIn("reference_run_id", runtime_engine._ViewportStateSnapshot.__slots__)


if __name__ == "__main__":
    unittest.main()
