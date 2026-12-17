"""Publish joint tracking samples in simulation time without touching the plant.

The transport keeps only the latest snapshot. Each message therefore repeats a
short numbered tail; the frontend deduplicates it and marks unrecoverable gaps.
Full experiment recording remains independent of this display stream.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import uuid

import mujoco

from official_api import messages
from tracking_sample import finite_vector, joint_mapping, sample_joint_state
from trajectory_runtime import current_effective_reference, JointTrajectory


@dataclass(frozen=True)
class LiveTrackingState(messages.Snapshot):
    run_id: str = ""
    experiment_name: str = ""
    model_name: str = ""
    status: str = "idle"
    joint_names: list = field(default_factory=list)
    elapsed_s: float = 0.0
    duration_s: object = None
    compensation_state: str = "unavailable"
    samples: list = field(default_factory=list)
    description: str = ""


class LiveTrackingPublisher:
    """Read a coherent post-controller state, at most 25 times per wall second."""

    def __init__(self, send, frequency: float = 25.0) -> None:
        self._send = send
        self._period = 1.0 / max(frequency, 1.0)
        self._next_publish = 0.0
        self._signature = None
        self._run_id = ""
        self._tail: deque[dict] = deque(maxlen=100)
        self._last_sample_time: float | None = None
        self._sample_index = 0
        self._last_status = ""
        self._joint_names: list[str] = []
        self._qpos_indices: list[int] = []
        self._dof_indices: list[int] = []
        self._actuator_indices: list[list[int]] = []
        self._mapping = None
        self._scratch = None

    def _new_run(self, model, signature) -> None:
        self._signature = signature
        self._run_id = uuid.uuid4().hex
        self._tail.clear()
        self._last_sample_time = None
        self._sample_index = 0
        self._next_publish = 0.0
        self._last_status = ""
        self._joint_names = []
        self._qpos_indices = []
        self._dof_indices = []
        self._actuator_indices = []
        # This panel reports rotational joints only. nq/nv/nu are not assumed
        # interchangeable (e.g. free bases, grippers, actuator transmissions).
        self._mapping = joint_mapping(model)
        self._joint_names = list(self._mapping.names)
        self._qpos_indices = list(self._mapping.qpos_indices)
        self._dof_indices = list(self._mapping.dof_indices)
        self._actuator_indices = [list(group) for group in self._mapping.actuator_indices]
        self._scratch = mujoco.MjData(model)

    @property
    def run_id(self) -> str:
        return self._run_id

    @staticmethod
    def _vector(values, indices) -> list[float | None]:
        return list(finite_vector(values, indices))

    def maybe_publish(self, model, data, runner, simulation, now: float,
                      model_display_name: str = "") -> bool:
        experiment, revision, origin, runner_status = (
            runner.tracking_context() if runner is not None else (None, 0, 0.0, "idle"))
        signature = (id(model), int(simulation.reset_count), revision)
        if signature != self._signature:
            self._new_run(model, signature)
        status = {
            "not_selected": "idle", "loaded": "ready", "load_failed": "error",
            "export_failed": "error",
        }.get(runner_status, runner_status)
        # An ordinary project has no experiment status.  The simulation run
        # itself is the source of truth: start at "ready", then follow
        # run/pause and fall back to "ready" for a fresh (reset) run.
        if experiment is None and status != "error":
            if simulation.running:
                status = "running"
            elif self._last_status in ("running", "paused"):
                status = "paused"
            elif self._joint_names:
                status = "ready"
            else:
                status = "idle"
        elif status == "running" and not simulation.running:
            status = "paused"
        changed = status != self._last_status
        if now < self._next_publish and not changed:
            return False
        self._next_publish = now + (self._period if status == "running" else 0.2)
        duration = float(experiment.duration) if experiment else None
        replay = None
        if experiment is None:
            source = "project"
        elif getattr(experiment, "trajectory", {}).get("type") == "reference_playback":
            source = "reference_playback"
        else:
            source = "experiment"
        if experiment and getattr(experiment, "trajectory", {}).get("type") == "reference_playback":
            from reference_replay import replay_state, set_replay_run_id
            replay = replay_state(data)
            if replay:
                duration = replay["duration_s"]
                set_replay_run_id(data, self._run_id)
        # For an experiment `elapsed_s` stays the run-relative time used by the
        # existing cursor.  A normal project has no experiment origin, so its
        # elapsed time IS simulation time; `simulation_time_s` is always
        # data.time for cross-checking against exported time_s.
        simulation_time = float(data.time)
        elapsed = (max(0.0, simulation_time - origin) if experiment is not None
                   else max(0.0, simulation_time))
        # Floating-point elapsed can land just below the last archived sample
        # (e.g. 9.031999999999 vs 9.032). Once the runner confirmed completion,
        # publish the exact end of the dataset so the cursor and exports agree.
        if status == "completed" and duration is not None:
            elapsed = max(elapsed, float(duration))
        if (self._joint_names
                and (self._last_sample_time is None or elapsed > self._last_sample_time + 1e-10)):
            # Reference playback has no joint-waypoint reference at all; its
            # curves live in the dedicated reference endpoint.  Still publish
            # elapsed/status so the comparison panel gets a playback cursor.
            try:
                reference, _ = current_effective_reference(data)
            except Exception:                                       # noqa: BLE001
                reference = None
            # While loaded/at t=0 a joint-waypoint plugin has not stepped yet.
            # The declared first waypoint is still a valid planned reference.
            if reference is None and experiment is not None and status == "ready":
                try:
                    reference = JointTrajectory(experiment.trajectory).sample(0.0).qpos
                except Exception:                                   # noqa: BLE001
                    reference = None
            # mj_step leaves some derived forces at the preceding step. Evaluate
            # the current q/v/ctrl/activation together in a private data object.
            # This also handles position servos, gear ratios and force clamps;
            # raw data.ctrl is deliberately never presented as joint torque.
            point = sample_joint_state(
                model, data, reference, mapping=self._mapping, scratch=self._scratch)
            self._sample_index += 1
            point["sample_index"] = self._sample_index
            point["elapsed_s"] = elapsed
            point["source"] = source
            point["compensation_torque_nm"] = None
            self._tail.append(point)
            self._last_sample_time = elapsed
        self._last_status = status
        native_model_name = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_MODEL, 0) or ""
        self._send(LiveTrackingState(
            run_id=self._run_id,
            experiment_name=experiment.name if experiment else "",
            model_name=native_model_name or str(model_display_name or ""),
            status=status,
            joint_names=list(self._joint_names),
            elapsed_s=elapsed,
            duration_s=duration,
            # No controller in this first integration applies friction feedforward.
            # The calibrated model's passive damping/friction are not compensation.
            compensation_state="unavailable",
            samples=list(self._tail),
            description=(
                f"source={source}; time_basis=simulation_time_s; "
                "torque=qfrc_actuator evaluated at current state/control in a private MjData; "
                "control_input is raw actuator input, not torque"
            ),
        ))
        return True
