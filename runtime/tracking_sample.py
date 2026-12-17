"""Same-instant joint sampling shared by the live stream and result export.

Both snapshot paths must describe the *same* simulation instant.  This module
therefore owns the index mapping, the finite-value filter and the private
``MjData`` copy used to evaluate ``qfrc_actuator``.  Reading the force copied
from the current ``qpos/qvel/ctrl/act`` never calls ``mj_step`` and never
changes the live simulation state.

Three index spaces are kept explicitly apart:

* qpos address  (``model.jnt_qposadr``) -> position and effective target;
* dof address   (``model.jnt_dofadr``)  -> velocity and actuator force;
* actuator index (``actuator_trnid``)   -> raw control input.

They are not interchangeable: models may contain a free joint, a slide joint,
a gripper or a transmission.  Observation axes are scalar hinge joints, in
model joint order (the same scope as the existing tracking panel).  The
generalised actuator force is MuJoCo's ``qfrc_actuator``; it is *not*
``data.ctrl``, and is not a torque-sensor reading.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

import mujoco
import numpy as np

__all__ = [
    "JointMapping",
    "joint_mapping",
    "finite_vector",
    "actuator_torque",
    "sample_joint_state",
    "snapshot_fields",
]


@dataclass(frozen=True)
class JointMapping:
    """Index maps for the model's scalar hinge joints (all equal length)."""

    names: tuple[str, ...]
    qpos_indices: tuple[int, ...]
    dof_indices: tuple[int, ...]
    #: Actuator ids connected to each hinge (possibly zero or several).
    actuator_indices: tuple[tuple[int, ...], ...]
    actuator_names: tuple[str, ...]
    #: For every actuator in model order: tracking joint index, or -1.
    actuator_joint_indices: tuple[int, ...]

    @property
    def joint_count(self) -> int:
        return len(self.names)

    def as_dict(self) -> dict:
        """JSON-friendly mapping suitable for an export manifest."""
        return {
            "joint_names": list(self.names),
            "qpos_indices": list(self.qpos_indices),
            "dof_indices": list(self.dof_indices),
            "actuator_indices": [list(group) for group in self.actuator_indices],
            "actuator_names": list(self.actuator_names),
            "actuator_joint_indices": list(self.actuator_joint_indices),
        }


def _name(model, object_type, index: int, fallback: str) -> str:
    try:
        name = mujoco.mj_id2name(model, object_type, index)
    except Exception:                                                   # noqa: BLE001
        name = None
    return str(name) if name else fallback


def joint_mapping(model) -> JointMapping:
    """Build the explicit qpos/dof/actuator maps for a MuJoCo model.

    Only ``mjJNT_HINGE`` joints become observation axes: a free/ball/slide
    joint does not map one scalar position to one axis.  Actuator links are
    resolved through ``actuator_trnid`` (joint transmissions only), never by
    assuming actuator order equals joint order.
    """
    joint_count = int(getattr(model, "njnt", 0))
    hinge_joints = [
        joint for joint in range(joint_count)
        if int(model.jnt_type[joint]) == int(mujoco.mjtJoint.mjJNT_HINGE)
    ]
    joint_index = {joint: index for index, joint in enumerate(hinge_joints)}
    names = tuple(
        _name(model, mujoco.mjtObj.mjOBJ_JOINT, joint, f"joint_{joint}")
        for joint in hinge_joints
    )
    qpos_indices = tuple(int(model.jnt_qposadr[joint]) for joint in hinge_joints)
    dof_indices = tuple(int(model.jnt_dofadr[joint]) for joint in hinge_joints)

    actuator_count = int(getattr(model, "nu", 0))
    actuator_names = tuple(
        _name(model, mujoco.mjtObj.mjOBJ_ACTUATOR, actuator, f"actuator_{actuator}")
        for actuator in range(actuator_count)
    )
    per_joint: list[list[int]] = [[] for _ in hinge_joints]
    actuator_joint_indices = [-1] * actuator_count
    joint_transmission_types = {
        int(mujoco.mjtTrn.mjTRN_JOINT),
        int(mujoco.mjtTrn.mjTRN_JOINTINPARENT),
    }
    for actuator in range(actuator_count):
        try:
            transmission = int(model.actuator_trntype[actuator])
        except Exception:                                               # noqa: BLE001
            continue
        if transmission not in joint_transmission_types:
            continue
        joint = int(model.actuator_trnid[actuator, 0])
        index = joint_index.get(joint)
        if index is None:
            continue
        per_joint[index].append(actuator)
        actuator_joint_indices[actuator] = index

    return JointMapping(
        names=names,
        qpos_indices=qpos_indices,
        dof_indices=dof_indices,
        actuator_indices=tuple(tuple(group) for group in per_joint),
        actuator_names=actuator_names,
        actuator_joint_indices=tuple(actuator_joint_indices),
    )


