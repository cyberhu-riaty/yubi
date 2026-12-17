"""Replay one processed UR10 reference trajectory in the native 3D viewport.

This is deliberately a **replay**, not a forward-control reproduction.  The
archived q/dq samples are written to ``data.qpos``/``data.qvel`` after the
physics step and ``mj_forward`` refreshes the kinematics used by the viewport.
The independent inverse-dynamics recompute is exposed separately by
``runtime/reference_replay.py``; it is not used to move the robot here.

The archived reference is trimmed by 0.5 s at both ends, so its last sample is
already slightly away from the vertical ``paper_home`` pose.  After the replay
duration we append a 0.5 s quintic Hermite segment that matches the reference
end position/velocity/acceleration and lands exactly on ``paper_home`` with
zero velocity and acceleration.  This keeps the whole playback C2-smooth.
"""
from __future__ import annotations

import os

import numpy as np

import plugin_system as studio
from plugin_system import ControlPlugin, step_handler
from simulation_control import SimulationControlCommand
from experiment_registry import experiment_registry
from reference_replay import JOINT_NAMES, load_trajectory, trajectory_indices, set_replay_state


# 参考数据首尾各裁 0.5 s（ur10_all_model_combinations.py --trim-seconds）。
# 回放结束后用同样时长的五次 Hermite 过渡回 paper_home，避免速度突变。
TAIL_SECONDS = 0.5
PAPER_HOME_KEYFRAME = "paper_home"
PAPER_HOME_FALLBACK = np.array([0.0, -np.pi / 2.0, 0.0, -np.pi / 2.0, 0.0, 0.0])


