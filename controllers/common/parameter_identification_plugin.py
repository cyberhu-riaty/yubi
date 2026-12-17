"""
parameter_identification_plugin.py —— D3 的界面后端（仿真侧）

它把已验证的 `参数辨识.py` 接到界面上：
    ① 激励采样：在当前模型上做一段闭环激励，记录 q/v/τ（用于辨识）
    ② 辨识：后台线程跑 Gauss-Newton，不阻塞实时仿真
    ③ 用新参数验证：把辨识结果写进模型并重编译，和"贡献"对照

为什么辨识要放后台线程：
    一次辨识约 1 秒、上百次模型前向。如果塞进 每步控制() 里跑，
    仿真会卡住 1 秒（界面看起来像死了）。所以开线程，用状态消息把进度发回界面。

★ 验证指标的诚实说明（这条很重要，免得误判）：
    我们只能拿"**贡献模型的响应**"当参考，而不是真机。
    所以验证只能说明"辨识结果比原始标称值更贴近这段数据"，**不能**说明"找到了真值"。
    真正证明算法能找到真值的证据，是 `验证参数辨识.py` 那个离线闭环实验
    （造已知真值 → 辨识 → 误差 1.47%）。
"""
from __future__ import annotations

import json
import math
import os
import sys
import threading
import time

import numpy as np

from official_api import messages

# ★ 本文件在 `算法库/通用/` 下，但它要 import 外壳侧的 `参数辨识`、`辨识桥`、`项目`
#   —— 那三个在 `runtime/` 里。所以先保证 `runtime/` 在 sys.path 上。
#   （外壳通过 `装配器` 装配时也会加，但本文件被单独 import 时同样要能跑，
#     所以这一道自己带 —— 不能依赖调用方帮忙铺路。）
import os as _os
import sys as _sys
_runtime_directory = _os.path.normpath(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)),
                                           "..", "..", "runtime"))
if _os.path.isdir(_runtime_directory) and _runtime_directory not in _sys.path:
    _sys.path.insert(0, _runtime_directory)

from parameter_identification import (                                      # noqa: E402
    IdentificationCancelled as IdentificationCancelled,
    ParameterDefinition as ParameterDefinition,
    collect_data as collect_data,
    identify as identify,
)
from identification_bridge import (                                         # noqa: E402
    IdentificationCommand as IdentificationCommand,
    IdentificationState as IdentificationState,
)

# ★ 模型目录不在这里数 `dirname` 的层数：本文件原来在 `算法库/通用/` 下，
#   方案 C 搬到 `算法库/通用/` 之后层数变了，数层数的写法会**静默**指到别的目录
#   （读不到参数表 → 所有模型都显示"不支持辨识"，很难查）。
#   统一从 `project_registry.py` 取，路径只有一处定义。
import project_registry                                                    # noqa: E402
_model_directory = project_registry.MODEL_DIRECTORY
_parameter_table_path = os.path.join(_model_directory, "辨识参数表.json")


def read_parameter_table() -> dict:
    """读 `模型/辨识参数表.json`（每个模型可辨识哪些连杆）。读不到就返回空表。"""
    try:
        with open(_parameter_table_path, encoding="utf-8") as f:
            data = json.load(f)
        return data.get("模型", {}) if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:                                        # noqa: BLE001
        print(f'⚠ 辨识参数表读取失败：{type(exc).__name__}: {exc}')
        return {}


def lookup_parameters(model_path: str) -> tuple[list[tuple] | None, str]:
    """按模型路径查可辨识参数。返回 (参数列表, 说明)；查不到返回 (None, 原因)。

    ★ 为什么要按模型查（而不是像以前那样写死）：
      UR 系列的连杆叫 forearm_link / upper_arm_link / wrist_1_link，
      而 Panda 是 link4、iiwa 是 link2、xArm7 是 link1 —— 名字完全不同。
      以前写死 UR5e 的名字，换成别的机械臂后点"辨识"只会得到一堆无效结果，
      用户看不出来为什么。现在按模型查表，表里没有的模型就**明说"不支持"**。
    """
    if not model_path:
        return None, "还不知道模型路径"
    table = read_parameter_table()
    if not table:
        return None, "找不到 模型/辨识参数表.json"
    normalized = os.path.normpath(model_path).replace("\\", "/")
    parts = normalized.split("/")
    relative_key = "/".join(parts[-2:]) if len(parts) >= 2 else normalized
    filename = parts[-1]
    for key, entry in table.items():
        if key == relative_key or os.path.basename(key) == filename:
            parameters = [(p["名称"], (p["连杆"], p["字段"]), float(p["初值"]),
                     (float(p["下界"]), float(p["上界"])))
                    for p in entry.get("参数", [])]
            if parameters:
                return parameters, str(entry.get("显示名", key))
    return None, f'模型库里没有「{filename}」的辨识参数配置'


