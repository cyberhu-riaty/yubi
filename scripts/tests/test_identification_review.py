"""The identification UI command must actually run sampling -> fitting and be cancellable."""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(ROOT / "controllers" / "common"))

import parameter_identification as core  # noqa: E402
import parameter_identification_plugin as plugin_module  # noqa: E402
from identification_bridge import IdentificationCommand, IdentificationState, Publisher  # noqa: E402

MODEL_PATH = str(ROOT / "模型/universal_robots_ur5e/ur5e_torque.xml")


class FakeCollected:
    step_count = 42


class IdentificationReviewTests(unittest.TestCase):
    def wait_state(self, plugin, expected, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if plugin.state == expected:
                return
            time.sleep(0.005)
        self.fail(f"state did not become {expected!r}; last={plugin.state!r} log={plugin.log!r}")

    def test_begin_command_runs_sampling_then_identification(self):
        plugin = plugin_module.ParameterIdentificationPlugin(MODEL_PATH)
        self.assertTrue(plugin.supported)
        count = len(plugin.identifiable_parameters)
        samples = []

        def fake_collect(path, duration, progress_callback=None, cancel_event=None):
            samples.append((path, duration))
            if progress_callback:
                progress_callback(21, 42, 0.5)
            return FakeCollected()

        fake_result = SimpleNamespace(
            elapsed_time=0.25,
            estimates=np.array([3.0 + i / 10 for i in range(count)]),
            residual_history=[1.0, 0.2],
            rollout_count=2,
        )
        identified = []

        def fake_identify(data, parameters, stride=5, max_iterations=25,
                          print_result=print, progress_callback=None, cancel_event=None):
            identified.append((data, list(parameters)))
            return fake_result

        with patch.object(plugin_module, "collect_data", side_effect=fake_collect), \
             patch.object(plugin_module, "identify", side_effect=fake_identify), \
             patch.object(plugin, "_fit_residual", side_effect=[0.4, 0.1]):
            plugin.receive_command(IdentificationCommand(action="开始", duration=0.2))
            self.wait_state(plugin, "完成")

        self.assertEqual(samples, [(MODEL_PATH, 0.2)])
        self.assertEqual(len(identified), 1)
        self.assertEqual(plugin.sample_count, 42)
        self.assertEqual(len(plugin.result_rows), count)
        self.assertIn("辨识后", plugin.fit)
        self.assertAlmostEqual(plugin.elapsed_time, 0.25)
        state = plugin.state_message()
        self.assertEqual(state.state, "完成")
        self.assertIn("#1", state.progress)
        self.assertEqual(len(state.results), count)

    def test_stop_cancels_and_a_retry_can_start_a_new_job(self):
        plugin = plugin_module.ParameterIdentificationPlugin(MODEL_PATH)
        entered = threading.Event()

        def blocking_collect(path, duration, progress_callback=None, cancel_event=None):
            entered.set()
            while not cancel_event.is_set():
                time.sleep(0.005)
            raise core.IdentificationCancelled("cancelled by test")

        with patch.object(plugin_module, "collect_data", side_effect=blocking_collect):
            plugin.receive_command(IdentificationCommand(action="开始", duration=0.2))
            self.assertTrue(entered.wait(1.0))
            self.assertEqual(plugin.state, "采样中")
            plugin.receive_command(IdentificationCommand(action="停止"))
            self.wait_state(plugin, "已取消")
            self.assertIn("#1", plugin.progress)

        with patch.object(plugin_module, "collect_data", return_value=FakeCollected()), \
             patch.object(plugin_module, "identify", return_value=SimpleNamespace(
                 elapsed_time=0.01, estimates=np.array(
                     [p[2] for p in plugin.identifiable_parameters]),
                 residual_history=[0.0], rollout_count=1)), \
             patch.object(plugin, "_fit_residual", return_value=0.1):
            plugin.receive_command(IdentificationCommand(action="开始", duration=0.2))
            self.wait_state(plugin, "完成")
        self.assertGreaterEqual(plugin._job_id, 2)
        self.assertIn(f"#{plugin._job_id}", plugin.progress)

    def test_bridge_reports_disabled_plugin_with_a_configuration_hint(self):
        frames = []
        publisher = Publisher(frames.append)
        registry = SimpleNamespace(_targets=[object()])
        publisher.maybe_publish(registry, wall_clock=1.0)
        self.assertIsInstance(frames[-1], IdentificationState)
        self.assertIn("未启用", frames[-1].state)
        self.assertIn("算法库", frames[-1].progress)


if __name__ == "__main__":
    unittest.main()