def finite_vector(values, indices: Sequence[int]) -> tuple[float | None, ...]:
    """Read indices from ``values``; non-finite or missing entries become None.

    ``None`` is kept as a real "no reading" marker and is never replaced by
    zero.  Short arrays and non-numeric entries are unavailable readings too.
    """
    if values is None:
        return (None,) * len(indices)
    try:
        size = len(values)
    except TypeError:
        return (None,) * len(indices)
    result: list[float | None] = []
    for index in indices:
        if index < 0 or index >= size:
            result.append(None)
            continue
        try:
            value = float(values[index])
        except (TypeError, ValueError):
            result.append(None)
            continue
        result.append(value if math.isfinite(value) else None)
    return tuple(result)


def _copy_forward(model, data, scratch=None):
    """Copy the live state into a private MjData and refresh derived forces."""
    if scratch is None:
        scratch = mujoco.MjData(model)
    mujoco.mj_copyData(scratch, model, data)
    mujoco.mj_forward(model, scratch)
    return scratch


def actuator_torque(model, data, scratch=None) -> np.ndarray:
    """Return a copy of ``qfrc_actuator`` at the current state (nv vector).

    This is the actual generalised actuator force MuJoCo applies for the
    current qpos/qvel/ctrl/act; it is evaluated on a private data copy so the
    live state (including ``data.time``) is left untouched.
    """
    scratch = _copy_forward(model, data, scratch)
    return np.array(scratch.qfrc_actuator, dtype=float, copy=True)


def _sample_values(model, data, reference, mapping: JointMapping,
                   torque_all) -> dict:
    position = finite_vector(data.qpos, mapping.qpos_indices)
    target = finite_vector(reference, mapping.qpos_indices) if reference is not None else (None,) * mapping.joint_count
    velocity = finite_vector(data.qvel, mapping.dof_indices)
    torque = finite_vector(torque_all, mapping.dof_indices)
    error = tuple(
        target_value - position_value
        if target_value is not None and position_value is not None else None
        for target_value, position_value in zip(target, position)
    )
    control = finite_vector(data.ctrl, range(int(getattr(model, "nu", 0))))
    return {
        "simulation_time_s": float(data.time),
        "joint_names": list(mapping.names),
        "position_rad": list(position),
        "reference_rad": list(target),
        "velocity_rad_s": list(velocity),
        "error_rad": list(error),
        "actuator_torque_nm": list(torque),
        "control_input": list(control),
    }


def sample_joint_state(model, data, reference=None, *, mapping: JointMapping | None = None,
                       scratch=None) -> dict:
    """Read one coherent per-hinge-joint sample at the current instant.

    ``reference`` is a qpos-space vector (from
    ``trajectory_runtime.current_effective_reference`` or a trajectory); pass
    ``None`` when the project has no effective target so the target/error
    fields stay all-null.  The returned dictionary matches the wire sample
    keys used by ``tracking.state`` plus ``simulation_time_s`` and the raw
    ``control_input`` vector in actuator order.
    """
    mapping = mapping or joint_mapping(model)
    scratch = _copy_forward(model, data, scratch)
    torque_all = np.array(scratch.qfrc_actuator, dtype=float, copy=True)
    return _sample_values(model, data, reference, mapping, torque_all)


def snapshot_fields(model, data, reference=None, *, mapping: JointMapping | None = None,
                    scratch=None) -> dict:
    """Fields for the two snapshot paths (``experiment_bridge`` and viewport).

    Merge the result into ``SimpleNamespace`` passed to
    ``ExperimentResultRecorder.observe`` and/or ``_ViewportStateSnapshot``::

        self._recorder.observe(SimpleNamespace(
            time=data.time, qpos=data.qpos, qvel=data.qvel, ctrl=data.ctrl,
            target_qpos=target, target_qvel=None, ctrlrange=model.actuator_ctrlrange,
            joint_names=[...], **snapshot_fields(model, data, target),
        ))

    ``actuator_torque_nm`` is the full ``nv`` vector (DoF order) for the CSV;
    ``tracking_joint_state`` holds the per-hinge vectors, same-time target and
    the explicit index map metadata.  Nothing here mutates ``data``.
    """
    mapping = mapping or joint_mapping(model)
    scratch = _copy_forward(model, data, scratch)
    torque_all = np.array(scratch.qfrc_actuator, dtype=float, copy=True)
    tracking_state = _sample_values(model, data, reference, mapping, torque_all)
    return {
        "tracking_joint_state": tracking_state,
        "tracking_joint_map": mapping.as_dict(),
        "tracking_joint_names": list(mapping.names),
        "actuator_torque_nm": torque_all,
        "control_input": np.array(data.ctrl, dtype=float, copy=True),
        "simulation_time_s": float(data.time),
    }