class ParameterIdentificationPlugin:
    """仿真侧插件：接收界面命令，执行辨识，回传状态。

    ★ 可辨识参数**按模型查表**（`模型/辨识参数表.json`），不再写死 UR5e 的连杆名。
      表里没有的模型会明确显示"不支持"，而不是假装跑一遍。
    """

    name = "参数辨识"
    version = "1.1"
    english_name = "System identification"
    # 不写 ctrl[:]（不抢方向盘）→ 不会和别的算法互相覆盖
    takes_control = False
    description = "在界面上做闭环激励采样 → 后台辨识惯性参数 → 用新参数验证轨迹拟合。"
    author = "数字样机"

    def __init__(self, model_path: str = ""):
        self.model_path = model_path
        self.state = "空闲"          # 空闲 / 采样中 / 辨识中 / 不支持
        self.progress = ""
        self.result_rows: list[tuple] = []      # [(名称, 标称, 估计值, 误差%)]
        self.fit = {}                     # {"标称": …, "辨识后": …}
        self.sample_count = 0
        self.elapsed_time = 0.0
        self.log: list[str] = []
        self._thread = None
        self._lock = threading.RLock()
        self._job_id = 0
        self._model_generation = 0
        self._cancel_event: threading.Event | None = None
        self._data = None
        self._nominal_values = {}
        self._model = None
        self.identifiable_parameters: list[tuple] = []      # 当前模型的可辨识参数（由 _刷新参数表 填）
        self.supported = False
        self.unsupported_reason = ""
        self._refresh_parameters()

    # ------------------------------------------------------------------
    def _refresh_parameters(self) -> None:
        """按当前 模型路径 换一张可辨识参数表。"""
        parameters, description = lookup_parameters(self.model_path)
        if parameters is None:
            self.supported = False
            self.identifiable_parameters = []
            self.unsupported_reason = description
            self.state = "不支持"
            self.progress = description
        else:
            self.supported = True
            self.identifiable_parameters = parameters
            self.unsupported_reason = ""
            if self.state == "不支持":
                self.state = "空闲"
                self.progress = ""

    def receive_model(self, event) -> None:
        self._model = getattr(event, "model", None)
        if not self.model_path:
            self.model_path = getattr(event, "路径", "") or self.model_path
            self._refresh_parameters()

    def bind_model_path(self, path: str) -> "ParameterIdentificationPlugin":
        self.model_path = path
        self._refresh_parameters()
        return self

    def model_changed(self, path: str, model, data) -> None:
        """外壳在换模型后调用：清掉跟旧模型绑定的采样数据与结果。"""
        with self._lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            # An old worker must not write a late result into the new model.
            self._model_generation += 1
            self._job_id += 1
            self._thread = None
            self.model_path = path
            self._data = None
            self._nominal_values = {}
            self._model = model
            self.result_rows = []
            self.fit = {}
            self.sample_count = 0
            self.elapsed_time = 0.0
            self.state = "空闲"
            self.progress = ""
            self._refresh_parameters()
            if self.supported:
                self._append_log(f'模型已切换为 {os.path.basename(path)}（可辨识 '
                         f'{len(self.identifiable_parameters)} 个连杆质量）')
            else:
                self._append_log(f'⚠ 模型已切换为 {os.path.basename(path)}，但{self.unsupported_reason}')

    # ------------------------------------------------------------------
    @messages.handler
    def receive_command(self, command: IdentificationCommand) -> bool:
        action = str(getattr(command, "action", "空闲") or "").strip().lower()
        if action in ("开始", "start", "采样", "辨识"):
            self._start_job(float(getattr(command, "duration", 1.0)))
        elif action in ("停止", "stop", "取消", "cancel"):
            self.cancel_job()
        return False

    # ------------------------------------------------------------------
    def _append_log(self, line: str) -> None:
        with self._lock:
            self.log.append(line)
            if len(self.log) > 12:
                self.log = self.log[-12:]
        print(f'  [辨识] {line}', flush=True)

    def _job_current(self, job_id: int, generation: int) -> bool:
        return self._job_id == job_id and self._model_generation == generation

    def _start_job(self, duration: float) -> None:
        """One command starts the complete sample -> identify sequence."""
        try:
            duration = float(duration)
        except (TypeError, ValueError):
            duration = 0.0
        with self._lock:
            if self.state in ("采样中", "辨识中"):
                return
            if not math.isfinite(duration) or duration < 0.1 or duration > 3600.0:
                self.state = "出错"
                self.progress = "任务未开始：采样时长必须在 0.1–3600 秒之间"
                self._append_log("✗ " + self.progress)
                return
            if not self.model_path:
                self.state = "不支持"
                self.progress = "未启用：当前模型路径未知"
                self._append_log("✗ " + self.progress)
                return
            if not self.supported:
                self.state = "不支持"
                self.progress = self.unsupported_reason or "当前模型不支持参数辨识"
                self._append_log(f'✗ 当前模型不支持参数辨识：{self.unsupported_reason}')
                return
            self._job_id += 1
            job_id = self._job_id
            generation = self._model_generation
            cancel_event = threading.Event()
            self._cancel_event = cancel_event
            self._data = None
            self._nominal_values = {}
            self.result_rows = []
            self.fit = {}
            self.sample_count = 0
            self.elapsed_time = 0.0
            self.log = []
            self.state = "采样中"
            self.progress = f'任务 #{job_id} · 采样 0.0/{duration:.1f} s'
            self._append_log(f'任务 #{job_id} 开始：先采样 {duration:.1f} s，再辨识')
            worker = threading.Thread(target=self._run_job, args=(job_id, duration, generation),
                                      daemon=True, name=f"system-identification-{job_id}")
            self._thread = worker
            worker.start()

    def cancel_job(self) -> None:
        with self._lock:
            if self.state not in ("采样中", "辨识中"):
                return
            old_job = self._job_id
            if self._cancel_event is not None:
                self._cancel_event.set()
            # Invalidate callbacks and late commits from the old worker.
            self._job_id += 1
            self._thread = None
            self.state = "已取消"
            self.progress = f"已取消任务 #{old_job}"
            self._append_log(f"⏹ 任务 #{old_job} 已取消")

    def _run_job(self, job_id: int, duration: float, generation: int) -> None:
        try:
            cancel_event = self._cancel_event

            def sample_progress(done: int, total: int, sim_time: float) -> None:
                with self._lock:
                    if not self._job_current(job_id, generation):
                        return
                    self.progress = (f"任务 #{job_id} · 采样 "
                                     f"{min(duration, float(sim_time)):.1f}/{duration:.1f} s")

            data = collect_data(self.model_path, duration=duration,
                                progress_callback=sample_progress, cancel_event=cancel_event)
            with self._lock:
                if not self._job_current(job_id, generation):
                    return
                self._data = data
                self.sample_count = int(getattr(data, "step_count", 0))
                self.state = "辨识中"
                self.progress = f"任务 #{job_id} · 拟合中…"
            self._append_log(f'✓ 采到 {self.sample_count} 步，开始拟合')

            nominal = {name: initial for name, _, initial, _ in self.identifiable_parameters}
            nominal_fit = self._fit_residual(nominal, data)
            with self._lock:
                if not self._job_current(job_id, generation):
                    return
                self._nominal_values = nominal
                self.fit = {"标称": float(nominal_fit)}
            self._append_log(f"  标称参数下的拟合残差 {nominal_fit:.6f}")

            parameters = [ParameterDefinition(name, target, initial, bounds[0], bounds[1])
                          for name, target, initial, bounds in self.identifiable_parameters]

            def identify_progress(iteration: int, maximum: int) -> None:
                with self._lock:
                    if self._job_current(job_id, generation):
                        self.progress = f"任务 #{job_id} · 拟合 {iteration}/{maximum}"

            def identify_log(line: str) -> None:
                if self._job_current(job_id, generation):
                    self._append_log(str(line).strip())

            result = identify(data, parameters, stride=5, print_result=identify_log,
                              progress_callback=identify_progress, cancel_event=cancel_event)
            estimates = {name: float(v) for (name, _, _, _), v in
                         zip(self.identifiable_parameters, result.estimates)}
            rows = []
            for name, _, initial, _ in self.identifiable_parameters:
                estimate = estimates[name]
                error = abs(estimate - initial) / max(abs(initial), 1e-9) * 100
                rows.append((name, initial, estimate, error))
            fitted = self._fit_residual(estimates, data)
            with self._lock:
                if not self._job_current(job_id, generation):
                    return
                self.elapsed_time = float(result.elapsed_time)
                self.result_rows = rows
                self.fit["辨识后"] = float(fitted)
                self.state = "完成"
                self.progress = f"任务 #{job_id} 完成：{len(rows)} 个参数，{self.sample_count} 步"
                improvement = (self.fit.get("标称", 0) / max(self.fit.get("辨识后", 1e-12), 1e-12))
                self._append_log(f'✓ 任务 #{job_id} 辨识完成：耗时 {self.elapsed_time:.1f}s')
                self._append_log(f"  拟合残差 {self.fit.get('标称', float('nan')):.6f} → "
                                 f"{self.fit.get('辨识后', float('nan')):.6f}（改善 {improvement:.1f}×）")
        except IdentificationCancelled:
            with self._lock:
                if self._job_current(job_id, generation):
                    self.state = "已取消"
                    self.progress = f"已取消任务 #{job_id}"
        except Exception as exc:                                     # noqa: BLE001
            with self._lock:
                if self._job_current(job_id, generation):
                    self.state = "出错"
                    self.progress = f"任务 #{job_id} 失败：{type(exc).__name__}: {exc}"
            self._append_log(f'✗ 任务 #{job_id} 失败：{type(exc).__name__}: {exc}')

    def _fit_residual(self, values: dict, data=None) -> float:
        """给定参数，用记录的 τ 做一步预测，返回残差范数（越小越贴合数据）。"""
        data = data if data is not None else self._data
        if data is None:
            return float("inf")
        parameters = [ParameterDefinition(name, target, values.get(name, initial), bounds[0], bounds[1])
                  for name, target, initial, bounds in self.identifiable_parameters]
        try:
            model = _make_model(self.model_path, parameters)
        except Exception:                                            # noqa: BLE001
            return float("inf")
        import mujoco
        d = mujoco.MjData(model)
        indices = np.arange(1, len(data.time), 5)
        squared_error = 0.0
        for k in indices:
            d.qpos[:] = data.qpos[k - 1]
            d.qvel[:] = data.qvel[k - 1]
            mujoco.mj_forward(model, d)
            d.ctrl[:] = data.ctrl[k]
            mujoco.mj_step(model, d)
            squared_error += float(np.sum((d.qpos - data.qpos[k]) ** 2))
        return float(np.sqrt(squared_error / max(len(indices), 1)))

    # ------------------------------------------------------------------
    def metrics(self) -> dict:
        return {"已采样步数": float(self.sample_count)}

    def status(self) -> dict:
        return {"状态": self.state, "采样": self.sample_count,
                "拟合改善": (f"{self.fit.get('标称', 0) / max(self.fit.get('辨识后', 1), 1e-12):.1f}×"
                            if "辨识后" in self.fit else "—")}

    def state_message(self) -> IdentificationState:
        """打包给界面的状态。"""
        with self._lock:
            return IdentificationState(state=self.state, progress=self.progress, sample_count=self.sample_count,
                            results=list(self.result_rows), fit=dict(self.fit),
                            elapsed_time=self.elapsed_time, log=list(self.log[-8:]))


def _make_model(model_path: str, parameters: list[ParameterDefinition]):
    """按参数造模型（复用 参数辨识 里的边界夹取与写入逻辑）。"""
    import mujoco
    from parameter_identification import write_parameter as _write_parameter
    spec = mujoco.MjSpec.from_file(model_path)
    for p in parameters:
        _write_parameter(spec, p.target, float(np.clip(p.initial, p.lower, p.upper)))
    return spec.compile()


plugin_class = ParameterIdentificationPlugin
