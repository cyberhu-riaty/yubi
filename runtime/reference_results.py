"""Reference replay exports. Numerical arrays retain the archived sampling grid."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import numpy as np
from official_api import messages
from reference_replay import ROOT, REFERENCE_MODEL, load_trajectory, replay_state

OUTPUT_ROOT = ROOT / "输出/UR10参考回放"
SOURCE_PREFIXES = {"archive": "model", "recompute": "recompute", "corrected": "corrected"}
_lock = threading.Lock()
_plot_lock = threading.Lock()
_exported: set[str] = set()


def export_reference_results(index: int, source: str | None = None, until_s: float = -1,
                             joint: int | None = None, run_id: str = "",
                             output_root: Path | None = None) -> Path:
    if source is not None and source not in SOURCE_PREFIXES:
        raise ValueError("invalid source or joint")
    if joint is not None and not 0 <= joint < 6:
        raise ValueError("invalid source or joint")
    if not np.isfinite(until_s):
        raise ValueError("until_s must be finite")
    item = load_trajectory(int(index), include_recompute=True)
    correction = (item.recompute or {}).get("contact_correction")
    if source is None:
        source = "corrected" if correction else "archive"
    if source == "corrected" and not correction:
        raise ValueError(f"No contact correction is available for trajectory {index}")
    prefix = SOURCE_PREFIXES[source]
    # A "played segment" export receives the frontend's live cursor. Once that
    # cursor is within float noise of the last archived sample, treat it as the
    # complete record instead of silently dropping that last row.
    reaches_end = (until_s < 0 or until_s >= float(item.time_s[-1]) - 1e-9)
    count = item.sample_count if reaches_end else int(
        np.searchsorted(item.time_s, until_s, side="right"))
    if count < 1:
        raise ValueError("No revealed samples to save")
    full = count == item.sample_count
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    parent = Path(output_root) if output_root is not None else OUTPUT_ROOT
    output = parent / f"{stamp}_轨迹{index}_{source}_{'完整' if full else '片段'}"
    output.mkdir(parents=True, exist_ok=False)
    try:
        payload = item.payload(include_recompute=True)
        arrays = {key: np.asarray(value[:count], dtype=float) for key, value in payload["series"].items()}
        arrays["residual_friction_off_Nm"] = arrays[f"{prefix}_torque_friction_off_Nm"] - arrays["measured_torque_Nm"]
        arrays["residual_with_friction_Nm"] = arrays[f"{prefix}_torque_nonlinear_friction_Nm"] - arrays["measured_torque_Nm"]
        times = item.time_s[:count]
        for name in ("python图像", "CSV数据", "MAT数据", "配置快照"):
            (output / name).mkdir()
        with (output / "CSV数据" / f"trajectory_{index}.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["time_s"] + [f"{key}_J{j+1}" for key in arrays for j in range(6)])
            for row, t in enumerate(times):
                writer.writerow([float(t)] + [float(values[row,j]) for values in arrays.values() for j in range(6)])
        from scipy.io import savemat
        savemat(output / "MAT数据" / f"trajectory_{index}.mat", {"time_s": times,
                "torque_constant_Nm_per_A": item.torque_constant_Nm_per_A, **arrays}, do_compression=True)
        # Matplotlib uses global font/backend state; serialize all exporters.
        with _plot_lock:
            os.environ.setdefault("MPLCONFIGDIR", str(ROOT / "输出/.matplotlib"))
            import matplotlib
            matplotlib.use("Agg")
            from matplotlib import pyplot as plt
            groups = {
                "torque": (["measured_torque_Nm", f"{prefix}_torque_friction_off_Nm", f"{prefix}_torque_nonlinear_friction_Nm", "target_moment_Nm"], ["Current-based estimate", "Model (friction off)", "Model + friction", "UR target moment"], "N m"),
                "current": (["measured_current_A", f"{prefix}_current_friction_off_A", f"{prefix}_current_nonlinear_friction_A"], ["Measured current", "Model (friction off)", "Model + friction"], "A"),
                "residual": (["residual_friction_off_Nm", "residual_with_friction_Nm"], ["Friction off - estimate", "With friction - estimate"], "N m"),
            }
            for kind, (keys, labels, unit) in groups.items():
                fig, axes = plt.subplots(3, 2, figsize=(14, 10), dpi=170)
                try:
                    for j, ax in enumerate(axes.flat):
                        for k, key in enumerate(keys):
                            colors = ["#222222", "#2872d8", "#d94c55", "#2e8d5d"] if kind != "residual" else ["#2872d8", "#d94c55"]
                            ax.plot(times, arrays[key][:,j], color=colors[k], linewidth=1, label=labels[k])
                        ax.set(title=f"Joint {j+1}", xlabel="Time (s)", ylabel=unit)
                        ax.grid(True, alpha=.25)
                        if kind == "residual":
                            ax.axhline(0, color="#777777", linewidth=.5)
                    handles, labels_ = axes.flat[0].get_legend_handles_labels()
                    fig.legend(handles, labels_, loc="upper center", ncol=2 if kind == "residual" else len(keys))
                    fig.suptitle(f"Trajectory {index} | {source} | {'full record' if full else 'played segment'}", y=.965)
                    fig.tight_layout(rect=(0,0,1,.94))
                    fig.savefig(output / "python图像" / f"trajectory_{index}_{kind}.png")
                finally:
                    plt.close(fig)
        metrics = {}
        for key in ("residual_friction_off_Nm", "residual_with_friction_Nm"):
            v = arrays[key]
            metrics[key] = {"rmse_Nm": np.sqrt(np.mean(v*v,axis=0)).tolist(), "mae_Nm": np.mean(np.abs(v),axis=0).tolist(), "max_abs_Nm": np.max(np.abs(v),axis=0).tolist()}
        (output / "误差指标.json").write_text(json.dumps(metrics,ensure_ascii=False,indent=2),encoding="utf-8")
        config = {"created_at": datetime.now().isoformat(), "trajectory": index, "source": source,
                  "run_id": run_id,
                  "selected_joint": (joint + 1) if joint is not None else None,
                  "joint_scope": "selected_joint" if joint is not None else "all_joints",
                  "results_schema_version": 2,
                  "complete": full,
                  "requested_until_s": until_s, "last_sample_s": float(times[-1]), "sample_count": count,
                  "original_sample_count": item.sample_count, "input_file": str(item.path),
                  "input_sha256": hashlib.sha256(item.path.read_bytes()).hexdigest(),
                  "model_sha256": hashlib.sha256(REFERENCE_MODEL.read_bytes()).hexdigest(),
                  "torque_constant_Nm_per_A": item.torque_constant_Nm_per_A.tolist(),
                  "recompute_validation_full_record": payload["recompute"],
                  "residual_definition": "model prediction minus current-based measured torque estimate",
                  "data_kind": "processed real-machine archive; not forward tracking control"}
        # Keep the UR10 columns unambiguous: "measured torque" is itself a
        # current-based estimate, not an independent torque-sensor reading,
        # and the model columns are predictions rather than applied torque.
        def _columns(names: list[str]) -> list[str]:
            return [f"{name}_J{j+1}" for name in names if name in arrays for j in range(6)]

        config["column_groups"] = {
            "current_estimate": _columns(["measured_torque_Nm", "measured_current_A"]),
            "model_prediction": _columns([
                "model_torque_friction_off_Nm", "model_torque_nonlinear_friction_Nm",
                "model_current_friction_off_A", "model_current_nonlinear_friction_A"]),
            "target_moment": _columns(["target_moment_Nm"]),
            "residual": _columns(["residual_friction_off_Nm", "residual_with_friction_Nm"]),
            "recompute_model_prediction": _columns(
                [name for name in arrays if name.startswith("recompute_")]),
            "corrected_model_prediction": _columns(
                [name for name in arrays if name.startswith("corrected_")]),
        }
        config["torque_semantics"] = {
            "current_estimate": (
                "电流估算力矩 = 滤波电流 × Kt；不是独立力矩传感器实测"
                " (filtered current x Kt; not a torque-sensor measurement)"),
            "model_prediction": (
                "模型预测力矩，不是控制器实际施加力矩"
                " (model prediction; not applied controller torque)"),
            "target_moment": "UR 目标力矩（离线参考记录数值）",
            "residual": "模型预测 − 电流估算",
        }
        if source == "corrected":
            config["applied_collision_exclusion"] = correction["excluded_body_pair"]
        config_path = output / "运行配置与校验.json"
        config_path.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding="utf-8")
        shutil.copy2(REFERENCE_MODEL, output / "配置快照" / REFERENCE_MODEL.name)
        for config_file in (ROOT / "ur10/configs/power_friction.json", ROOT / "ur10/configs/ur10_identified_friction.json"):
            if config_file.is_file():
                shutil.copy2(config_file,output / "配置快照" / config_file.name)
        (output / "README.md").write_text(
            f"# UR10 reference replay results\n\nTrajectory {index}, source `{source}`, {'full record' if full else 'played segment'}, {count} original samples.\n\n"
            "Torque baseline is a current-based estimate (processed current × Kt), not an independent torque-sensor measurement. "
            "Model torque columns are predictions, not applied controller torque. Residual = model prediction − current-based estimate.\n"
            "This records an offline reference replay, not a physical tracking controller experiment.\n"
            "Recompute validation in the manifest describes the full source record; plots and MAT/CSV obey the selected export interval.\n",encoding="utf-8")
        with _lock:
            _exported.add(str(output.resolve()))
        return output
    except Exception:
        # Never leave an apparently complete folder after a failed export.
        shutil.rmtree(output, ignore_errors=True)
        raise


@dataclass(frozen=True)
class ReferenceCommand(messages.Snapshot):
    action: str = "export"
    request_id: str = ""
    index: float = 0
    source: str = "archive"
    until_s: float = -1
    joint: float = 0
    run_id: str = ""
    directory: str = ""


@dataclass(frozen=True)
class ReferenceResult(messages.Snapshot):
    request_id: str = ""
    status: str = "idle"
    directory: str = ""
    error: str = ""
    run_id: str = ""


class ReferenceResultBridge:
    name = "参考结果导出"
    takes_control = False

    def __init__(self, send, context):
        self._send, self._context = send, context
        self._busy = threading.Lock()

    @messages.handler
    def on_command(self, command: ReferenceCommand) -> bool:
        def reply(status, directory="", error=""):
            self._send(ReferenceResult(command.request_id,status,directory,error,command.run_id))
        if command.action == "open_results":
            path = Path(command.directory).resolve()
            with _lock:
                allowed = str(path) in _exported
            if not allowed or not path.is_dir():
                reply("error",error="No saved reference results at this path")
            else:
                try:
                    if sys.platform == "darwin": subprocess.Popen(["open",str(path)])
                    elif os.name == "nt": os.startfile(path)
                    else: subprocess.Popen(["xdg-open",str(path)])
                    reply("opened",str(path))
                except Exception as exc:
                    reply("error",error=str(exc))
            return False
        if (command.action != "export" or not all(np.isfinite(v) for v in (command.index, command.joint, command.until_s))
                or command.index != int(command.index) or command.joint != int(command.joint)
                or command.source not in SOURCE_PREFIXES or not 0 <= command.joint < 6):
            reply("error",error="Invalid reference export command")
            return False
        data, current_run_id = self._context()
        active = replay_state(data)
        if command.run_id != current_run_id or active is None or active["index"] != int(command.index):
            reply("error",error="Replay changed; export the current trajectory again")
            return False
        revealed = float(active["elapsed_s"])
        if float(active["duration_s"]) - revealed <= 1e-9:
            revealed = float(active["duration_s"])
        until = min(command.until_s, revealed) if command.until_s >= 0 else -1
        if not self._busy.acquire(blocking=False):
            reply("error",error="A reference export is already in progress")
            return False
        reply("saving")
        def work():
            try:
                output = export_reference_results(int(command.index),command.source,until,int(command.joint),command.run_id)
                reply("saved",str(output))
            except Exception as exc:
                reply("error",error=f"{type(exc).__name__}: {exc}")
            finally:
                self._busy.release()
        threading.Thread(target=work,name="UR10 reference export",daemon=True).start()
        return False
