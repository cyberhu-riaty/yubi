"""Same-instant joint sampling and export field semantics (AI-C, UI-08)."""
from __future__ import annotations

import csv
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "runtime"))

from tracking_sample import (  # noqa: E402
    finite_vector,
    joint_mapping,
    sample_joint_state,
    snapshot_fields,
)
from experiment_results import ExperimentResultRecorder  # noqa: E402
from experiment_registry import experiment_registry  # noqa: E402
from trajectory_runtime import JointTrajectory  # noqa: E402


# qpos address != dof address != actuator index, and one hinge is driven by
# the second actuator (actuator order is deliberately not joint order).
MIXED_MODEL_XML = """
<mujoco model="mixed_addresses">
  <worldbody>
    <body><freejoint/><geom size=".1" mass="1"/>
      <body pos=".3 0 0"><joint name="hinge" type="hinge"/><geom size=".05" mass="1"/>
        <body pos=".2 0 0"><joint name="hinge_two" type="hinge"/><geom size=".05" mass="1"/>
          <body pos=".1 0 0"><joint name="slider" type="slide" axis="1 0 0"/><geom size=".05" mass="1"/></body>
        </body>
      </body>
    </body>
  </worldbody>
  <actuator>
    <motor name="act_hinge_two" joint="hinge_two" gear="1" ctrlrange="-5 5"/>
    <position name="act_hinge" joint="hinge" kp="10" ctrlrange="-3 3"/>
    <motor name="act_slider" joint="slider" gear="1" ctrlrange="-5 5"/>
  </actuator>
</mujoco>
"""


