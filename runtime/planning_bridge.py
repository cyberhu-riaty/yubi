"""
planning_bridge.py — planning commands, trajectory generation and execution state

分工（沿用本项目"桥只翻译、算法只算数"的既有形状）：

    `runtime/trajectory_planning.py` —— **纯函数**：数组进、数组出，不碰 mujoco、不碰 UI
    本模块              —— 插件：收命令、拿模型、调内核、发结果

★ 这一层唯一"知道 mujoco"的地方，就是把 `MjModel` 的**真实限位**读出来：
    `jnt_limited` / `jnt_range` / `actuator_ctrlrange`
  这直接消掉了 LE 的缺陷 ⑧（ER15/6 轴硬编码）：限位跟着当前加载的模型走，
  换成 6 轴 UR5e 就是 6 条限位，换成 7 轴 iiwa14 就是 7 条。

⚠️ 限位从哪来（这件事必须写清楚，否则"规划通过"是假的）：
    MuJoCo 的 `jnt_range` 是**位置**范围，不是速度/加速度限位。
    速度/加速度/加加速度限位在 MJCF 里没有标准字段，所以我们按下面的顺序取：
      ① 用户在界面上显式给的（`命令.规划` 里带）—— 最优先
      ② 模型里若有 `jnt_user` 之类的自定义字段 —— 目前不读（没有约定）
      ③ 兜底：按"关节能在 1 秒内走完整个行程"估速度上限，加速度取 4×v，jerk 取 20×a
    ③ 是**估算**，所以结果里会标明 `限位来源 = 估算`，界面上也照实显示 ——
    不能让用户以为那是厂家给的额定值。
"""
from __future__ import annotations

import dataclasses
import uuid
import json
import os
import shutil
import tempfile
import time
import uuid
from typing import Any, Callable

import numpy as np

from official_api import messages


# ---------------------------------------------------------------------------
# 界面 → 仿真侧
# ---------------------------------------------------------------------------
@dataclasses.dataclass(frozen=True)
class PlanningCommand(messages.Snapshot):
    action: str = "plan"
    # 直接给航点（每项是一组关节角）。给了就用它，不给就用已记录的。
    #   ★ 这条不是"为了方便测试"才加的：规格里"关节航点"本来就是一种**显式输入**，
    #     用户应该有办法直接贴一组航点进来，而不是只能靠"摆姿势 → 记录"。
    waypoints: tuple = ()
    # 笛卡尔航点（每项 `{xyz: [x,y,z]}`，单位米）。给了就**先做逆解**再规划。
    #   ★ 只支持位置（3 个数）。姿态约束这一版**没做** —— 见 inverse_kinematics.py，
    #     宁可明确说"不支持"，也不要把姿态悄悄忽略掉。
    cartesian_waypoints: tuple = ()
    # 显式限位（可选；不给就用下面 `限位来源` 里说的规则）
    velocity_limits: tuple = ()
    acceleration_limits: tuple = ()
    jerk_limits: tuple = ()
    grid_size: int = 2000
    smoothing_iterations: int = 0
    smoothing_factor: float = 0.4
    deviation_tolerance: float = 0.02
    plan_id: str = ""


# ---------------------------------------------------------------------------
# 仿真侧 → 界面
# ---------------------------------------------------------------------------
@dataclasses.dataclass(frozen=True)
class PlanningResult(messages.Snapshot):
    status: str = "idle"
    waypoint_count: int = 0
    dof: int = 0
    duration_s: float = 0.0
    path_length: float = 0.0
    # ---- 校验（全部来自内核的回算，不是估的）----
    max_joint_velocity: float = 0.0
    max_joint_acceleration: float = 0.0
    max_joint_jerk: float = 0.0
    velocity_margin: float = 0.0
    acceleration_margin: float = 0.0
    jerk_margin: float = 0.0
    terminal_velocity: float = 0.0
    smoothing_deviation: float = 0.0
    # ---- 诊断 ----
    bottleneck_joint: int = -1
    bottleneck_type: str = ""
    bottleneck_position: float = 0.0
    optimal_lower_bound: float = 0.0
    actual_to_lower_bound: float = 0.0
    limit_source: str = ""
    timestamp: str = ""
    reason: str = ""
    # ---- 换约束重规划后的对比（同一批航点、不同限位）----
    #   每项：{上次时长, 本次时长, 时长变化%, 上次最大速度, 本次最大速度,
    #          上次约束, 本次约束, 上次sd[], 本次sd[]}
    comparison: Any = None
    # ---- 笛卡尔航点的逆解结果 ----
    inverse_kinematics: str = ""
    # ---- 离线产物与执行 ----
    output_path: str = ""
    execution_status: str = "idle"
    execution_progress: float = 0.0
    # ---- 曲线（给界面画速度包络与 s(t)）----
    envelope: tuple = ()
    path_axis: tuple = ()
    speed_axis: tuple = ()
    # 提示信息：记录航点的结果、被忽略的重复姿态、模型切换导致结果清除等。
    # 它与 reason（失败原因）分开，避免把成功的“已忽略”误当成错误。
    notice: str = ""
    # 本次实际采用的约束。界面据此把“结果对应的输入”和当前输入作比较，
    # 并在视图重新挂载时恢复显式限值。
    velocity_limits: tuple = ()
    acceleration_limits: tuple = ()
    jerk_limits: tuple = ()
    plan_id: str = ""