class ReferenceReplayPlayer(ControlPlugin):
    name = "UR10 参考轨迹回放"
    english_name = "UR10 reference trajectory replay"
    version = "1.1"
    author = "驭臂"
    description = "按处理后的实机参考 q/dq 回放 3D 运动，仅用于同步查看参考曲线；不代表正向控制复现。"
    takes_control = False
    # 参数面板显示为「参考轨迹」；0–9 对应 trajectory_N_identified_results.mat
    trajectory = 0.0

    def __init__(self) -> None:
        self._model = None
        self._data = None
        self._index = 0
        self._index_initialized = False
        self._reference = None
        self._qpos_addresses: tuple[int, ...] = ()
        self._dof_addresses: tuple[int, ...] = ()
        self._home_q: np.ndarray | None = None
        self._start_time: float | None = None
        self._last_time: float | None = None
        self._last_error = ""

    def check_model_compatibility(self, model) -> str:
        mj = studio.mujoco
        hinges = [int(index) for index in range(model.njnt)
                  if model.jnt_type[index] == mj.mjtJoint.mjJNT_HINGE]
        if len(hinges) != 6:
            return f"参考回放需要 6 个 hinge 关节，当前模型有 {len(hinges)} 个"
        return ""

    def receive_model(self, event) -> None:
        self._model = getattr(event, "model", None)
        self._data = getattr(event, "data", None)
        self._reference = None
        # Keep an already selected trajectory across receive_model: project
        # parameter restore calls set_parameter() before ModelEvent delivery.
        self._start_time = None
        self._last_time = None
        model = self._model
        if model is None:
            self._qpos_addresses = ()
            self._dof_addresses = ()
            self._home_q = None
            return
        hinges = [int(index) for index in range(model.njnt)
                  if model.jnt_type[index] == studio.mujoco.mjtJoint.mjJNT_HINGE]
        self._qpos_addresses = tuple(int(model.jnt_qposadr[joint]) for joint in hinges)
        self._dof_addresses = tuple(int(model.jnt_dofadr[joint]) for joint in hinges)
        self._home_q = self._resolve_home_q(model)
        self._ensure_reference()
        self._apply(0.0)

    def _experiment_index(self) -> int | None:
        key = str(os.environ.get("YUBI_CURRENT_EXPERIMENT", "") or "").strip()
        if not key:
            return None
        try:
            experiment = experiment_registry.create(key)
        except Exception:                                               # noqa: BLE001
            return None
        if str(experiment.trajectory.get("type") or "") != "reference_playback":
            return None
        try:
            return int(experiment.trajectory.get("index", 0))
        except (TypeError, ValueError):
            return 0

    def _ensure_reference(self) -> None:
        if self._reference is not None:
            return
        if not self._index_initialized:
            from_experiment = self._experiment_index()
            if from_experiment is not None:
                self._index = from_experiment
            self._index_initialized = True
        index = self._index
        if index not in trajectory_indices():
            self._last_error = f"参考轨迹 {index} 不存在"
            return
        try:
            self._reference = load_trajectory(index, include_recompute=False)
            self._index = index
            self._last_error = ""
        except Exception as exc:                                        # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"

    def _resolve_home_q(self, model) -> np.ndarray:
        """竖直目标位：优先取模型 paper_home 关键帧，缺失时用论文初始位。"""
        try:
            mj = studio.mujoco
            key = int(mj.mj_name2id(model, mj.mjtObj.mjOBJ_KEY, PAPER_HOME_KEYFRAME))
            if key >= 0:
                values = np.asarray(model.key_qpos[key], dtype=float)
                addresses = list(self._qpos_addresses)
                if addresses and max(addresses) < values.size:
                    return values[addresses].copy()
        except Exception:                                               # noqa: BLE001
            pass
        return PAPER_HOME_FALLBACK.copy()

    def _tail_state(self, tau: float) -> tuple[np.ndarray, np.ndarray]:
        """返回收尾段 tau 时刻的 q/dq（五次 Hermite，接缝处 C2 连续）。

        约束：s=0 时 q/qd/qdd 等于参考末帧；s=1 时 q=paper_home、qd=qdd=0。
        这样回放结束进入收尾时速度不跳变，落回竖直位时也自然停住。
        """
        home = self._home_q if self._home_q is not None else PAPER_HOME_FALLBACK
        if self._reference is None or tau >= TAIL_SECONDS:
            return home.copy(), np.zeros(len(JOINT_NAMES))

        q0 = np.asarray(self._reference.q_actual_rad[-1], dtype=float)
        v0 = np.nan_to_num(np.asarray(self._reference.dq_actual_rad_s[-1], dtype=float),
                           nan=0.0, posinf=0.0, neginf=0.0)
        a0 = np.nan_to_num(np.asarray(self._reference.ddq_actual_rad_s2[-1], dtype=float),
                           nan=0.0, posinf=0.0, neginf=0.0)

        s = min(1.0, max(0.0, tau / TAIL_SECONDS))
        s2, s3, s4, s5 = s * s, s**3, s**4, s**5
        h00 = 1.0 - 10.0 * s3 + 15.0 * s4 - 6.0 * s5
        h10 = s - 6.0 * s3 + 8.0 * s4 - 3.0 * s5
        h20 = 0.5 * s2 - 1.5 * s3 + 1.5 * s4 - 0.5 * s5
        h01 = 10.0 * s3 - 15.0 * s4 + 6.0 * s5
        dh00 = -30.0 * s2 + 60.0 * s3 - 30.0 * s4
        dh10 = 1.0 - 18.0 * s2 + 32.0 * s3 - 15.0 * s4
        dh20 = s - 4.5 * s2 + 6.0 * s3 - 2.5 * s4
        dh01 = 30.0 * s2 - 60.0 * s3 + 30.0 * s4

        t = TAIL_SECONDS
        q = h00 * q0 + h10 * t * v0 + h20 * t * t * a0 + h01 * home
        dq = (dh00 * q0 + dh10 * t * v0 + dh20 * t * t * a0 + dh01 * home) / t
        return q, dq

    def _apply(self, elapsed_s: float) -> None:
        if self._reference is None or self._model is None or self._data is None:
            return
        q, dq = self._reference.interpolate_state(elapsed_s)
        duration = self._reference.duration_s
        if self._home_q is not None and duration > 0.0 and elapsed_s > duration:
            q, dq = self._tail_state(elapsed_s - duration)
        data = self._data
        for column, address in enumerate(self._qpos_addresses):
            data.qpos[address] = q[column]
        for column, address in enumerate(self._dof_addresses):
            data.qvel[address] = dq[column]
        # The model has position-servo actuators; keep their target on the
        # replayed state so the physics step does not fight the replay.
        if int(data.ctrl.size) == len(q):
            data.ctrl[:] = q
        data.qfrc_applied[:] = 0.0
        studio.mujoco.mj_forward(self._model, data)
        set_replay_state(data, self._index, elapsed_s, self._reference.duration_s)

    @step_handler
    def on_simulation_command(self, command: SimulationControlCommand) -> bool:
        action = str(getattr(command, "action", "") or "")
        if action in ("run", "运行"):
            self._ensure_reference()
            now = float(getattr(self._data, "time", 0.0))
            if self._start_time is None:
                self._start_time = now
            self._last_time = now
            self._apply(max(0.0, now - self._start_time))
        elif action in ("reset", "复位"):
            self._start_time = None
            self._last_time = None
            if self._reference is None:
                self._ensure_reference()
            self._apply(0.0)
        return False

    @step_handler
    def step(self, event: studio.messages.StepEvent) -> bool:
        self._model = event.model
        self._data = event.data
        self._ensure_reference()
        if self._reference is None:
            return False
        data_time = float(event.data.time)
        if self._start_time is None or (self._last_time is not None and data_time + 1e-12 < self._last_time):
            self._start_time = data_time
        self._last_time = data_time
        elapsed = max(0.0, data_time - float(self._start_time))
        self._apply(elapsed)
        return False

    def adjustable_parameters(self) -> dict:
        indices = trajectory_indices()
        low = float(min(indices)) if indices else 0.0
        high = float(max(indices)) if indices else 0.0
        return {
            "trajectory": {
                "value": float(self._index),
                "range": (low, high),
                "step": 1.0,
                "unit": "index",
                "label": "参考轨迹",
            },
        }

    def set_parameter(self, name: str, value: float) -> str:
        if name != "trajectory":
            return super().set_parameter(name, value)
        index = int(round(float(value)))
        if index not in trajectory_indices():
            return f"参考轨迹 {index} 不存在"
        self._index = index
        self._index_initialized = True
        self._reference = None
        self._start_time = None
        self._last_time = None
        self._ensure_reference()
        self._apply(0.0)
        return self._last_error

    def status(self) -> dict:
        if self._reference is None:
            return {"参考轨迹": "未加载", "来源": "处理后的参考数据"}
        duration = self._reference.duration_s
        elapsed = 0.0
        if self._start_time is not None and self._data is not None:
            elapsed = max(0.0, float(self._data.time) - self._start_time)
        if self._home_q is not None and duration > 0.0 and elapsed > duration:
            return {
                "参考轨迹": self._index,
                "回放": "回归默认位置…",
                "来源": "处理后的参考数据（非原始 RTDE）",
            }
        return {
            "参考轨迹": self._index,
            "回放": f"{min(elapsed, duration):.2f}/{duration:.2f} s",
            "来源": "处理后的参考数据（非原始 RTDE）",
        }


plugin_class = ReferenceReplayPlayer
