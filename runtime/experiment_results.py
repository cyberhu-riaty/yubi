"""与 GUI 无关的通用实验结果记录器。

控制输入（``data.ctrl``，旧列 ``ctrl_*``）与执行器实际广义力（MuJoCo
``qfrc_actuator``，新增列 ``actuator_torque_*``）始终是两套独立字段。
后者由 :mod:`tracking_sample` 在同一时刻的私有 MjData 副本上计算，读取
它不会改变仿真状态；缺失读数以空 CSV 字段写入，绝不补零。
"""
from __future__ import annotations

import csv
from datetime import datetime
import json
import math
from pathlib import Path
import threading

import numpy as np

from experiment_registry import Experiment, PACKAGE_ROOT
from trajectory_runtime import JointTrajectory


def _blank_if_missing(value) -> float | str:
    """CSV cell: a finite number, or an empty field (never zero / ``nan``)."""
    if value is None:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    return number if math.isfinite(number) else ""


class ExperimentResultRecorder:
    """从仿真状态快照生成 CSV、指标 JSON 和离线曲线 HTML。

    ``experiment`` may be ``None`` for an ordinary project run.  In that case
    the caller supplies ``output_directory`` (A's normal-project export entry)
    and only the target-free snapshot fields are recorded.  Existing
    experiment and reference-replay callers are unchanged.
    """

    def __init__(self, experiment: Experiment | None, frequency_hz: float = 100.0,
                 *, output_directory: str | Path | None = None,
                 source: str = "") -> None:
        self.experiment = experiment
        trajectory = getattr(experiment, "trajectory", {}) or {}
        self._trajectory_type = str(trajectory.get("type") or "")
        self.period = 1.0 / max(float(frequency_hz), 1e-6)
        self._lock = threading.Lock()
        self._next_time = 0.0
        self._samples: list[dict] = []
        self._fixed_target = np.asarray(
            trajectory.get("target_qpos", []) or [], dtype=float).reshape(-1)
        self._trajectory = (
            JointTrajectory(trajectory)
            if self._trajectory_type == "joint_waypoints"
            else None
        )
        self._trajectory_start_time: float | None = None
        self._joint_names: list[str] = []
        self._reference_index: int | None = None
        self._reference_run_id = ""
        # Additive tracking/export metadata (never required by old callers).
        self._joint_map: dict | None = None
        self._tracking_run_id = ""
        self._output_directory = Path(output_directory) if output_directory is not None else None
        if source:
            self._source = source
        elif self._trajectory_type == "reference_playback":
            self._source = "reference_playback"
        elif experiment is not None:
            self._source = "experiment"
        else:
            self._source = "project"

    def observe(self, snapshot) -> None:
        time_value = float(getattr(snapshot, "time", 0.0))
        qpos = np.asarray(getattr(snapshot, "qpos", []), dtype=float).reshape(-1).copy()
        reference = getattr(snapshot, "target_qpos", None)
        qvel_reference = getattr(snapshot, "target_qvel", None)
        # Keep an effective target received with the snapshot.  Only fill a
        # missing target from the planned waypoint trajectory, and never take
        # the first *recorded* time as the trajectory origin.
        if reference is None and self._trajectory is not None:
            origin = self._trajectory_start_time
            if origin is None:
                for attribute in ("trajectory_start_time", "start_simulation_time"):
                    candidate = getattr(snapshot, attribute, None)
                    if isinstance(candidate, (int, float)) and math.isfinite(float(candidate)):
                        origin = float(candidate)
                        break
            if origin is None:
                elapsed_value = getattr(snapshot, "elapsed_s", None)
                if isinstance(elapsed_value, (int, float)) and math.isfinite(float(elapsed_value)):
                    origin = time_value - float(elapsed_value)
            if origin is None:
                origin = 0.0
            planned = self._trajectory.sample(max(0.0, time_value - float(origin)))
            reference = planned.qpos
            qvel_reference = planned.qvel
        if reference is None and self._fixed_target.size == qpos.size:
            reference = self._fixed_target
        qref = np.asarray(reference if reference is not None else [], dtype=float).reshape(-1)
        if qref.size != qpos.size:
            qref = np.full(qpos.size, np.nan, dtype=float)
        qvel_ref = np.asarray(
            qvel_reference if qvel_reference is not None else np.zeros(qpos.size),
            dtype=float).reshape(-1)
        if qvel_ref.size != qpos.size:
            qvel_ref = np.full(qpos.size, np.nan, dtype=float)
        names = list(getattr(snapshot, "joint_names", []) or [])
        ctrlrange = np.asarray(getattr(snapshot, "ctrlrange", []), dtype=float).copy()
        control_source = getattr(snapshot, "ctrl", None)
        if control_source is None:
            control_source = getattr(snapshot, "control_input", None)
        ctrl = np.asarray(control_source if control_source is not None else [],
                          dtype=float).reshape(-1).copy()
        # The raw control vector and qfrc_actuator are independent fields.
        raw_torque = getattr(snapshot, "actuator_torque_nm", None)
        actuator_torque = None
        if raw_torque is not None:
            candidate = np.asarray(raw_torque, dtype=float).reshape(-1).copy()
            qvel_size = np.asarray(getattr(snapshot, "qvel", []), dtype=float).size
            if candidate.size and candidate.size == qvel_size:
                actuator_torque = candidate
        joint_map = getattr(snapshot, "tracking_joint_map", None)
        raw_run_id = getattr(snapshot, "tracking_run_id", None)
        incoming_run_id = str(raw_run_id) if raw_run_id else ""
        with self._lock:
            # One recorder carries one run's manifest.  Reject a different run
            # before any metadata or sample is written; the caller creates a
            # fresh recorder for a new run (as the experiment bridge already does).
            if (incoming_run_id and self._tracking_run_id
                    and incoming_run_id != self._tracking_run_id):
                raise ValueError(
                    "tracking_run_id changed from "
                    f"{self._tracking_run_id!r} to {incoming_run_id!r}; "
                    "create a new recorder for the new run")
            reference_index = getattr(snapshot, "reference_index", None)
            if reference_index is not None:
                self._reference_index = int(reference_index)
                self._reference_run_id = str(getattr(snapshot, "reference_run_id", "") or "")
            if isinstance(joint_map, dict):
                # JSON-safe copy: the caller owns its snapshot.
                try:
                    self._joint_map = json.loads(json.dumps(joint_map, default=str))
                except (TypeError, ValueError):
                    self._joint_map = None
            if incoming_run_id:
                self._tracking_run_id = incoming_run_id
            snapshot_source = getattr(snapshot, "source", None)
            if isinstance(snapshot_source, str) and snapshot_source:
                self._source = snapshot_source
            if self._samples and time_value + 1e-12 < self._next_time:
                return
            self._samples.append({
                "time": time_value,
                "qpos": qpos,
                "qvel": np.asarray(getattr(snapshot, "qvel", []), dtype=float).reshape(-1).copy(),
                "ctrl": ctrl,
                "qref": qref.copy(),
                "qvel_ref": qvel_ref.copy(),
                "ctrlrange": ctrlrange,
                "actuator_torque_nm": actuator_torque,
            })
            if names:
                self._joint_names = names
            self._next_time = time_value + self.period

    @property
    def latest_time(self) -> float:
        with self._lock:
            return float(self._samples[-1]["time"]) if self._samples else 0.0

    @property
    def source(self) -> str:
        return self._source

    def set_trajectory_start_time(self, time_value: float | None) -> None:
        """Explicit origin for waypoint-plan fallback (None restores default 0)."""
        self._trajectory_start_time = None if time_value is None else float(time_value)

    def _key(self) -> str:
        return str(getattr(self.experiment, "key", "") or "project")

    def export(self) -> Path:
        if self.experiment is not None and self._trajectory_type == "reference_playback":
            if self._reference_index is None:
                raise RuntimeError("Reference trajectory identity is unavailable")
            from reference_results import export_reference_results
            return export_reference_results(self._reference_index, run_id=self._reference_run_id)
        with self._lock:
            samples = list(self._samples)
        if not samples:
            raise RuntimeError("实验没有采集到状态，不能导出结果")
        if self._output_directory is not None:
            base = self._output_directory
            if not base.is_absolute():
                base = PACKAGE_ROOT / base
        elif self.experiment is not None:
            relative = str(self.experiment.result.get("directory") or "输出/实验")
            base = Path(relative)
            if not base.is_absolute():
                base = PACKAGE_ROOT / base
        else:
            base = PACKAGE_ROOT / "输出/普通项目"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output = base / f"{self._key()}_{stamp}"
        output.mkdir(parents=True, exist_ok=False)
        self._write_csv(output / "states.csv", samples)
        metrics = self._metrics(samples)
        (output / "metrics.json").write_text(
            json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        self._write_curves(output / "curves.html", samples)
        experiment = self.experiment
        payload = {
            "key": self._key(),
            "results_schema_version": 2,
            "error_convention": "reference - actual",
            "name": experiment.name if experiment is not None else "普通项目",
            "model": experiment.model if experiment is not None else "",
            "project": experiment.project if experiment is not None else "",
            "controllers": list(experiment.controllers) if experiment is not None else [],
            "preprocessors": list(experiment.preprocessors) if experiment is not None else [],
            "plugins": list(experiment.plugins) if experiment is not None else [],
            "trajectory": dict(experiment.trajectory) if experiment is not None else {},
            "initial_state": dict(experiment.initial_state) if experiment is not None else {},
            "stop_condition": dict(experiment.stop_condition) if experiment is not None else {},
            "source": self._source,
            "tracking_run_id": self._tracking_run_id,
            "tracking_export": "tracking_export.json",
        }
        (output / "experiment.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        (output / "tracking_export.json").write_text(
            json.dumps(self._tracking_manifest(), ensure_ascii=False, indent=2),
            encoding="utf-8")
        return output

    @staticmethod
    def _write_csv(path: Path, samples: list[dict]) -> None:
        def width(key: str) -> int:
            widest = 0
            for sample in samples:
                value = sample.get(key)
                if value is not None:
                    try:
                        widest = max(widest, len(value))
                    except TypeError:
                        pass
            return widest

        def aligned(value, count: int) -> list:
            result = [None] * count
            if value is None:
                return result
            try:
                entries = list(value)
            except TypeError:
                return result
            for index, entry in enumerate(entries[:count]):
                result[index] = entry
            return result

        def difference(reference, actual):
            if reference is None or actual is None:
                return None
            try:
                left, right = float(reference), float(actual)
            except (TypeError, ValueError):
                return None
            if not (math.isfinite(left) and math.isfinite(right)):
                return None
            return left - right

        nq = width("qpos")
        nv = width("qvel")
        nr = width("qref")
        nu = width("ctrl")
        # A model-provided ctrlrange fixes the control column width even when
        # every frame (including the first) has a missing ctrl vector.
        for sample in samples:
            ctrlrange = np.asarray(sample.get("ctrlrange", []), dtype=float)
            if ctrlrange.ndim == 2 and ctrlrange.shape[1] == 2:
                nu = max(nu, int(ctrlrange.shape[0]))
        torque_width = width("actuator_torque_nm")
        header = (["time_s"] + [f"qpos_{i}" for i in range(nq)]
                  + [f"qref_{i}" for i in range(nr)]
                  + [f"error_{i}" for i in range(nr)]
                  + [f"qvel_{i}" for i in range(nv)] + [f"ctrl_{i}" for i in range(nu)]
                  + ([f"actuator_torque_{i}" for i in range(torque_width)]
                     if torque_width else []))
        with path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            for sample in samples:
                qpos = aligned(sample.get("qpos"), nq)
                qref = aligned(sample.get("qref"), nr)
                error = [difference(qref[index], qpos[index] if index < nq else None)
                         for index in range(nr)]
                qvel = aligned(sample.get("qvel"), nv)
                ctrl = aligned(sample.get("ctrl"), nu)
                values = [sample["time"], *qpos, *qref, *error, *qvel, *ctrl]
                if torque_width:
                    values.extend(aligned(sample.get("actuator_torque_nm"), torque_width))
                writer.writerow([_blank_if_missing(value) for value in values])

    def _tracking_manifest(self) -> dict:
        """Sidecar manifest: source, units, index map, and missing-value rule."""
        mapping = self._joint_map
        return {
            "format": "yubi-tracking-export/v1",
            "source": self._source,
            "tracking_run_id": self._tracking_run_id,
            "results_schema_version": 2,
            "time_basis": {
                "time_s": "MuJoCo data.time in seconds; equals tracking.state samples[].simulation_time_s for the same instant",
                "elapsed_s": "tracking.state elapsed_s (experiment-relative for experiments; simulation time for a project)",
                "alignment": "match on the same simulation time; do not compare neighbouring rows from different times",
            },
            "units": {
                "time_s": "s", "qpos": "rad for hinge joints (model nq order)",
                "qref": "rad", "error": "rad (reference - actual)", "qvel": "rad/s",
                "ctrl": "native actuator control unit (not necessarily torque)",
                "actuator_torque": "N·m for rotational DoF (generalised MuJoCo qfrc_actuator)",
            },
            "columns": {
                "qpos_i": "position, model nq order",
                "qref_i": "effective target; blank when no target exists",
                "error_i": "qref_i - qpos_i; blank when either side is missing",
                "qvel_i": "velocity, model dof order",
                "ctrl_i": "control input taken from data.ctrl, actuator order; NOT applied joint torque",
                "actuator_torque_i": "qfrc_actuator at the same snapshot, dof order; NOT data.ctrl and NOT a torque sensor",
            },
            "empty": "an empty CSV field means a missing reading; values are never filled with zero",
            "joint_mapping": mapping or {
                "joint_names": list(self._joint_names),
                "note": "tracking_joint_map was not supplied by the snapshot; names only",
            },
            "sources": {
                "project": "ordinary project (no experiment)",
                "experiment": "registered joint experiment",
                "reference_playback": "UR10 processed reference replay; current estimate is filtered current x Kt, model columns are predictions, not torque-sensor measurements",
            },
        }

    def _metrics(self, samples: list[dict]) -> dict:
        def width(key: str) -> int:
            widest = 0
            for sample in samples:
                value = sample.get(key)
                if value is not None:
                    try:
                        widest = max(widest, len(value))
                    except TypeError:
                        pass
            return widest

        def matrix(key: str, count: int) -> np.ndarray:
            values = np.full((len(samples), count), np.nan, dtype=float)
            for row_index, sample in enumerate(samples):
                value = sample.get(key)
                if value is None:
                    continue
                try:
                    array = np.asarray(value, dtype=float).reshape(-1)
                except (TypeError, ValueError):
                    continue
                count_here = min(count, int(array.size))
                if count_here:
                    values[row_index, :count_here] = array[:count_here]
            return values

        def optional(value):
            if value is None:
                return None
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            return number if math.isfinite(number) else None

        def peak_abs(values: np.ndarray) -> list:
            result = []
            for column in range(values.shape[1]):
                finite = values[:, column][np.isfinite(values[:, column])]
                result.append(float(np.max(np.abs(finite))) if finite.size else None)
            return result

        def rms(values: np.ndarray) -> list:
            result = []
            for column in range(values.shape[1]):
                finite = values[:, column][np.isfinite(values[:, column])]
                result.append(float(np.sqrt(np.mean(finite ** 2))) if finite.size else None)
            return result

        ctrlrange = np.asarray([], dtype=float)
        for sample in samples:
            candidate = np.asarray(sample.get("ctrlrange", []), dtype=float)
            if candidate.size:
                ctrlrange = candidate
                break
        nq = width("qpos")
        nqref = width("qref")
        nu = width("ctrl")
        if ctrlrange.ndim == 2 and ctrlrange.shape[1] == 2:
            nu = max(nu, int(ctrlrange.shape[0]))
        qpos = matrix("qpos", nq)
        qvel = matrix("qvel", width("qvel"))
        ctrl = matrix("ctrl", nu)
        final = samples[-1]
        metrics = {
            "experiment": self._key(),
            "results_schema_version": 2,
            "error_convention": "reference - actual",
            "legacy_error_convention_note": "schema v1 files stored actual - reference",
            "controllers": list(self.experiment.controllers) if self.experiment is not None else [],
            "sample_count": len(samples),
            "duration_s": float(final["time"]),
            "peak_abs_qvel": peak_abs(qvel),
            "peak_abs_ctrl": peak_abs(ctrl),
            "rms_ctrl": rms(ctrl),
            "final_qpos": [optional(value) for value in qpos[-1]],
            "final_qvel": [optional(value) for value in qvel[-1]],
            "final_ctrl": [optional(value) for value in ctrl[-1]],
            "control_input_definition": "data.ctrl, actuator order, native actuator control unit; not joint torque",
        }
        joint_names = self._joint_names or [f"joint_{i}" for i in range(nq)]
        if len(joint_names) == nq:
            metrics["joint_names"] = joint_names
        qref = matrix("qref", nqref)
        if (qref.shape == qpos.shape and qref.size
                and np.all(np.isfinite(qref)) and np.all(np.isfinite(qpos))):
            error = qref - qpos
            abs_error = np.abs(error)
            worst_flat = int(np.argmax(abs_error))
            worst_sample, worst_joint = np.unravel_index(worst_flat, abs_error.shape)
            if len(joint_names) != nq:
                joint_names = [f"joint_{i}" for i in range(nq)]
            metrics["joint_rmse_rad"] = np.sqrt(np.mean(error**2, axis=0)).tolist()
            metrics["joint_max_abs_error_rad"] = np.max(abs_error, axis=0).tolist()
            metrics["final_abs_error_rad"] = abs_error[-1].tolist()
            metrics["overall_rmse_rad"] = float(np.sqrt(np.mean(error**2)))
            metrics["overall_max_abs_error_rad"] = float(abs_error[worst_sample, worst_joint])
            metrics["worst_joint_index"] = int(worst_joint)
            metrics["worst_joint_name"] = joint_names[worst_joint]
            metrics["worst_error_time_s"] = float(samples[worst_sample]["time"])
        if len(samples) > 1 and ctrl.size:
            complete = np.all(np.isfinite(ctrl), axis=1)
            if int(complete.sum()) > 1:
                times = np.asarray([s["time"] for s in samples], dtype=float)[complete]
                metrics["control_effort_integral"] = float(np.trapezoid(
                    np.sum(ctrl[complete] ** 2, axis=1), times))
        if ctrl.size and ctrlrange.shape == (ctrl.shape[1], 2):
            tolerance = 1e-6 * np.maximum(1.0, np.max(np.abs(ctrlrange), axis=1))
            saturated = ((ctrl <= ctrlrange[:, 0] + tolerance)
                         | (ctrl >= ctrlrange[:, 1] - tolerance))
            finite = np.isfinite(ctrl)
            if finite.any():
                metrics["control_saturation_ratio"] = float(np.mean(saturated[finite]))
        torque_width = width("actuator_torque_nm")
        if torque_width:
            torque = matrix("actuator_torque_nm", torque_width)
            if np.isfinite(torque).any():
                metrics["peak_abs_actuator_torque_nm"] = peak_abs(torque)
                # Only the actual final row may supply a final value.  A
                # missing final torque stays null instead of reusing history.
                metrics["final_actuator_torque_nm"] = [
                    optional(value) for value in torque[-1]]
                metrics["actuator_torque_definition"] = (
                    "MuJoCo qfrc_actuator generalised actuator force at the same snapshot; "
                    "not data.ctrl and not a torque-sensor measurement")
        return metrics

    @staticmethod
    def _write_curves(path: Path, samples: list[dict]) -> None:
        def vector_width(key: str) -> int:
            return max((len(sample[key]) for sample in samples
                        if sample.get(key) is not None), default=0)

        def vector(sample: dict, key: str, count: int) -> list:
            value = sample.get(key)
            if value is None:
                return [None] * count
            entries = np.asarray(value, dtype=float).reshape(-1).tolist()[:count]
            entries.extend([None] * (count - len(entries)))
            return entries

        nq = vector_width("qpos")
        nr = vector_width("qref")
        nv = vector_width("qvel")
        nu = vector_width("ctrl")
        torque_width = vector_width("actuator_torque_nm")
        qpos = [vector(sample, "qpos", nq) for sample in samples]
        qref = [vector(sample, "qref", nr) for sample in samples]
        error = [
            [left - right if left is not None and right is not None else None
             for left, right in zip(qref_row, qpos_row)]
            for qref_row, qpos_row in zip(qref, qpos)
        ]
        payload = {
            "time": [float(s["time"]) for s in samples],
            "qpos": qpos,
            "qref": qref,
            "error": error,
            "qvel": [vector(sample, "qvel", nv) for sample in samples],
            "ctrl": [vector(sample, "ctrl", nu) for sample in samples],
        }
        if torque_width:
            payload["actuator_torque"] = [
                vector(sample, "actuator_torque_nm", torque_width) for sample in samples]
        # 零外部依赖的离线曲线：浏览器直接打开即可，不需要网络或 Plotly。
        html = """<!doctype html><meta charset='utf-8'><title>Experiment curves</title>
<style>body{font:14px system-ui;margin:24px;color:#17212b}canvas{width:100%;height:320px;border:1px solid #ccd4dc;margin-bottom:24px}</style>
<h1>实验曲线</h1><p id='info'></p><h2>实际位置 qpos（实线）与参考 qref（虚线）</h2><canvas id='q'></canvas><h2>跟踪误差</h2><canvas id='e'></canvas><h2>控制输入 ctrl</h2><canvas id='u'></canvas><h2>执行器力矩 qfrc_actuator</h2><canvas id='t'></canvas>
<script>const D=__DATA__, C=['#1769aa','#d1495b','#2a9d8f','#f4a261','#7b2cbf','#4d908e','#bc6c25','#577590'];
function bounds(groups){const v=groups.flat(2).filter(x=>x!==null&&Number.isFinite(x));if(!v.length)return null;let lo=Math.min(...v),hi=Math.max(...v);if(!(hi>lo)){lo-=1;hi+=1}return[lo,hi]}
function draw(id,groups){const c=document.getElementById(id),r=devicePixelRatio||1,w=c.clientWidth,h=c.clientHeight;c.width=w*r;c.height=h*r;const x=c.getContext('2d');x.scale(r,r);x.clearRect(0,0,w,h);const [lo,hi]=bounds(groups)||[0,1];const n=Math.max(...groups[0].map(a=>a.length));x.strokeStyle='#dfe5ea';for(let k=0;k<5;k++){let y=10+k*(h-20)/4;x.beginPath();x.moveTo(38,y);x.lineTo(w-8,y);x.stroke()}groups.forEach((rows,g)=>{for(let j=0;j<n;j++){x.strokeStyle=C[j%C.length];x.setLineDash(g?[6,4]:[]);x.beginPath();let pen=false;for(let i=0;i<rows.length;i++){const v=rows[i][j];if(v===null||!Number.isFinite(v)){pen=false;continue}const xx=38+i*(w-48)/Math.max(1,rows.length-1),yy=10+(hi-v)*(h-20)/(hi-lo);if(pen)x.lineTo(xx,yy);else x.moveTo(xx,yy);pen=true}x.stroke()}});x.setLineDash([]);x.fillStyle='#52606d';x.fillText(hi.toFixed(3),2,14);x.fillText(lo.toFixed(3),2,h-8)}
document.getElementById('info').textContent=`${D.time.length} samples · ${D.time.at(-1).toFixed(3)} s`;draw('q',[D.qpos,D.qref]);draw('e',[D.error]);draw('u',[D.ctrl]);if(D.actuator_torque)draw('t',[D.actuator_torque]);</script>"""
        path.write_text(html.replace("__DATA__", json.dumps(payload, ensure_ascii=False)), encoding="utf-8")
