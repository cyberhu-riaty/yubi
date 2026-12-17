"""Regression tests for the planning findings in the 2026-12-15 review."""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "runtime"))

from official_api import messages  # noqa: E402
from planning_bridge import PlanningCommand, TrajectoryPlanner  # noqa: E402


def bounded_model() -> mujoco.MjModel:
    return mujoco.MjModel.from_xml_string(
        '<mujoco><compiler angle="radian"/><worldbody><body>'
        '<joint name="j1" type="hinge" range="-3 3" limited="true"/>'
        '<geom size=".1" mass="1"/>'
        '</body></worldbody></mujoco>'
    )


class PlanningReviewTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.model = bounded_model()
        self.frames = []
        self.planner = TrajectoryPlanner(self.frames.append, self.directory.name)
        self.planner.receive_model(SimpleNamespace(model=self.model))

    def plan(self, **kwargs):
        self.planner.on_command(PlanningCommand(action="plan", **kwargs))
        return self.frames[-1]

    def test_stale_plan_command_cannot_execute_new_plan(self):
        first = self.plan(waypoints=((0.0,), (0.2,)), velocity_limits=(1.0,))
        second = self.plan(waypoints=((0.0,), (0.3,)), velocity_limits=(1.0,))
        self.assertTrue(first.plan_id and second.plan_id)
        self.assertNotEqual(first.plan_id, second.plan_id)
        self.planner.on_command(PlanningCommand(action="execute", plan_id=first.plan_id))
        self.assertFalse(self.planner.executing)
        self.planner.on_command(PlanningCommand(action="execute", plan_id=second.plan_id))
        self.assertTrue(self.planner.executing)

    def test_waypoints_and_each_limit_are_read_from_the_same_draft(self):
        result = self.plan(
            waypoints=((0.0,), (0.2,), (0.4,)),
            velocity_limits=(0.2,),
            acceleration_limits=(1.0,),
            jerk_limits=(200.0,),
        )
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(result.waypoint_count, 3)
        self.assertGreater(result.duration_s, 1.0)
        self.assertLessEqual(result.max_joint_velocity, 0.200001)
        self.assertLessEqual(result.max_joint_acceleration, 1.000001)

        # The explicit waypoints became the shared draft: planning again without
        # resending them must not fall back to "0 waypoints".
        again = self.plan(
            velocity_limits=(0.2,),
            acceleration_limits=(1.0,),
            jerk_limits=(200.0,),
        )
        self.assertEqual(again.status, "completed", again.reason)
        self.assertEqual(again.waypoint_count, 3)
        self.assertEqual(self.planner.waypoints, [[0.0], [0.2], [0.4]])

    def test_acceleration_only_override_does_not_change_the_default_velocity(self):
        result = self.plan(
            waypoints=((0.0,), (0.1,)),
            acceleration_limits=(0.1,),
        )
        self.assertEqual(result.status, "completed", result.reason)
        self.assertLessEqual(result.max_joint_acceleration, 0.10001)
        # Velocity stayed at the model-derived default (a full circle per second),
        # proving the acceleration-only override did not discard the whole group.
        self.assertAlmostEqual(result.velocity_limits[0], 6.0, places=6)

    def test_negative_or_wrong_length_limit_is_rejected_instead_of_defaulted(self):
        result = self.plan(waypoints=((0.0,), (0.1,)), velocity_limits=(-0.2,))
        self.assertEqual(result.status, "failed")
        self.assertIn("速度限值", result.reason)
        self.assertIsNone(self.planner._trajectory_positions)

    def test_joint_position_bounds_reject_endpoint_and_unwrapped_path(self):
        too_far = self.plan(waypoints=((2.8,), (3.1,)))
        self.assertEqual(too_far.status, "failed")
        self.assertIn("J1", too_far.reason)
        self.assertIn("上限", too_far.reason)
        self.assertIsNone(self.planner._trajectory_positions)

        # Both input endpoints are inside [-3, 3], but angular unwrapping turns
        # the second into 3.383..., i.e. the executed path would leave the range.
        wrapped = self.plan(waypoints=((2.9,), (-2.9,)))
        self.assertEqual(wrapped.status, "failed")
        self.assertIn("J1", wrapped.reason)
        self.assertIsNone(self.planner._trajectory_positions)

    def test_execution_uses_simulation_time_and_waits_while_paused(self):
        planned = self.plan(waypoints=((0.0,), (0.2,)), velocity_limits=(1.0,),
                            acceleration_limits=(4.0,), jerk_limits=(1000.0,))
        self.assertEqual(planned.status, "completed", planned.reason)
        data = mujoco.MjData(self.model)
        data.time = 0.0
        self.planner.on_step(messages.StepEvent(model=self.model, data=data))

        self.planner.on_command(PlanningCommand(action="execute"))
        self.assertEqual(self.planner.latest.execution_status, "ready")
        # No time passes while paused: neither the wall clock nor repeated
        # StepEvents may advance the target.
        before = len(self.frames)
        for _ in range(5):
            time.sleep(0.01)
            self.planner.on_step(messages.StepEvent(model=self.model, data=data))
        self.assertGreaterEqual(len(self.frames), before)
        self.assertEqual(self.planner.execution_progress, 0.0)
        self.assertEqual(self.planner.latest.execution_status, "ready")

        data.time = 0.5 * self.planner.execution_duration
        self.planner.on_step(messages.StepEvent(model=self.model, data=data))
        self.assertAlmostEqual(self.planner.execution_progress, 0.5, places=6)
        self.assertEqual(self.planner.latest.execution_status, "running")
        midpoint = next(frame.ctrl_target for frame in reversed(self.frames)
                        if hasattr(frame, "ctrl_target"))
        self.assertAlmostEqual(float(midpoint[0]), 0.1, places=5)

        # Repeated same simulation time is a pause even before a host callback.
        self.planner.on_step(messages.StepEvent(model=self.model, data=data))
        self.assertEqual(self.planner.latest.execution_status, "ready")

    def test_first_step_without_prior_observation_sets_origin_and_sends_start_target(self):
        planned = self.plan(waypoints=((0.0,), (0.2,)), velocity_limits=(1.0,),
                            acceleration_limits=(4.0,), jerk_limits=(1000.0,))
        self.assertEqual(planned.status, "completed", planned.reason)
        self.planner.on_command(PlanningCommand(action="execute"))
        data = mujoco.MjData(self.model)
        data.time = 0.002
        self.planner.on_step(messages.StepEvent(model=self.model, data=data))
        target = next(frame.ctrl_target for frame in reversed(self.frames)
                      if hasattr(frame, "ctrl_target"))
        self.assertAlmostEqual(float(target[0]), 0.0, places=6)
        self.assertEqual(self.planner.execution_progress, 0.0)
        data.time = 0.002 + 0.5 * self.planner.execution_duration
        self.planner.on_step(messages.StepEvent(model=self.model, data=data))
        self.assertAlmostEqual(self.planner.execution_progress, 0.5, places=6)

    def test_record_request_is_consumed_once_and_duplicate_has_a_reason(self):
        self.assertFalse(self.planner.consume_record_request())
        self.planner.on_command(PlanningCommand(action="record_waypoint"))
        self.assertTrue(self.planner.consume_record_request())
        self.assertFalse(self.planner.consume_record_request())
        count, notice = self.planner.record_current_pose([0.0])
        self.assertEqual(count, 1)
        self.assertIn("已记录第 1", notice)
        count, notice = self.planner.record_current_pose([0.0])
        self.assertEqual(count, 1)
        self.assertIn("姿态未变化", notice)
        self.planner.publish_waypoint_count(notice)
        self.assertEqual(self.frames[-1].notice, notice)
        self.assertEqual(self.frames[-1].waypoint_count, 1)
        self.assertIn("已忽略", self.frames[-1].notice)

    def test_model_switch_discards_old_draft_result_and_execution(self):
        self.plan(waypoints=((0.0,), (0.2,)), velocity_limits=(1.0,))
        self.planner.on_command(PlanningCommand(action="execute"))
        self.assertIsNotNone(self.planner.latest)
        other = bounded_model()
        self.planner.receive_model(SimpleNamespace(model=other))
        self.assertEqual(self.planner.waypoints, [])
        self.assertEqual(self.planner.latest.status, "idle")
        self.assertEqual(self.planner.latest.waypoint_count, 0)
        self.assertFalse(self.planner.executing)
        self.assertIsNone(self.planner._trajectory_positions)
        self.assertEqual(self.frames[-1].status, "idle")

    def test_consecutive_plans_do_not_overwrite_each_other(self):
        first = self.plan(waypoints=((0.0,), (0.1,)))
        first_dir = Path(first.output_path)
        first_hash = (first_dir / "轨迹.csv").read_bytes()
        second = self.plan(waypoints=((0.0,), (0.2,)))
        self.assertEqual(second.status, "completed", second.reason)
        self.assertNotEqual(second.output_path, first.output_path)
        self.assertTrue((Path(second.output_path) / "轨迹.csv").is_file())
        self.assertEqual((first_dir / "轨迹.csv").read_bytes(), first_hash)


if __name__ == "__main__":
    unittest.main()
