"""Deployment export must come from the running configuration, not a global latest setting."""
from __future__ import annotations

import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "runtime"))

import project_registry  # noqa: E402
from deployment_bridge import DeploymentCommand, Deployer  # noqa: E402


class DeploymentReviewTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.project = "UR5e_基础PD"
        self.saved = project_registry.load_project(self.project)
        self.assertIsNotNone(self.saved)
        self.frames = []
        self.deployer = Deployer(self.frames.append, self.directory.name)
        self.context = {
            "project": self.project,
            "model_path": str(self.saved.get("model") or ""),
            "model_display_name": "UR5e 测试机械臂",
            "algorithms": ["joint_pd_control", "parameter_identification_plugin"],
            "parameters": {"joint_pd_control": {"KP": 123.0, "KD": 4.5}},
            "saved_project": copy.deepcopy(self.saved),
            "saved": False,
        }
        self.deployer.set_context(self.context)

    def export(self, action: str):
        self.deployer.receive_command(DeploymentCommand(action=action))
        return self.frames[-1]

    def test_current_export_uses_the_explicit_runtime_context_and_manifest(self):
        state = self.export("导出当前")
        self.assertEqual(state.state, "✓ 完成", state.errors)
        self.assertEqual(state.project, self.project)
        self.assertEqual(state.export_mode, "current")
        self.assertEqual(tuple(state.algorithms), tuple(self.context["algorithms"]))
        self.assertIn("算法/joint_pd_control.py", [x["文件"] for x in state.manifest])
        package = Path(state.directory)
        document = json.loads((package / "项目.json").read_text(encoding="utf-8"))
        self.assertEqual([x["plugin"] for x in document["algorithms"]],
                         self.context["algorithms"])
        self.assertEqual(document["parameters"], self.context["parameters"])
        self.assertEqual(document["project"], self.project)
        self.assertTrue((package / "算法" / "joint_pd_control.py").is_file())
        self.assertTrue((package / "算法" / "parameter_identification_plugin.py").is_file())
        self.assertFalse((package / "算法" / "data_recorder.py").exists())
        model = project_registry.absolute_path(str(document["model"]))
        self.assertEqual(state.model_sha256,
                         hashlib.sha256(Path(model).read_bytes()).hexdigest())
        self.assertTrue(state.revision)
        self.assertEqual(state.file_count, len(state.manifest))

    def test_saved_export_stays_on_the_saved_version_when_temporary_changes_exist(self):
        state = self.export("导出已保存")
        self.assertEqual(state.state, "✓ 完成", state.errors)
        self.assertEqual(state.export_mode, "saved")
        package = Path(state.directory)
        document = json.loads((package / "项目.json").read_text(encoding="utf-8"))
        self.assertEqual(document["algorithms"], self.saved["algorithms"])
        self.assertEqual(tuple(state.algorithms), ())
        self.assertFalse((package / "算法" / "joint_pd_control.py").exists())

    def test_export_directories_are_unique_and_old_package_is_untouched(self):
        first = self.export("导出当前")
        first_hash = hashlib.sha256((Path(first.directory) / "项目.json").read_bytes()).hexdigest()
        second = self.export("导出当前")
        self.assertNotEqual(first.directory, second.directory)
        self.assertEqual(
            hashlib.sha256((Path(first.directory) / "项目.json").read_bytes()).hexdigest(),
            first_hash,
        )
        self.assertNotEqual(first.revision, "")

    def test_missing_context_fails_instead_of_reading_last_project(self):
        deployer = Deployer(self.frames.append, self.directory.name)
        deployer.receive_command(DeploymentCommand(action="导出当前"))
        state = self.frames[-1]
        self.assertEqual(state.state, "✗ 失败")
        self.assertIn("上下文", state.errors)

    def test_revision_changes_with_effective_parameters(self):
        first = self.export("导出当前")
        changed = copy.deepcopy(self.context)
        changed["parameters"]["joint_pd_control"]["KP"] = 124.0
        self.deployer.set_context(changed)
        second = self.export("导出当前")
        self.assertNotEqual(first.revision, second.revision)


if __name__ == "__main__":
    unittest.main()