def _parse_waypoints(raw) -> list[list[float]]:
    """解析 `[{"q": [...]}, ...]` 或 `[[...], ...]` 形式的航点。

    ★ 契约里只放**对象**形式（`object[]`），因为那是能被 JSON Schema 描述的；
      但内部接收时对裸数组也宽容 —— 用户从文档里复制一组数过来不该报错。
    """
    output: list[list[float]] = []
    for item in (raw or []):
        if isinstance(item, dict):
            payload = item.get("q") or []
        else:
            payload = item
        group = [float(x) for x in payload]
        if group:
            output.append(group)
    return output


# ---------------------------------------------------------------------------
# 离线产物
# ---------------------------------------------------------------------------
def _trajectory_directory(package_root: str) -> str:
    return os.path.join(package_root, "输出", "05_轨迹")


def _save_trajectory(report, package_root: str, project_name: str = "") -> str:
    """把规划结果写成**离线产物**：`轨迹.csv` + `轨迹.meta.json`。

    ★ 为什么必须落盘（规格里"完整实现"明确要求"把这条轨迹作为离线产物存下来"）：
      规划出来的东西只在内存里 = 用户拿不走、下次打开就没了，
      这一项就永远停在"能算"而不是"能用"。
    ★ 为什么 CSV + 元信息分开：
      CSV 要能被 numpy/pandas/Excel 直接读（时间-位置-速度-加速度）；
      而约束、限位来源、校验数字是**给人看的上下文**，塞进 CSV 表头会把表弄脏。
    """
    import time as _t
    parent = _trajectory_directory(package_root)
    os.makedirs(parent, exist_ok=True)
    safe_name = "".join(c for c in (project_name or "未命名")
                        if c not in '/\\:*?"<>|').strip() or "未命名"
    stamp = _t.strftime("%Y%m%d_%H%M%S") + f"_{_t.time_ns() % 1_000_000_000:09d}"
    # Write into a hidden temporary directory on the same filesystem, verify the
    # two files, then publish with one rename. A crash or a failed write never
    # leaves a directory that looks like a complete planning result.
    temporary = tempfile.mkdtemp(prefix=f".{safe_name}_{stamp}_", dir=parent)
    t_ = np.asarray(report.t, dtype=float)
    q = np.asarray(report.q, dtype=float)
    qd = np.asarray(report.qd, dtype=float)
    qdd = np.asarray(report.qdd, dtype=float)
    n = q.shape[1] if q.ndim == 2 else 0
    columns = ["t", "s", "sd"]
    series = [t_, np.asarray(report.s, dtype=float), np.asarray(report.sd, dtype=float)]
    for i in range(n):
        columns.append(f"q{i}")
        series.append(q[:, i])
    for i in range(n):
        columns.append(f"qd{i}")
        series.append(qd[:, i])
    for i in range(n):
        columns.append(f"qdd{i}")
        series.append(qdd[:, i])
    matrix = np.column_stack(series)
    try:
        np.savetxt(os.path.join(temporary, "轨迹.csv"), matrix, delimiter=",",
                   header=",".join(columns), comments="", fmt="%.9g")

        metadata = {
            "schema_version": 2,
            "generated_at": _t.strftime("%Y-%m-%d %H:%M:%S"),
            "project": project_name,
            "source": "驭臂 · 轨迹规划",
            "sampling": {"points": int(t_.size), "duration_s": float(report.duration_s),
                         "grid_size": int(report.grid_size)},
            "path": {"length": float(report.path_length), "waypoints": int(report.waypoint_count)},
            "validation": {
                "max_joint_velocity": float(report.max_joint_velocity),
                "max_joint_acceleration": float(report.max_joint_acceleration),
                "max_joint_jerk": float(report.max_joint_jerk),
                "velocity_margin": float(report.velocity_margin),
                "acceleration_margin": float(report.acceleration_margin),
                "jerk_margin": float(report.jerk_margin),
                "terminal_velocity": float(report.terminal_velocity),
                "smoothing_deviation": float(report.smoothing_deviation),
                "bottleneck": {"type": str(report.bottleneck_type),
                               "joint": int(report.bottleneck_joint),
                               "position_s": float(report.bottleneck_position)},
            },
            "notes": ("加加速度本版只校验不整形：峰值出现在前后向扫描的切换点，"
                      "要做 S 曲线整形才能真限住。"),
        }
        with open(os.path.join(temporary, "轨迹.meta.json"), "w", encoding="utf-8") as f:
            json.dump(metadata, f, ensure_ascii=False, indent=2)
        for name in ("轨迹.csv", "轨迹.meta.json"):
            path = os.path.join(temporary, name)
            if not os.path.isfile(path) or os.path.getsize(path) <= 0:
                raise RuntimeError(f"规划产物不完整：{name}")
        directory = os.path.join(
            parent, f"{safe_name}_{stamp}_{uuid.uuid4().hex[:8]}")
        if os.path.exists(directory):
            directory = os.path.join(
                parent, f"{safe_name}_{stamp}_{uuid.uuid4().hex}")
        os.rename(temporary, directory)
        return directory
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


