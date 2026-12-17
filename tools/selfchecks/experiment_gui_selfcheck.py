"""验证 GUI 的“加载实验 → 开始 → 自动停止 → 导出”后端闭环。"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
SOFTWARE = ROOT / "runtime"
if str(SOFTWARE) not in sys.path:
    sys.path.insert(0, str(SOFTWARE))
os.environ["YUBI_DISABLE_WEB"] = "1"

import console_support  # noqa: E402

console_support.prepare_output()

import experiment_registry  # noqa: E402
import command_bridge  # noqa: E402
import runtime_engine as runtime  # noqa: E402
import plugin_system as plugins  # noqa: E402


def main() -> int:
    experiment = experiment_registry.experiment_registry.create("ur5e_pd_tracking")
    output_root = ROOT / str(experiment.result.get("directory") or "输出/实验")
    before = {path.resolve() for path in output_root.glob("ur5e_pd_tracking_*")}

    empty_scene = ROOT / "模型" / "空场景.xml"
    registry = plugins.SafeRegistry([], step_plugin=plugins.FixedStep())
    config = plugins.viewer_protocol.ViewerConfig(
        title="实验 GUI 闭环自检", width=800, height=600, gfx="")
    runtime.stop(1.0)
    runtime.drain_local_queue()
    snapshot_count = [0]
    runtime.set_state_observer(lambda _snapshot: snapshot_count.__setitem__(0, snapshot_count[0] + 1))
    try:
        code = runtime.start(
            config, str(empty_scene), None, [], registry,
            plugins.notify_model_loaded, project_name="", headless=True,
            background_thread=True)
        assert code == 0
        ready, reason = runtime.wait_until_ready(20.0)
        assert ready, reason

        # 默认暂停时只送初始状态，不应让 3D “状态同步”计数空转。
        time.sleep(0.15)
        paused_count = snapshot_count[0]
        time.sleep(0.15)
        assert snapshot_count[0] == paused_count, "暂停时仍在重复发送相同3D状态"

        queue = runtime.command_queue()
        ok, reason = command_bridge.enqueue_command(
            queue, "command.experiment",
            {"action": "load", "experiment": experiment.key}, print_result=False)
        assert ok, reason
        deadline = time.monotonic() + 15.0
        while (os.environ.get("YUBI_CURRENT_EXPERIMENT") != experiment.key
               and time.monotonic() < deadline):
            time.sleep(0.02)
        assert os.environ.get("YUBI_CURRENT_EXPERIMENT") == experiment.key, "实验加载命令未生效"

        ok, reason = command_bridge.enqueue_command(
            queue, "command.simulation", {"action": "run"}, print_result=False)
        assert ok, reason
        deadline = time.monotonic() + 25.0
        created: list[Path] = []
        while time.monotonic() < deadline:
            created = [p for p in output_root.glob("ur5e_pd_tracking_*")
                       if p.resolve() not in before
                       and all((p / name).is_file() for name in
                               ("states.csv", "metrics.json", "curves.html", "experiment.json"))]
            if created:
                break
            time.sleep(0.05)
        assert created, "实验没有自动停止并导出结果"
        latest = max(created, key=lambda p: p.stat().st_mtime)
        for name in ("states.csv", "metrics.json", "curves.html", "experiment.json"):
            assert (latest / name).is_file(), f"缺少结果文件：{name}"
        time.sleep(0.15)
        completed_count = snapshot_count[0]
        time.sleep(0.15)
        assert snapshot_count[0] == completed_count, "实验完成后3D状态同步仍在增长"
        print(f"[PASS] GUI 实验闭环：加载 → 开始 → 自动停止 → 导出\n  {latest}")
        print("[PASS] 暂停/完成后3D状态快照不再重复增长")
        return 0
    finally:
        runtime.set_state_observer(None)
        runtime.stop(5.0)


if __name__ == "__main__":
    raise SystemExit(main())