class TrackingSampleTests(unittest.TestCase):
    def setUp(self):
        self.model = mujoco.MjModel.from_xml_string(MIXED_MODEL_XML)
        self.data = mujoco.MjData(self.model)
        self.data.qpos[7] = 0.2
        self.data.qpos[8] = -0.1
        self.data.qvel[6] = 0.3
        self.data.qvel[7] = -0.4
        self.data.ctrl[:] = [1.25, 0.6, 2.0]
        self.reference = np.zeros(self.model.nq)
        self.reference[7] = 0.5
        self.reference[8] = -0.3

    def test_address_spaces_and_actuator_mapping_are_separate(self):
        mapping = joint_mapping(self.model)
        self.assertEqual(mapping.names, ("hinge", "hinge_two"))
        qpos = tuple(int(self.model.jnt_qposadr[j]) for j in (0, 1, 2) if int(self.model.jnt_type[j]) == 3)
        dof = tuple(int(self.model.jnt_dofadr[j]) for j in (0, 1, 2) if int(self.model.jnt_type[j]) == 3)
        self.assertEqual(mapping.qpos_indices, qpos)
        self.assertEqual(mapping.dof_indices, dof)
        # The actuator list is ordered by actuator id, not by joint order.
        self.assertEqual(mapping.actuator_indices, ((1,), (0,)))
        self.assertEqual(mapping.actuator_names, ("act_hinge_two", "act_hinge", "act_slider"))

    def test_sample_uses_qpos_dof_and_actuator_indices_independently(self):
        mapping = joint_mapping(self.model)
        sample = sample_joint_state(
            self.model, self.data, self.reference, mapping=mapping,
        )
        self.assertEqual(sample["position_rad"], [0.2, -0.1])
        self.assertEqual(sample["reference_rad"], [0.5, -0.3])
        self.assertAlmostEqual(sample["error_rad"][0], 0.3)
        self.assertAlmostEqual(sample["error_rad"][1], -0.2)
        self.assertEqual(sample["velocity_rad_s"], [0.3, -0.4])
        # The saved control input is the raw actuator vector, never the torque.
        self.assertEqual(sample["control_input"], [1.25, 0.6, 2.0])
        self.assertEqual(len(sample["actuator_torque_nm"]), 2)
        self.assertEqual(sample["joint_names"], ["hinge", "hinge_two"])

        scratch = mujoco.MjData(self.model)
        mujoco.mj_copyData(scratch, self.model, self.data)
        mujoco.mj_forward(self.model, scratch)
        np.testing.assert_allclose(
            [v if v is not None else np.nan for v in sample["actuator_torque_nm"]],
            scratch.qfrc_actuator[[6, 7]],
        )
        self.assertNotEqual(sample["actuator_torque_nm"], self.data.ctrl[:2].tolist())

    def test_sampling_does_not_mutate_the_live_state(self):
        signature = mujoco.mjtState.mjSTATE_INTEGRATION
        before = np.zeros(mujoco.mj_stateSize(self.model, signature))
        after = np.zeros_like(before)
        mujoco.mj_getState(self.model, self.data, before, signature)
        snapshot_fields(self.model, self.data, self.reference)
        mujoco.mj_getState(self.model, self.data, after, signature)
        np.testing.assert_array_equal(before, after)

    def test_missing_readings_are_none_not_zero(self):
        self.data.qvel[7] = np.nan
        sample = sample_joint_state(self.model, self.data, self.reference)
        self.assertEqual(sample["velocity_rad_s"][0], 0.3)
        self.assertIsNone(sample["velocity_rad_s"][1])
        self.assertEqual(sample["position_rad"], [0.2, -0.1])
        self.assertEqual(finite_vector([1.0, np.nan, np.inf], [0, 1, 2]), (1.0, None, None))
        self.assertEqual(finite_vector([1.0], [0, 1]), (1.0, None))

    def test_snapshot_fields_are_one_same_instant_read_for_both_paths(self):
        fields = snapshot_fields(self.model, self.data, self.reference)
        state = fields["tracking_joint_state"]
        self.assertEqual(state["position_rad"], [0.2, -0.1])
        self.assertEqual(state["reference_rad"], [0.5, -0.3])
        self.assertEqual(state["simulation_time_s"], float(self.data.time))
        self.assertEqual(fields["simulation_time_s"], float(self.data.time))
        self.assertEqual(len(fields["actuator_torque_nm"]), self.model.nv)
        self.assertEqual(len(fields["control_input"]), self.model.nu)
        self.assertEqual(fields["tracking_joint_map"]["qpos_indices"], [7, 8])
        self.assertEqual(fields["tracking_joint_map"]["dof_indices"], [6, 7])
        self.assertEqual(fields["tracking_joint_map"]["actuator_indices"], [[1], [0]])
        np.testing.assert_allclose(
            fields["actuator_torque_nm"][[6, 7]],
            [v if v is not None else np.nan for v in state["actuator_torque_nm"]],
        )


