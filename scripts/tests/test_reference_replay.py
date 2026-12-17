"""Checks for the processed UR10 reference dataset used by the replay panel."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "runtime"))

from reference_replay import (  # noqa: E402
    JOINT_NAMES,
    REFERENCE_MODEL,
    list_trajectories,
    load_trajectory,
    reference_directory,
)


class ReferenceReplayTests(unittest.TestCase):
    def test_all_ten_processed_trajectories_are_discoverable(self):
        items = list_trajectories()
        self.assertEqual([item["index"] for item in items], list(range(10)))
        self.assertTrue(all(item["available"] for item in items))
        self.assertTrue((reference_directory() / "trajectory_1_identified_results.mat").is_file())

    def test_trajectory_shapes_and_payload(self):
        item = load_trajectory(0, include_recompute=True)
        self.assertEqual(item.sample_count, 1129)
        self.assertEqual(item.q_actual_rad.shape, (1129, 6))
        self.assertEqual(item.actual_current_A.shape, (1129, 6))
        payload = item.payload(include_recompute=True)
        self.assertEqual(payload["joint_names"], list(JOINT_NAMES))
        self.assertEqual(len(payload["time_s"]), 1129)
        for key in (
            "measured_current_A",
            "measured_torque_Nm",
            "model_torque_friction_off_Nm",
            "model_torque_nonlinear_friction_Nm",
            "target_moment_Nm",
            "recompute_torque_friction_off_Nm",
        ):
            self.assertIn(key, payload["series"])
        self.assertEqual(payload["recompute"]["status"], "match")
        self.assertEqual(payload["source"]["raw_rtde_available"], False)

    def test_interpolation_hits_archived_first_and_last_samples(self):
        item = load_trajectory(7, include_recompute=False)
        q0, dq0 = item.interpolate_state(0.0)
        qn, dqn = item.interpolate_state(1e9)
        self.assertTrue((q0 == item.q_actual_rad[0]).all())
        self.assertTrue((dq0 == item.dq_actual_rad_s[0]).all())
        self.assertTrue((qn == item.q_actual_rad[-1]).all())
        self.assertTrue((dqn == item.dq_actual_rad_s[-1]).all())

    def test_contact_sensitive_trajectories_are_explicit(self):
        one = load_trajectory(1, include_recompute=True)
        seven = load_trajectory(7, include_recompute=True)
        self.assertEqual(one.recompute["status"], "contact_sensitive")
        self.assertEqual(seven.recompute["status"], "contact_sensitive")
        self.assertGreater(one.recompute["max_abs_diff_nm"], 1.0)
        self.assertGreater(seven.recompute["max_abs_diff_nm"], 1.0)
        self.assertIn("forearm", " ".join(one.recompute["contact_pairs"]))
        self.assertGreater(one.recompute["contact_sample_count"], 0)
        self.assertGreater(seven.recompute["contact_sample_count"], 0)

    def test_contact_correction_removes_wrist_spikes_on_affected_frames(self):
        model = mujoco.MjModel.from_xml_path(str(REFERENCE_MODEL))
        for index in (1, 7):
            with self.subTest(trajectory=index):
                item = load_trajectory(index, include_recompute=True)
                recompute = item.recompute
                correction = recompute["contact_correction"]
                self.assertEqual(correction["excluded_body_pair"], ["forearm_link", "wrist_2_link"])
                self.assertEqual(correction["corrected_sample_count"], recompute["contact_sample_count"])
                original = recompute["rigid_torque_Nm"]
                corrected = recompute["corrected_rigid_torque_Nm"]
                expected_delta = np.zeros_like(original)
                data = mujoco.MjData(model)
                for row in range(item.sample_count):
                    data.qpos[:] = item.q_actual_rad[row]
                    data.qvel[:] = item.dq_actual_rad_s[row]
                    data.qacc[:] = item.ddq_actual_rad_s2[row]
                    mujoco.mj_inverse(model, data)
                    expected_delta[row] = data.qfrc_constraint
                np.testing.assert_allclose(corrected - original, expected_delta, atol=1e-10, rtol=0)
                self.assertGreater(np.max(np.abs(corrected[:, 3:5] - original[:, 3:5])), 100)
                payload = item.payload()
                series = payload["series"]
                total = corrected + item.friction_torque_Nm
                wrist_error = (total - item.actual_torque_est_Nm)[:, 3:5]
                self.assertTrue(np.all(np.sqrt(np.mean(wrist_error**2, axis=0)) < 1.4))
                np.testing.assert_array_equal(series["corrected_torque_nonlinear_friction_Nm"], total)
                np.testing.assert_array_equal(series["corrected_current_nonlinear_friction_A"],
                                              total / item.torque_constant_Nm_per_A)
                np.testing.assert_array_equal(series["model_torque_nonlinear_friction_Nm"],
                                              item.identified_torque_nonlinear_friction_Nm)
                self.assertNotIn("corrected_rigid_torque_Nm", payload["recompute"])

    def test_noncontact_trajectories_recompute_within_tolerance(self):
        for index in (0, 2, 3, 4, 5, 6, 8, 9):
            item = load_trajectory(index, include_recompute=True)
            self.assertEqual(item.recompute["status"], "match", index)
            self.assertNotIn("contact_correction", item.recompute)
            self.assertLessEqual(item.recompute["max_abs_diff_nm"], 1e-5)


if __name__ == "__main__":
    unittest.main()