# ---------------------------------------------------------------------------
# 限位推断
# ---------------------------------------------------------------------------
def joint_position_bounds(model) -> tuple[np.ndarray, np.ndarray]:
    """按 qpos 地址建立位置边界；连续关节与单自由度有限位关节分开处理。"""
    import mujoco
    nq = int(getattr(model, "nq", 0))
    lower = np.full(nq, -np.inf, dtype=float)
    upper = np.full(nq, np.inf, dtype=float)
    for joint in range(int(getattr(model, "njnt", 0))):
        if not bool(model.jnt_limited[joint]):
            continue
        if int(model.jnt_type[joint]) not in (
                int(mujoco.mjtJoint.mjJNT_HINGE), int(mujoco.mjtJoint.mjJNT_SLIDE)):
            continue
        address = int(model.jnt_qposadr[joint])
        if 0 <= address < nq:
            lower[address], upper[address] = (float(model.jnt_range[joint, 0]),
                                               float(model.jnt_range[joint, 1]))
    return lower, upper


def infer_limits_from_model(model) -> tuple[np.ndarray, np.ndarray, np.ndarray, str]:
    """返回 (vlim, alim, jlim, 来源说明)。

    ★ 只认**位置**范围，速度/加速度按"1 秒走完全行程"的经验规则估算 ——
      并**明确回报是估算**。这一点很关键：把估算值当成厂家额定值，
      规划"通过"也毫无意义。
    """
    dof = int(getattr(model, "nq", 0))
    if dof <= 0:
        raise ValueError("模型没有自由度（nq = 0）")
    lower, upper = joint_position_bounds(model)
    travel = np.zeros(dof)
    for i in range(dof):
        low, high = float(lower[i]), float(upper[i])
        if np.isfinite(low) and np.isfinite(high) and high > low:
            travel[i] = float(high - low)
        if travel[i] <= 0:
            travel[i] = 2.0 * np.pi        # 没有限位声明 → 按一整圈算
    vlim = travel / 1.0                    # 1 秒走完全行程
    alim = 4.0 * vlim
    jlim = 20.0 * alim
    return vlim, alim, jlim, "估算（模型未声明速度/加速度限位，按「1 秒走完全行程」推算）"