class RecorderExportTests(unittest.TestCase):
    def setUp(self):
        self.model = mujoco.MjModel.from_xml_string(MIXED_MODEL_XML)
        self.data = mujoco.MjData(self.model)
        self.data.qpos[7] = 0.2
        self.data.qpos[8] = -0.1
        self.data.qvel[6] = 0.3
        self.data.qvel[7] = -0.4
        self.data.ctrl[:] = [1.25, 0.6, 2.0]

    def snapshot(self, **overrides):
        fields = snapshot_fields(self.model, self.data, None)
        values = dict(
            time=float(self.data.time),
            qpos=self.data.qpos.copy(),
            qvel=self.data.qvel.copy(),
            ctrl=self.data.ctrl.copy(),
            target_qpos=None,
            target_qvel=None,
            ctrlrange=self.model.actuator_ctrlrange.copy(),
            joint_names=list(fields["tracking_joint_names"]),
            tracking_run_id="run-project-1",
            source="project",
        )
        values.update(fields)
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_csv_keeps_ctrl_and_actuator_torque_separate_and_matches_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = ExperimentResultRecorder(None, 100.0, output_directory=directory)
            first = self.snapshot()
            first_torque = np.asarray(first.actuator_torque_nm).copy()
            recorder.observe(first)
            self.data.time = 0.01
            self.data.ctrl[:] = [0.5, 0.2, 0.7]
            self.data.qpos[7] += 0.01
            recorder.observe(self.snapshot())
            output = recorder.export()

            with (output / "states.csv").open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 2)
            row = rows[0]
            self.assertEqual(row["time_s"], "0.0")
            self.assertEqual(float(row["ctrl_0"]), 1.25)
            self.assertEqual(float(row["ctrl_1"]), 0.6)
            self.assertEqual(float(row["ctrl_2"]), 2.0)
            self.assertEqual(len([key for key in row if key.startswith("actuator_torque_")]),
                             self.model.nv)
            for index, expected in enumerate(first_torque):
                self.assertEqual(float(row[f"actuator_torque_{index}"]), float(expected))
            self.assertNotEqual(row["ctrl_0"], row["actuator_torque_6"])
            # No effective target for this ordinary project: blank, never zero.
            self.assertEqual(row["qref_0"], "")
            self.assertEqual(row["error_0"], "")
            self.assertEqual(float(row["qpos_7"]), 0.2)

            manifest = json.loads((output / "tracking_export.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["source"], "project")
            self.assertEqual(manifest["tracking_run_id"], "run-project-1")
            self.assertEqual(manifest["joint_mapping"]["qpos_indices"], [7, 8])
            self.assertIn("not necessarily torque", manifest["units"]["ctrl"])
            self.assertIn("never filled with zero", manifest["empty"])
            experiment = json.loads((output / "experiment.json").read_text(encoding="utf-8"))
            self.assertEqual(experiment["source"], "project")
            metrics = json.loads((output / "metrics.json").read_text(encoding="utf-8"))
            self.assertIn("peak_abs_actuator_torque_nm", metrics)
            self.assertIn("final_actuator_torque_nm", metrics)

    def test_missing_torque_is_an_empty_csv_cell_not_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = ExperimentResultRecorder(None, 100.0, output_directory=directory)
            recorder.observe(self.snapshot(actuator_torque_nm=np.full(self.model.nv, np.nan)))
            path = Path(directory) / "states.csv"
            recorder._write_csv(path, recorder._samples)
            with path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(rows[0]["actuator_torque_0"], "")
            self.assertEqual(rows[0]["actuator_torque_6"], "")
            self.assertEqual(rows[0]["qref_0"], "")
            self.assertEqual(float(rows[0]["qpos_7"]), 0.2)

    def test_legacy_snapshot_without_torque_keeps_old_column_set(self):
        experiment = experiment_registry.create("ur5e_pd_tracking")
        recorder = ExperimentResultRecorder(experiment, 100.0)
        snapshot = SimpleNamespace(
            time=0.0, qpos=np.zeros(6), qvel=np.zeros(6), ctrl=np.zeros(6),
            target_qpos=np.zeros(6), target_qvel=None, ctrlrange=np.zeros((6, 2)),
            joint_names=[],
        )
        recorder.observe(snapshot)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "states.csv"
            recorder._write_csv(path, recorder._samples)
            header = path.read_text(encoding="utf-8-sig").splitlines()[0].split(",")
            self.assertNotIn("actuator_torque_0", header)
            self.assertEqual(header[-1], "ctrl_5")
            self.assertEqual(header[:7], ["time_s", "qpos_0", "qpos_1", "qpos_2", "qpos_3", "qpos_4", "qpos_5"])

    def test_ur10_export_labels_current_estimate_and_model_predictions(self):
        from reference_results import export_reference_results
        with tempfile.TemporaryDirectory() as directory:
            output = export_reference_results(
                0, "archive", 0.15, None, "run-ui08-ur10", Path(directory))
            manifest = json.loads((output / "运行配置与校验.json").read_text(encoding="utf-8"))
            groups = manifest["column_groups"]
            self.assertIn("measured_torque_Nm_J1", groups["current_estimate"])
            self.assertIn("model_torque_nonlinear_friction_Nm_J6", groups["model_prediction"])
            self.assertIn("不是独立力矩传感器实测", manifest["torque_semantics"]["current_estimate"])
            self.assertIn("不是控制器实际施加力矩", manifest["torque_semantics"]["model_prediction"])
            header = (output / "CSV数据/trajectory_0.csv").read_text(
                encoding="utf-8-sig").splitlines()[0].split(",")
            for name in ("measured_torque_Nm_J1", "measured_current_A_J1",
                         "model_torque_friction_off_Nm_J1",
                         "model_torque_nonlinear_friction_Nm_J1"):
                self.assertIn(name, header)


class ReworkRegressionTests(unittest.TestCase):
    """Regressions for the seven AI-C acceptance findings (F1-F4; F5/F6/S2 are JS)."""

    @staticmethod
    def frame(time, **overrides):
        values = dict(time=time, qpos=[0.1, 0.2], qvel=[0.0, 0.0], ctrl=[0.1, 0.2],
                      actuator_torque_nm=[3.0, 4.0], tracking_run_id="run-A")
        values.update(overrides)
        return SimpleNamespace(**values)

    @staticmethod
    def rows(path):
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_f1_waypoint_keeps_received_effective_target_and_error(self):
        experiment = experiment_registry.create("ur5e_pd_waypoint_tracking")
        target = JointTrajectory(experiment.trajectory).sample(1.0)
        with tempfile.TemporaryDirectory() as directory:
            recorder = ExperimentResultRecorder(experiment, 100.0, output_directory=directory)
            recorder.observe(SimpleNamespace(
                time=1.0, qpos=[0.0] * 6, qvel=[0.0] * 6, ctrl=[0.0] * 6,
                target_qpos=target.qpos, target_qvel=target.qvel,
                actuator_torque_nm=[3.0] * 6, tracking_run_id="waypoint"))
            row = self.rows(recorder.export() / "states.csv")[0]
            self.assertAlmostEqual(float(row["qref_0"]), float(target.qpos[0]), places=12)
            self.assertAlmostEqual(float(row["error_0"]), float(target.qpos[0]), places=12)

    def test_f1_waypoint_plan_fallback_uses_zero_origin_not_first_recorded_time(self):
        experiment = experiment_registry.create("ur5e_pd_waypoint_tracking")
        trajectory = JointTrajectory(experiment.trajectory)
        with tempfile.TemporaryDirectory() as directory:
            recorder = ExperimentResultRecorder(experiment, 100.0, output_directory=directory)
            recorder.observe(SimpleNamespace(
                time=1.0, qpos=[0.0] * 6, qvel=[0.0] * 6, ctrl=[0.0] * 6,
                actuator_torque_nm=[3.0] * 6, tracking_run_id="waypoint-fallback"))
            row = self.rows(recorder.export() / "states.csv")[0]
            expected = trajectory.sample(1.0).qpos[0]
            self.assertAlmostEqual(float(row["qref_0"]), float(expected), places=12)
            self.assertAlmostEqual(float(row["error_0"]), float(expected), places=12)
        with tempfile.TemporaryDirectory() as directory:
            recorder = ExperimentResultRecorder(experiment, 100.0, output_directory=directory)
            recorder.set_trajectory_start_time(0.5)
            recorder.observe(SimpleNamespace(
                time=1.0, qpos=[0.0] * 6, qvel=[0.0] * 6, ctrl=[0.0] * 6,
                actuator_torque_nm=[3.0] * 6, tracking_run_id="waypoint-origin"))
            row = self.rows(recorder.export() / "states.csv")[0]
            self.assertAlmostEqual(
                float(row["qref_0"]), float(trajectory.sample(0.5).qpos[0]), places=12)

    def test_f2_missing_ctrl_in_first_middle_last_frame_keeps_columns_and_json(self):
        for missing in (0, 1, 2):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as directory:
                recorder = ExperimentResultRecorder(None, 100.0, output_directory=directory)
                for index in range(3):
                    recorder.observe(self.frame(
                        index * 0.1, tracking_run_id="run-F2",
                        ctrl=None if index == missing else [0.1, 0.2],
                        actuator_torque_nm=[5.0, 6.0]))
                output = recorder.export()
                rows = self.rows(output / "states.csv")
                self.assertEqual(rows[missing]["ctrl_0"], "")
                self.assertEqual(rows[missing]["ctrl_1"], "")
                self.assertEqual(
                    [float(rows[missing]["actuator_torque_0"]),
                     float(rows[missing]["actuator_torque_1"])], [5.0, 6.0])
                for index in range(3):
                    if index != missing:
                        self.assertAlmostEqual(float(rows[index]["ctrl_0"]), 0.1)
                        self.assertAlmostEqual(float(rows[index]["ctrl_1"]), 0.2)
                    self.assertEqual(len(rows[index]), len(rows[0]))
                metrics_text = (output / "metrics.json").read_text(encoding="utf-8")
                self.assertNotIn("NaN", metrics_text)
                self.assertNotIn("Infinity", metrics_text)
                metrics = json.loads(metrics_text)
                self.assertEqual(len(metrics["peak_abs_ctrl"]), 2)
                if missing == 2:
                    self.assertEqual(metrics["final_ctrl"], [None, None])

    def test_f2_ctrlrange_sets_width_when_ctrl_is_missing_on_every_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = ExperimentResultRecorder(None, 100.0, output_directory=directory)
            recorder.observe(SimpleNamespace(
                time=0.0, qpos=[0.1, 0.2], qvel=[0.0, 0.0], ctrl=None,
                ctrlrange=np.array([[-1.0, 1.0], [-1.0, 1.0]]),
                actuator_torque_nm=[5.0, 6.0], tracking_run_id="run-F2-range"))
            output = recorder.export()
            header = (output / "states.csv").read_text(
                encoding="utf-8-sig").splitlines()[0].split(",")
            self.assertIn("ctrl_0", header)
            self.assertIn("ctrl_1", header)
            row = self.rows(output / "states.csv")[0]
            self.assertEqual([row["ctrl_0"], row["ctrl_1"]], ["", ""])
            self.assertEqual(
                [float(row["actuator_torque_0"]), float(row["actuator_torque_1"])], [5.0, 6.0])

    def test_f3_run_change_is_rejected_before_metadata_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = ExperimentResultRecorder(None, 100.0, output_directory=directory)
            recorder.observe(self.frame(1.0, tracking_run_id="run-A"))
            with self.assertRaises((ValueError, RuntimeError)):
                recorder.observe(self.frame(
                    0.0, tracking_run_id="run-B", qpos=[0.7, 0.8]))
            output = recorder.export()
            manifest = json.loads(
                (output / "tracking_export.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["tracking_run_id"], "run-A")
            rows = self.rows(output / "states.csv")
            self.assertEqual(len(rows), 1)
            self.assertEqual(float(rows[0]["time_s"]), 1.0)
            self.assertEqual(float(rows[0]["qpos_0"]), 0.1)

    def test_f4_missing_final_torque_does_not_reuse_previous_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = ExperimentResultRecorder(None, 100.0, output_directory=directory)
            recorder.observe(self.frame(0.0, tracking_run_id="run-F4"))
            recorder.observe(self.frame(
                0.1, tracking_run_id="run-F4", actuator_torque_nm=None))
            output = recorder.export()
            metrics = json.loads((output / "metrics.json").read_text(encoding="utf-8"))
            last = metrics.get("final_actuator_torque_nm")
            self.assertTrue(last is None or last == [None, None])
            self.assertEqual(metrics["peak_abs_actuator_torque_nm"], [3.0, 4.0])
            row = self.rows(output / "states.csv")[-1]
            self.assertEqual(row["actuator_torque_0"], "")
            self.assertEqual(row["actuator_torque_1"], "")


if __name__ == "__main__":
    unittest.main()
