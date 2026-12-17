"""Run-scoped editing and export at the simulation boundary."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
from queue import SimpleQueue
from threading import Lock, Thread
from types import SimpleNamespace

from official_api import messages, mujoco
from tracking_sample import joint_mapping, snapshot_fields


class SnapshotSampler:
    """One per simulation thread. No model or scratch state crosses a model swap."""

    def __init__(self):
        self.model = None

    def fields(self, model, data, reference):
        if self.model is not model:
            self.mapping = joint_mapping(model)
            self.scratch = mujoco.MjData(model)
            self.model = model
        return snapshot_fields(model, data, reference, mapping=self.mapping, scratch=self.scratch)


@dataclass(frozen=True)
class ObservationCommand(messages.Snapshot):
    action: str = ""
    run_id: str = ""
    request_id: str = ""
    key: str = ""
    value: float = 0.0


class ObservationBridge:
    name = "关节观测"
    takes_control = False

    def __init__(self, registry, applier, context):
        self.registry, self.applier, self.context = registry, applier, context
        self.run_id = ""
        self.signature = None
        self.outcomes = deque(maxlen=32)
        self._rows = deque(maxlen=12000)
        self._export_lock = Lock()
        self._completed = SimpleQueue()
        self.sampler = SnapshotSampler()

    def capture(self, run_id):
        model, data, revision, experiment, origin = self.context()
        if run_id != self.run_id:
            self.run_id = run_id
            self.signature = (id(model), revision)
            self._rows.clear()
            self.outcomes.clear()
        while not self._completed.empty():
            result = self._completed.get()
            if result["run_id"] == run_id:
                self.outcomes.append(result)
        if experiment or not model.njnt or (self._rows and data.time <= self._rows[-1].time):
            return
        # Ordinary projects have no experiment recorder. Keep only the same
        # bounded interval as the live display, sampled on its publication ticks.
        from trajectory_runtime import current_effective_reference
        qref, vref = current_effective_reference(data)
        while self._rows and self._rows[0].time < data.time - 120:
            self._rows.popleft()
        self._rows.append(SimpleNamespace(
            tracking_run_id=run_id, time=float(data.time), qpos=data.qpos.copy(),
            qvel=data.qvel.copy(), ctrl=data.ctrl.copy(), ctrlrange=model.actuator_ctrlrange.copy(),
            joint_names=[model.joint(i).name or f"joint_{i}" for i in range(model.njnt)],
            target_qpos=None if qref is None else qref.copy(),
            target_qvel=None if vref is None else vref.copy(),
            **self.sampler.fields(model, data, qref)))

    def _export(self, rows, result):
        try:
            from experiment_results import ExperimentResultRecorder
            recorder = ExperimentResultRecorder(None, 1e6, source="project")
            for row in rows:
                recorder.observe(row)
            self._completed.put(dict(result, directory=str(recorder.export())))
        except Exception as exc:
            self._completed.put(dict(result, error=str(exc)))
        finally:
            self._export_lock.release()

    @messages.handler
    def on_command(self, command: ObservationCommand) -> bool:
        from parameter_bridge import ParameterUpdate, collect_parameters
        model, data, revision, experiment, origin = self.context()
        result = dict(request_id=command.request_id, run_id=command.run_id,
                      key=command.key, elapsed_s=max(0., float(data.time) - origin),
                      simulation_time_s=float(data.time))
        try:
            if (not command.run_id or command.run_id != self.run_id
                    or self.signature != (id(model), revision)):
                raise ValueError("Run changed")
            if command.action == "export":
                if experiment or not self._rows:
                    raise ValueError("No project samples")
                if not self._export_lock.acquire(False):
                    raise ValueError("Export in progress")
                Thread(target=self._export, args=(tuple(self._rows), result), daemon=True).start()
                return False
            item = collect_parameters(self.registry).get(command.key)
            if command.action != "apply" or not item or item["parameter"] == "trajectory":
                raise ValueError("Parameter unavailable")
            low, high = item["range"]
            value = float(command.value)
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{low:g} – {high:g}")
            # This is the boundary immediately before the next physics step.
            # Reading the plugin back is essential: queue acceptance isn't application.
            count = self.applier.applied_count
            self.applier.on_update(ParameterUpdate(updates={command.key: value}))
            actual = collect_parameters(self.registry)[command.key]["value"]
            if self.applier.applied_count == count or not math.isfinite(actual):
                raise ValueError("Controller rejected update")
            result["value"] = actual
        except Exception as exc:
            result["error"] = str(exc)
        self.outcomes.append(result)
        return False
