"""Simulation-boundary tests, without web sockets, a device or project writes."""
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import json
import sys
import unittest
from unittest.mock import patch

import mujoco

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "runtime"))
from compare_experiments import _read_curves, _summary, _write_report
from observation_bridge import ObservationBridge, ObservationCommand
from runtime_engine import _ViewportStateSnapshot
from experiment_bridge import ExperimentRunner


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.model = mujoco.MjModel.from_xml_string(
            '<mujoco><worldbody><body><joint name="axis"/><geom size=".1" mass="1"/>'
            '</body></worldbody><actuator><motor joint="axis" gear="4"/></actuator></mujoco>')
        self.data = mujoco.MjData(self.model)
        self.data.time = 3.25
        self.data.ctrl[0] = 2
        self.bridge = ObservationBridge(None, None, lambda: (self.model, self.data, 0, None, 0))
        self.bridge.capture("run1")

    def test_snapshots_match_with_gear_and_nonzero_origin(self):
        snapshots = []
        runner = ExperimentRunner(None, None, None, None)
        runner.receive_model(SimpleNamespace(model=self.model, data=self.data))
        runner.run_id = "run1"
        runner._recorder = SimpleNamespace(observe=snapshots.append)
        runner._record_current_state()
        cli = _ViewportStateSnapshot(SimpleNamespace(state=[], state_sig=0), self.data, self.model, "run1")
        self.assertEqual(snapshots[0].trajectory_start_time, 3.25)
        for frame in (snapshots[0], cli, self.bridge._rows[-1]):
            self.assertEqual(frame.tracking_run_id, "run1")
            self.assertEqual(frame.simulation_time_s, 3.25)
            self.assertEqual(frame.actuator_torque_nm.tolist(), [8.])
            self.assertEqual(frame.control_input.tolist(), [2.])
            self.assertEqual(frame.tracking_joint_names, ["axis"])
        self.assertEqual(self.data.qfrc_actuator.tolist(), [0.])

    def test_readback_not_requested_value_or_queue_receipt(self):
        applied = SimpleNamespace(applied_count=0)
        applied.on_update = lambda message: setattr(applied, "applied_count", applied.applied_count + 1)
        self.bridge.applier = applied
        def table(_):
            return {"pd·KD": dict(parameter="KD", range=[0,500], value=219.9)}
        with patch("parameter_bridge.collect_parameters", table):
            for run, value in [("run1",-1.), ("old", 220.), ("run1", float("nan")), ("run1",220.)]:
                self.bridge.on_command(ObservationCommand("apply",run,str(value),"pd·KD",value))
        self.assertEqual(applied.applied_count,1)
        self.assertTrue(all("error" in r for r in list(self.bridge.outcomes)[:-1]))
        self.assertEqual(self.bridge.outcomes[-1]["value"],219.9)
        self.assertEqual(self.bridge.outcomes[-1]["elapsed_s"],3.25)
        self.bridge.capture("run2")
        self.assertFalse(self.bridge.outcomes)
        self.assertEqual(len(self.bridge._rows),1)
        self.assertEqual(self.bridge._rows[0].tracking_run_id,"run2")

    def test_nullable_comparison_export(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)
            (dest / "states.csv").write_text("time_s,qpos_0,qref_0,error_0,ctrl_0\n0,1,2,1,3\n1,1,,,\n2,1,2,1,2\n")
            curves = _read_curves(dest)
            self.assertEqual(curves["ctrl"], [[3.], [None], [2.]])
            metrics = {"peak_abs_ctrl":[None,3.], "rms_ctrl":[None], "overall_rmse_rad":None}
            summary = _summary(metrics)
            self.assertIsNone(summary["rms_ctrl"])
            self.assertEqual(summary["peak_ctrl"],3.)
            _write_report(dest,[dict(name="test",key="test",metrics=metrics,summary=summary,curves=curves)])
            self.assertIsNone(json.loads((dest/"comparison.json").read_text())["runs"][0]["curves"]["error"][1][0])
            self.assertIn("<td>—</td>",(dest/"comparison.html").read_text())


if __name__ == "__main__":
    unittest.main()
