"""Numerical integrity and the pause/resume regression of the reference workbench."""
from pathlib import Path
import importlib.util
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace

import mujoco
import numpy as np
from scipy.io import loadmat

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT / "runtime"))
from reference_replay import load_trajectory
from reference_results import export_reference_results, ReferenceCommand, ReferenceResultBridge
from simulation_control import SimulationControlCommand


class ReferenceWorkbenchTests(unittest.TestCase):
    def test_resume_keeps_reference_origin_and_pose(self):
        spec = importlib.util.spec_from_file_location("reference_replay_player_test", ROOT/"controllers/common/reference_replay_player.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        player = module.ReferenceReplayPlayer()
        model = mujoco.MjModel.from_xml_path(str(ROOT/"ur10/models/ur10_extfric.xml"))
        data = mujoco.MjData(model)
        player.receive_model(SimpleNamespace(model=model,data=data))
        player.set_parameter("trajectory",0)
        player.on_simulation_command(SimulationControlCommand(action="run"))
        data.time=2.0
        player.step(SimpleNamespace(model=model,data=data))
        pose=data.qpos.copy()
        player.on_simulation_command(SimulationControlCommand(action="pause"))
        player.on_simulation_command(SimulationControlCommand(action="run"))
        self.assertEqual(player._start_time,0)
        np.testing.assert_array_equal(data.qpos,pose)
        player.on_simulation_command(SimulationControlCommand(action="reset"))
        np.testing.assert_array_equal(data.qpos,load_trajectory(0,False).q_actual_rad[0])

    def test_segment_export_preserves_original_samples_and_residual_sign(self):
        item=load_trajectory(0,True)
        until=1.003
        with tempfile.TemporaryDirectory() as directory:
            output=export_reference_results(0,"recompute",until,3,"test-run",Path(directory))
            manifest=json.loads((output/"运行配置与校验.json").read_text())
            data=loadmat(output/"MAT数据/trajectory_0.mat")
            count=int(np.searchsorted(item.time_s,until,side="right"))
            self.assertFalse(manifest["complete"])
            self.assertEqual(manifest["sample_count"],count)
            self.assertLessEqual(manifest["last_sample_s"],until)
            np.testing.assert_array_equal(data["time_s"].reshape(-1),item.time_s[:count])
            np.testing.assert_allclose(data["residual_with_friction_Nm"],item.recompute["total_torque_Nm"][:count]-item.actual_torque_est_Nm[:count],rtol=0,atol=0)
            self.assertEqual(len(list((output/"python图像").glob("*.png"))),3)
            self.assertTrue((output/"CSV数据/trajectory_0.csv").is_file())
            self.assertTrue((output/"配置快照/power_friction.json").is_file())

    def test_export_rejects_stale_run_and_open_rejects_arbitrary_directory(self):
        replies=[]
        bridge=ReferenceResultBridge(replies.append,lambda:(None,"current"))
        bridge.on_command(ReferenceCommand(run_id="old",request_id="stale"))
        self.assertEqual(replies[-1].status,"error")
        bridge.on_command(ReferenceCommand(action="open_results",directory=str(ROOT)))
        self.assertEqual(replies[-1].status,"error")

    def test_corrected_export_records_selected_model_and_residual(self):
        item = load_trajectory(7, include_recompute=True)
        with tempfile.TemporaryDirectory() as directory:
            output = export_reference_results(7, output_root=Path(directory))
            manifest = json.loads((output / "运行配置与校验.json").read_text())
            data = loadmat(output / "MAT数据/trajectory_7.mat")
            self.assertEqual(manifest["source"], "corrected")
            self.assertEqual(manifest["applied_collision_exclusion"], ["forearm_link", "wrist_2_link"])
            total = item.recompute["corrected_rigid_torque_Nm"] + item.friction_torque_Nm
            np.testing.assert_array_equal(data["corrected_torque_nonlinear_friction_Nm"], total)
            np.testing.assert_array_equal(data["residual_with_friction_Nm"], total - item.actual_torque_est_Nm)
            np.testing.assert_array_equal(data["model_torque_nonlinear_friction_Nm"],
                                          item.identified_torque_nonlinear_friction_Nm)

    def test_endpoint_float_noise_keeps_the_last_sample_and_records_joint_scope(self):
        item = load_trajectory(0, include_recompute=False)
        endpoint = float(item.time_s[-1]) - 1e-12
        early = float(item.time_s[-10])
        with tempfile.TemporaryDirectory() as directory:
            full = export_reference_results(0, "archive", endpoint, None, "run", Path(directory))
            cfg = json.loads((full / "运行配置与校验.json").read_text(encoding="utf-8"))
            self.assertTrue(cfg["complete"])
            self.assertEqual(cfg["sample_count"], item.sample_count)
            self.assertIsNone(cfg["selected_joint"])
            self.assertEqual(cfg["joint_scope"], "all_joints")
            self.assertEqual(cfg["last_sample_s"], float(item.time_s[-1]))

            part = export_reference_results(0, "archive", early, 4, "run", Path(directory))
            partial = json.loads((part / "运行配置与校验.json").read_text(encoding="utf-8"))
            self.assertFalse(partial["complete"])
            self.assertEqual(partial["sample_count"], int(np.searchsorted(item.time_s, early, side="right")))
            self.assertEqual(partial["selected_joint"], 5)
            self.assertEqual(partial["joint_scope"], "selected_joint")

if __name__ == "__main__": unittest.main()
