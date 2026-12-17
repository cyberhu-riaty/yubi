"""按注册名运行一次无界面实验，并导出统一结果。"""
from __future__ import annotations

import argparse
import os
import env_config
import time

os.environ.setdefault("YUBI_DISABLE_WEB", "1")

import experiment_registry as _experiments
import experiment_cli
from experiment_results import ExperimentResultRecorder
import command_bridge
import console_support
import plugin_assembler
import plugin_system
import project_registry
import runtime_engine


console_support.prepare_output()


def _preflight(experiment) -> None:
    """Fail before spending the whole run when a reference export cannot work."""
    if str(experiment.trajectory.get("type") or "") != "reference_playback":
        return
    index = experiment.trajectory.get("index")
    if index is None:
        raise RuntimeError("参考回放实验缺少 trajectory.index，不能用默认轨迹编号代替")
    try:
        from reference_replay import load_trajectory
        load_trajectory(int(index), include_recompute=False)
    except Exception as exc:                                           # noqa: BLE001
        raise RuntimeError(f"参考轨迹 {index} 无法加载：{type(exc).__name__}: {exc}") from exc
    try:
        import matplotlib  # noqa: F401
        from scipy.io import savemat  # noqa: F401
    except Exception as exc:                                           # noqa: BLE001
        raise RuntimeError(f"参考结果导出依赖不可用：{type(exc).__name__}: {exc}") from exc


def run(name: str, duration_override: float | None = None) -> str:
    experiment = _experiments.experiment_registry.create(name)
    _preflight(experiment)
    # 轨迹目标执行插件通过这个稳定实验名读取同一份实验定义；GUI 加载实验时也设置它。
    os.environ["YUBI_CURRENT_EXPERIMENT"] = experiment.key
    project_data = project_registry.load_project(experiment.project)
    plugins, report = plugin_assembler.assemble_project(project_data, experiment.project)
    for line in report:
        print(f"  {line}", flush=True)

    recorder = ExperimentResultRecorder(
        experiment, float(experiment.recording.get("frequency_hz", 100.0)))
    runtime_engine.stop(1.0)
    runtime_engine.drain_local_queue()
    runtime_engine.set_state_observer(recorder.observe)
    # 离线实验按“一个循环 = 一个物理步”尽快计算，不等待真实墙钟；GUI 入口仍使用
    # 官方 StepControl 的实时节拍，两者控制/插件/结果接口完全相同。
    registry = plugin_system.SafeRegistry(plugins, step_plugin=plugin_system.FixedStep())
    config = plugin_system.viewer_protocol.ViewerConfig(
        title=experiment.name, width=1200, height=800, gfx="")
    try:
        code = runtime_engine.start(
            config, str(experiment.model_path), None, plugins, registry,
            plugin_system.notify_model_loaded,
            project_name=experiment.project,
            headless=True,
            background_thread=True,
        )
        if code != 0:
            raise RuntimeError(f"仿真引擎启动失败，返回码 {code}")
        ready, reason = runtime_engine.wait_until_ready(20.0)
        if not ready:
            raise RuntimeError(reason)

        if bool(experiment.recording.get("enabled", True)):
            command_bridge.enqueue_command(runtime_engine.command_queue(), "命令.录制", {
                "动作": "开始",
                "频率": float(experiment.recording.get("frequency_hz", 100.0)),
                "备注": f"experiment={experiment.key}",
            }, print_result=False)
        experiment_cli.enqueue_initial_commands(experiment, runtime_engine.command_queue())
        command_bridge.enqueue_command(
            runtime_engine.command_queue(), "command.simulation", {"action": "run"}, print_result=False)

        duration = float(duration_override) if duration_override is not None else experiment.duration
        if duration_override is None and str(experiment.trajectory.get("type") or "") == "reference_playback":
            # The GUI runner stops at the replay's own last sample (the archived
            # record), not the longer generic experiment timer.
            from reference_replay import load_trajectory
            duration = float(load_trajectory(
                int(experiment.trajectory["index"]), include_recompute=False).duration_s)
        deadline = time.monotonic() + max(20.0, duration * 10.0)
        while recorder.latest_time < duration and time.monotonic() < deadline:
            time.sleep(0.01)
        if recorder.latest_time < duration:
            raise TimeoutError(
                f"实验没有在期限内到达 {duration:g}s（当前 {recorder.latest_time:g}s）")

        command_bridge.enqueue_command(
            runtime_engine.command_queue(), "command.simulation", {"action": "pause"}, print_result=False)
        if bool(experiment.recording.get("enabled", True)):
            command_bridge.enqueue_command(
                runtime_engine.command_queue(), "命令.录制", {"动作": "停止"}, print_result=False)
        time.sleep(0.3)  # 给仿真线程一小段时间处理暂停与录制收尾命令。
        output = recorder.export()
        print(f"✓ 实验完成：{experiment.key}\n  结果目录：{output}", flush=True)
        return str(output)
    finally:
        runtime_engine.stop(5.0)
        runtime_engine.set_state_observer(None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按注册名运行 yubi 无界面实验")
    parser.add_argument("experiment", nargs="?", default="ur5e_pd_tracking")
    parser.add_argument("--时长", "--duration", dest="duration", type=float, default=None,
                        help="仅用于调试/冒烟测试；正常运行使用实验定义的停止条件")
    parser.add_argument("--列出", "--list", dest="list_only", action="store_true")
    args = parser.parse_args(argv)
    if args.list_only:
        for key in _experiments.experiment_registry.keys():
            item = _experiments.experiment_registry.create(key)
            print(f"{key:24} {item.name}")
        return 0
    run(args.experiment, args.duration)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