# ---------------------------------------------------------------------------
# 插件
# ---------------------------------------------------------------------------
class TrajectoryPlanner:
    name = "轨迹规划"
    version = "0.1"

    def __init__(self, send: Callable[[Any], None], package_root: str = ""):
        self._send = send
        # 包根只用来决定"离线产物写哪儿"（输出/05_轨迹/），不参与算法
        self._package_root = package_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.model = None
        self.waypoints: list[list[float]] = []
        self.latest: PlanningResult | None = None
        self.plan_count = 0
        self._last_command = PlanningCommand()
        self.error = ""
        self.pending_record = False        # 由仿真循环消费（见 `on_command`）
        self._project_name = ""
        # 离线产物：规划成功就写一份，路径记在这里（界面显示的就是它）
        self.output_directory = ""
        # 执行态：轨迹存下来之后，由 `执行` 命令驱动
        self.executing = False
        self.execution_start = 0.0
        self.execution_progress = 0.0
        self._execution_start_sim: float | None = None
        self._last_sim_time: float | None = None
        self._simulation_running = False
        self._last_execution_publish = 0.0
        self._trajectory_time: np.ndarray | None = None
        self._trajectory_positions: np.ndarray | None = None
        self.execution_duration = 0.0
        # 上一次成功的规划：用于"换约束重规划"后的逐点对比。
        #   ★ 只有当**航点完全一致**时才对比 —— 换一批航点再比时长没有意义
        #     （路径都不同，快慢没有可比性）。
        self._previous_plan: dict | None = None

    # ---- 拿模型 ----
    # ★ 方法名必须是 `receive_model`、而且**不能**加 @messages.handler：
    #   模型生命周期通知会直接按名字调用这个方法（它不是消息派发），
    #   加了装饰器反而会要求严格类型标注并报错。
    def receive_model(self, event) -> None:
        """拿到真实模型（换模型时也会被再调一次）。"""
        model = getattr(event, "model", None)
        project_name = getattr(event, "project_name", "")
        if project_name:
            self._project_name = str(project_name)
        if model is not None:
            changed = model is not self.model
            self.model = model
            if changed:
                # A different model invalidates every model-shaped artifact:
                # waypoints, validation result, saved path and any armed or
                # running execution.  Re-assembling algorithms for the same
                # model object is not a model switch.
                self.waypoints = []
                self._invalidate_executable()
                self._previous_plan = None
                self.output_directory = ""
                self.error = ""
                self.latest = PlanningResult(
                    status="idle",
                    waypoint_count=0,
                    dof=int(getattr(model, "nq", 0) or 0),
                    timestamp=time.strftime("%H:%M:%S"),
                    notice="模型已切换，旧规划已清除",
                )
                try:
                    self._send(self.latest)
                except Exception:                                     # noqa: BLE001
                    pass

    def _invalidate_executable(self) -> None:
        """Invalidate the old executable trajectory without dropping the draft."""
        self.executing = False
        self.execution_progress = 0.0
        self.execution_duration = 0.0
        self.execution_start = 0.0
        self._execution_start_sim = None
        self._trajectory_time = None
        self._trajectory_positions = None

    def consume_record_request(self) -> bool:
        """One-shot handoff from the command handler to the simulation loop."""
        pending = bool(self.pending_record)
        self.pending_record = False
        return pending

    # ---- 记录当前姿态（由外壳调用：只有它拿得到 data）----
    def record_current_pose(self, qpos) -> tuple[int, str]:
        q = np.asarray(qpos, dtype=float).ravel()
        if q.size == 0 or not np.all(np.isfinite(q)):
            return len(self.waypoints), "姿势数据无效，未记录航点"
        q = [float(x) for x in q]
        if self.waypoints and max(abs(a - b) for a, b in zip(q, self.waypoints[-1])) < 1e-9:
            return (len(self.waypoints),
                    f"姿态未变化，已忽略（仍为第 {len(self.waypoints)} 个航点）")
        self._invalidate_executable()
        self.waypoints.append(q)
        return len(self.waypoints), f"已记录第 {len(self.waypoints)} 个航点"

    def record_waypoint(self, qpos) -> int:
        """Backward-compatible count-only entry point."""
        return self.record_current_pose(qpos)[0]

    def clear_waypoints(self) -> int:
        self.waypoints = []
        self._invalidate_executable()
        return 0

    # ---- 接命令 ----
    @messages.handler
    def on_command(self, command: PlanningCommand) -> bool:
        action = str(getattr(command, "action", ""))
        if action == "plan":
            self._last_command = command
            self.plan()
        elif action == "clear_waypoints":
            self.clear_waypoints()
            self.publish_waypoint_count("航点已清空")
        elif action == "load_waypoints":
            try:
                self.waypoints = _parse_waypoints(command.waypoints)
                self._invalidate_executable()
                self.publish_waypoint_count(f"已载入 {len(self.waypoints)} 个航点")
            except Exception as exc:                                     # noqa: BLE001
                print(f"⚠ 载入航点失败：{exc}", flush=True)
        elif action == "execute":
            if command.plan_id and (not self.latest or command.plan_id != self.latest.plan_id):
                if self.latest:
                    self._send(dataclasses.replace(self.latest, notice="规划结果已更换，请重新确认"))
                return False
            self.start_execution()
        elif action == "stop_execution":
            self.stop_execution("手动停止")
        elif action == "record_waypoint":
            # ★ 本插件拿不到 `data.qpos`（那是外壳的局部变量），所以这里只**挂个标记**，
            #   由仿真循环在下一圈消费。这样"记录当前姿态"这个动作仍然只有一条路径。
            self.pending_record = True
        return False

    def plan(self) -> None:
        """跑一次规划。**最后一次性构造结果**（dataclass 是 frozen 的，不能逐字段改）。"""
        import trajectory_planning

        command = self._last_command
        is_plan_action = str(getattr(command, "action", "plan")) == "plan"
        # Any new planning request makes the previous executable trajectory
        # stale immediately. A rejected input must never leave the old path
        # armed for execution.
        self._invalidate_executable()
        self.output_directory = ""
        try:
            self._send(PlanningResult(status="planning", timestamp=time.strftime("%H:%M:%S")))
        except Exception:                                             # noqa: BLE001
            pass

        # ★ 先攒成一个 dict，最后 `规划结果(**值)` 一次构造。
        #   原来我是 `结果.状态 = ...` 逐字段赋值，而 dataclass 写了 `frozen=True`
        #   → `FrozenInstanceError`。frozen 是有意的（消息不该被改），所以改的是写法。
        payload: dict[str, Any] = {"status": "idle", "timestamp": time.strftime("%H:%M:%S")}
        try:
            if self.model is None:
                raise RuntimeError("还没有加载模型")
            # ---- 笛卡尔航点 → 先逆解成关节航点 ----
            cartesian_input = list(getattr(command, "cartesian_waypoints", ()) or ())
            if cartesian_input and is_plan_action:
                import mujoco as _mj
                import inverse_kinematics as _inverse_kinematics
                _pts = []
                for item in cartesian_input:
                    # ★ 局部变量**不能叫 `值`** —— 外层那个 `值` 是本次结果 dict，
                    #   一旦被遮蔽，后面 `值["逆解"] = ...` 就变成 list["逆解"] → TypeError。
                    #   （实测踩过：插件被"出错隔离"停用，界面上只看到规划没结果。）
                    coordinates = item.get("xyz") if isinstance(item, dict) else item
                    _pts.append([float(x) for x in (coordinates or [])])
                # ★ 逆解要用**当前姿态**当第一个种子，所以得有一份 MjData
                _d = _mj.MjData(self.model)
                _mj.mj_forward(self.model, _d)
                _q, _residuals, ik_description = _inverse_kinematics.cartesian_to_joint(
                    self.model, _d, _pts, _mj)
                payload["inverse_kinematics"] = ik_description
                selected_waypoints = _q.tolist()
                is_plan_action = True
            elif is_plan_action and getattr(command, "waypoints", ()):
                selected_waypoints = _parse_waypoints(command.waypoints)
            else:
                selected_waypoints = self.waypoints
            if len(selected_waypoints) < 2:
                raise RuntimeError(f"至少要 2 个航点（现在 {len(selected_waypoints)} 个）")

            W = np.asarray(selected_waypoints, dtype=float)
            if W.ndim != 2 or W.shape[1] == 0:
                raise ValueError("航点必须是 (N, 关节数) 的数值表")
            if not np.all(np.isfinite(W)):
                raise ValueError("航点必须全部是有限数值")
            dof = int(W.shape[1])
            # 导入、手记、逆解共用这一份草稿：显式输入的航点立即成为后续
            # “重新规划”的输入，不会只对本次计算有效。
            self.waypoints = [[float(x) for x in row] for row in W]

            default_v, default_a, default_j, default_note = infer_limits_from_model(self.model)
            if default_v.size != dof:
                raise RuntimeError(
                    f"模型位置维度 {default_v.size} 与航点自由度 {dof} 不一致；"
                    "当前规划器只接受与 qpos 同维的关节航点")

            def pick_limit(values, label: str, default: np.ndarray) -> tuple[np.ndarray, bool]:
                raw = tuple(values or ())
                # 只有“没填”（空）才使用模型推算的默认值。填了但数量不对、
                # 不是有限数或非正数，都明确失败，不能悄悄回退。
                if not raw:
                    return default.copy(), False
                try:
                    array = np.asarray(raw, dtype=float).reshape(-1)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{label}限值必须是数值") from exc
                if array.size != dof:
                    raise ValueError(f"{label}限值需要 {dof} 个值（收到 {array.size} 个）")
                if not np.all(np.isfinite(array)) or np.any(array <= 0):
                    raise ValueError(f"{label}限值必须全是正有限数值")
                return array, True

            vlim, velocity_explicit = pick_limit(command.velocity_limits, "速度", default_v)
            alim, acceleration_explicit = pick_limit(command.acceleration_limits, "加速度", default_a)
            jlim, jerk_explicit = pick_limit(command.jerk_limits, "加加速度", default_j)
            explicit_flags = (velocity_explicit, acceleration_explicit, jerk_explicit)
            if all(explicit_flags):
                source = "显式"
            elif any(explicit_flags):
                labels = ("速度", "加速度", "加加速度")
                source = "；".join(
                    f"显式{label}" if explicit else f"{label}=模型推算（估算）"
                    for label, explicit in zip(labels, explicit_flags))
            else:
                source = default_note
            qmin, qmax = joint_position_bounds(self.model)
            payload["velocity_limits"] = tuple(float(x) for x in vlim)
            payload["acceleration_limits"] = tuple(float(x) for x in alim)
            payload["jerk_limits"] = tuple(float(x) for x in jlim)

            report = trajectory_planning.plan_trajectory(W, trajectory_planning.TrajectoryLimits(
                vlim=vlim, alim=alim, jlim=jlim, qmin=qmin, qmax=qmax),
                trajectory_planning.PlannerOptions(
                grid_size=int(getattr(command, "grid_size", 2000) or 2000),
                smoothing_iterations=int(getattr(command, "smoothing_iterations", 0) or 0),
                smoothing_factor=float(getattr(command, "smoothing_factor", 0.4) or 0.4),
                deviation_tolerance=float(getattr(command, "deviation_tolerance", 0.02) or 0.02),
            ))

            payload.update({
                "status": "completed" if report.success else "failed",
                "waypoint_count": int(report.waypoint_count),
                "dof": int(report.dof),
                "duration_s": float(report.duration_s),
                "path_length": float(report.path_length),
                "max_joint_velocity": float(report.max_joint_velocity),
                "max_joint_acceleration": float(report.max_joint_acceleration),
                "max_joint_jerk": float(report.max_joint_jerk),
                "velocity_margin": float(report.velocity_margin),
                "acceleration_margin": float(report.acceleration_margin),
                "jerk_margin": float(report.jerk_margin),
                "terminal_velocity": float(report.terminal_velocity),
                "smoothing_deviation": float(report.smoothing_deviation),
                "bottleneck_joint": int(report.bottleneck_joint),
                "bottleneck_type": str(report.bottleneck_type),
                "bottleneck_position": float(report.bottleneck_position),
                "optimal_lower_bound": float(report.optimal_lower_bound),
                "actual_to_lower_bound": float(report.actual_to_lower_bound),
                "limit_source": source,
                "inverse_kinematics": str(payload.get("inverse_kinematics", "")),
                "reason": str(report.reason),
            })

            # 包络曲线：全量 2000 点没必要发给界面，取 200 个点
            envelope = report.envelope
            if envelope is not None and len(envelope):
                envelope = np.asarray(envelope, dtype=float)
                indices = np.linspace(0, envelope.size - 1, min(200, envelope.size)).astype(int)
                payload["envelope"] = tuple(float(x) for x in envelope[indices] if np.isfinite(x))
                if report.s is not None:
                    payload["path_axis"] = tuple(float(x) for x in np.asarray(report.s)[indices])
                if report.sd is not None:
                    payload["speed_axis"] = tuple(float(x) for x in np.asarray(report.sd)[indices])
            if report.success:
                self.plan_count += 1
                # ---- 换约束重规划：与上一次同一批航点的结果对比 ----
                #   只在**航点一致**时比；否则"变快了"只是路径不同，没有意义。
                fingerprint = W.tobytes()
                same_path = (self._previous_plan is not None
                          and self._previous_plan["fingerprint"] == fingerprint
                          and self._previous_plan["waypoint_count"] == int(W.shape[0]))
                if same_path and report.sd is not None:
                    previous = self._previous_plan
                    indices = np.linspace(0, np.size(report.sd) - 1, 200).astype(int)
                    previous_speed_axis = np.asarray(previous["sd"], dtype=float)
                    previous_indices = np.linspace(0, np.size(previous_speed_axis) - 1, 200).astype(int)
                    # ★ 契约里 `对比` 是 **object**，所以直接给 dict。
                    #   我第一版写成了 `({...},)` —— 一个"含单个元素的元组"，
                    #   于是前端拿到的是数组，`对比.上次时长` 全是 undefined，
                    #   卡片上显示 "0.00 s → 0.00 s"。**结构对了内容才出得来**。
                    payload["comparison"] = {
                        "previous_duration": float(previous["duration_s"]),
                        "current_duration": float(report.duration_s),
                        "duration_change_percent": (
                            float(report.duration_s) / max(float(previous["duration_s"]), 1e-9) - 1.0
                        ) * 100.0,
                        "previous_max_velocity": float(previous["max_velocity"]),
                        "current_max_velocity": float(report.max_joint_velocity),
                        "previous_constraint": str(previous["constraint"]),
                        "current_constraint": str(source),
                        "previous_speed_axis": [float(x) for x in previous_speed_axis[previous_indices]],
                        "current_speed_axis": [float(x) for x in np.asarray(report.sd)[indices]],
                    }
                self._previous_plan = {
                    "fingerprint": fingerprint, "waypoint_count": int(W.shape[0]),
                    "duration_s": float(report.duration_s),
                    "max_velocity": float(report.max_joint_velocity),
                    "constraint": str(source), "sd": np.asarray(report.sd, dtype=float),
                }
                # The project identity comes from this running instance's model
                # lifecycle event, never from the shared last_project setting.
                self.output_directory = _save_trajectory(
                    report, self._package_root, self._project_name or "未命名")
                # 执行用的时间序列（与 CSV 同源，不另存一份"执行用"数据）
                self._trajectory_time = np.asarray(report.t, dtype=float)
                self._trajectory_positions = np.asarray(report.q, dtype=float)
                payload["plan_id"] = uuid.uuid4().hex
                payload["output_path"] = self.output_directory or ""
        except Exception as exc:                                         # noqa: BLE001
            payload["status"] = "failed"
            payload["reason"] = f"{type(exc).__name__}: {exc}"
            self.error = str(payload["reason"])
            # Belt and braces for the early-return paths: no half-validated or
            # previous trajectory may remain executable after a failed plan.
            self._invalidate_executable()
            self.output_directory = ""
            if "waypoint_count" not in payload:
                payload["waypoint_count"] = len(self.waypoints)

        result = PlanningResult(**payload)
        self.latest = result
        try:
            self._send(result)
        except Exception as exc:                                         # noqa: BLE001
            print(f"⚠ 规划结果发送失败：{type(exc).__name__}: {exc}", flush=True)

    # ------------------------------------------------------------------
    # 执行：把轨迹当成"会动的目标"喂给现成的跟踪控制器
    # ------------------------------------------------------------------
    def start_execution(self) -> None:
        """开始按轨迹走。

        ★ 为什么不在这里直接写 `data.ctrl`：
          规格要求"由一个**独立的跟踪控制器**在仿真里忠实执行"。
          本项目里那个控制器**已经存在**（`算法库/通用/关节pd控制.py`），
          它的职责就是"跟一个目标走"。我们只要每步把"此刻该在哪"发过去，
          跟踪质量（超调、稳态误差）就由它负责 —— 这是**真实的解耦**，
          而不是在规划器里塞一段 PID 假装有控制器。
        ★ 走的还是 `面板目标消息` 这条既有通道（和界面滑杆同一条），
          所以不需要给规划器开特例通道。
        """
        if self._trajectory_time is None or self._trajectory_positions is None:
            print("⚠ 执行失败：还没有成功规划过（先点「规划」）", flush=True)
            return
        self.executing = True
        # The simulation clock is the only clock that advances the trajectory.
        # Anchor on the last simulation time we actually saw; if there is none
        # yet, the first StepEvent establishes it. While paused, data.time does
        # not change, so waiting can never consume trajectory time.
        self._execution_start_sim = self._last_sim_time
        self.execution_start = float(self._last_sim_time or 0.0)
        self.execution_progress = 0.0
        self.execution_duration = float(self._trajectory_time[-1])
        self._last_execution_publish = 0.0
        self._publish_execution("ready")
        print(f"▶ 开始执行轨迹：{self.execution_duration:.2f} 秒、"
              f"{self._trajectory_positions.shape[1]} 轴", flush=True)

    def stop_execution(self, reason: str = "") -> None:
        if not self.executing:
            return
        self.executing = False
        self._execution_start_sim = None
        print(f"⏹ 轨迹执行结束：{reason}（进度 {self.execution_progress * 100:.0f}%）", flush=True)
        self._publish_execution("completed" if self.execution_progress >= 0.999 else "interrupted")

    def cancel_execution(self, reason: str = "已取消") -> None:
        """Cancel a queued/running trajectory without discarding the plan.

        Reset and model switches call this so a task waiting for Run never
        resumes on its own after the scene has changed.
        """
        if not self.executing:
            return
        self.executing = False
        self._execution_start_sim = None
        print(f"⏹ 轨迹执行已取消：{reason}", flush=True)
        self._publish_execution("idle")

    def note_simulation_running(self, running: bool) -> None:
        """Reflect pause/resume in the execution status (time still comes from sim)."""
        self._simulation_running = bool(running)
        if not self.executing:
            return
        if not running:
            self._publish_execution("ready")
        elif self._execution_start_sim is not None:
            self._publish_execution("running")

    @messages.handler
    def on_step(self, event: messages.StepEvent) -> bool:
        """每一步把"当前时刻该在的目标"发给跟踪控制器。"""
        try:
            sim_time = float(event.data.time)
        except Exception:                                             # noqa: BLE001
            sim_time = self._last_sim_time
        previous_sim_time = self._last_sim_time
        if sim_time is not None:
            self._last_sim_time = sim_time
        if not self.executing or self._trajectory_time is None:
            return False
        try:
            fresh_origin = self._execution_start_sim is None
            if fresh_origin:
                # First StepEvent of this armed run: establish the origin. The
                # target is still the first sample, never a later one.
                self._execution_start_sim = float(sim_time if sim_time is not None else 0.0)
                self.execution_start = self._execution_start_sim
            elapsed = max(0.0, float(sim_time if sim_time is not None else 0.0)
                          - float(self._execution_start_sim))
            if (not fresh_origin and elapsed <= 0.0 and self.execution_progress <= 0.0):
                return False
            if (not fresh_origin and previous_sim_time is not None
                    and float(sim_time or 0.0) <= float(previous_sim_time) + 1e-12
                    and self.execution_progress > 0.0
                    and self.latest is not None
                    and self.latest.execution_status == "running"):
                # StepControl is not advancing time: the simulation is paused
                # (even if the host has not called note_simulation_running yet).
                self._publish_execution("ready")
                return False
            if elapsed >= self.execution_duration:
                # 最后一帧保持在终点，让控制器收敛，而不是"到点就撒手"
                self.execution_progress = 1.0
                target = self._trajectory_positions[-1]
            else:
                self.execution_progress = elapsed / max(self.execution_duration, 1e-9)
                target = np.array([np.interp(elapsed, self._trajectory_time, self._trajectory_positions[:, i])
                                for i in range(self._trajectory_positions.shape[1])])
            from ui_bridge import PanelTargetMessage
            self._send(PanelTargetMessage(ctrl_target=target))
            # Wall time is only used to throttle UI updates; the motion and the
            # hold time are both measured with the simulation clock above.
            now = time.time()
            if (now >= self._last_execution_publish
                    or (self.latest is not None and self.latest.execution_status == "ready")):
                self._last_execution_publish = now + 0.5
                self._publish_execution("running")
            if elapsed >= self.execution_duration + 1.0:      # 到点后再多喂 1 秒让控制器收住
                self.stop_execution("到达终点")
        except Exception as exc:                                     # noqa: BLE001
            self.stop_execution(f"出错 {type(exc).__name__}: {exc}")
        return False

    def _publish_execution(self, status: str) -> None:
        """把执行状态发出去（复用最近一次规划结果的其余字段）。"""
        if self.latest is None:
            return
        try:
            updated = dataclasses.replace(
                self.latest, execution_status=status,
                execution_progress=float(self.execution_progress))
            self.latest = updated
            self._send(updated)
        except Exception:                                             # noqa: BLE001
            pass

    def publish_waypoint_count(self, notice: str = "") -> None:
        """航点变化时让界面知道（用户想知道"记了几个点"）。"""
        try:
            result = PlanningResult(
                status="idle",
                waypoint_count=len(self.waypoints),
                dof=int(getattr(self.model, "nq", 0) or 0),
                timestamp=time.strftime("%H:%M:%S"),
                notice=notice,
            )
            self.latest = result
            self._send(result)
        except Exception:                                             # noqa: BLE001
            pass


__all__ = ["PlanningCommand", "PlanningResult", "TrajectoryPlanner"]
