"""Regression tests for the UR5e live-tracking findings."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "runtime"))

from live_tracking_bridge import LiveTrackingPublisher  # noqa: E402
from trajectory_runtime import (  # noqa: E402
    clear_reference, current_reference, publish_active_target, publish_reference, TrajectorySample,
)
from experiment_results import ExperimentResultRecorder  # noqa: E402
from experiment_registry import experiment_registry  # noqa: E402


MODEL_XML = (
    '<mujoco><worldbody><body>'
    '<joint name="hinge" type="hinge"/>'
    '<geom size=".1" mass="1"/>'
    '</body></worldbody><actuator><position joint="hinge" kp="10"/></actuator></mujoco>'
)


class TrackingResolutionTests(unittest.TestCase):
    def setUp(self):
        self.model = mujoco.MjModel.from_xml_string(MODEL_XML)
        self.data = mujoco.MjData(self.model)
        self.data.qpos[0] = 0.1
        self.data.qvel[0] = 0.0
        self.frames = []
        self.publisher = LiveTrackingPublisher(self.frames.append)
        self.simulation = SimpleNamespace(reset_count=0, running=True)
        self.context = [SimpleNamespace(name="fixture", duration=4,
                                        trajectory={"type": "joint_target"}), 0, 0.0, "running"]
        self.runner = SimpleNamespace(tracking_context=lambda: self.context)
        self.addCleanup(clear_reference, self.data)

    def emit(self, now=0.0, **kwargs):
        self.publisher.maybe_publish(self.model, self.data, self.runner, self.simulation, now, **kwargs)
        return self.frames[-1]

    def test_active_target_is_shared_when_no_trajectory_reference_is_published(self):
        clear_reference(self.data)
        publish_active_target(self.data, [0.4], "手动输入")
        self.assertIsNone(current_reference(self.data)[0])
        frame = self.emit()
        point = frame.samples[-1]
        self.assertEqual(point["reference_rad"], [0.4])
        self.assertAlmostEqual(point["error_rad"][0], 0.3)

        # Manual override changes both the shared target and the plotted error.
        publish_active_target(self.data, [0.25], "手动输入")
        self.data.time = 0.1
        frame = self.emit(now=0.5)
        point = frame.samples[-1]
        self.assertEqual(point["reference_rad"], [0.25])
        self.assertAlmostEqual(point["error_rad"][0], 0.15)

    def test_live_state_model_name_falls_back_to_project_display_name(self):
        publish_active_target(self.data, [0.4], "手动输入")
        frame = self.emit(model_display_name="UR5e 项目模型")
        self.assertEqual(frame.model_name, "UR5e 项目模型")

    def test_completed_replay_publishes_the_exact_dataset_end(self):
        publish_active_target(self.data, [0.4], "手动输入")
        self.context[0].duration = 4.0
        self.context[3] = "completed"
        self.simulation.running = False
        self.data.time = 3.999999999999
        frame = self.emit(now=0.5)
        self.assertEqual(frame.elapsed_s, 4.0)

    def test_csv_uses_target_minus_actual_and_declares_convention(self):
        experiment = experiment_registry.create("ur5e_pd_tracking")
        recorder = ExperimentResultRecorder(experiment, frequency_hz=100.0)
        qpos = np.zeros(6)
        target = np.array(experiment.trajectory["target_qpos"], dtype=float)
        snapshot = SimpleNamespace(
            time=0.0, qpos=qpos, qvel=np.zeros(6), ctrl=np.zeros(6),
            target_qpos=target, target_qvel=None, ctrlrange=np.zeros((6, 2)), joint_names=[],
        )
        recorder.observe(snapshot)
        self.assertEqual(len(recorder._samples), 1)
        metrics = recorder._metrics(recorder._samples)
        self.assertEqual(metrics.get("error_convention"), "reference - actual")
        np.testing.assert_allclose(metrics["final_abs_error_rad"], np.abs(target))

        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "states.csv"
            recorder._write_csv(csv_path, recorder._samples)
            rows = csv_path.read_text(encoding="utf-8-sig").splitlines()
            header = rows[0].split(",")
            values = [float(x) for x in rows[1].split(",")]
            error_index = header.index("error_0")
            qref_index = header.index("qref_0")
            qpos_index = header.index("qpos_0")
            self.assertAlmostEqual(values[error_index], values[qref_index] - values[qpos_index])


if __name__ == "__main__":
    unittest.main()
