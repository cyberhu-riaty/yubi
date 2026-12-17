"""
部署桥.py —— 「部署」：把当前项目导出成一个**能带走的包**（P4 · Deploy）

★ 先说清楚这一步**不做什么**（否则它就是本项目最容易变成骗人的一格）：

    **不做真机连接。** 软件有设备抽象、安全层和模拟后端，但没有 UDP/串口/CAN
    协议后端，也没有物理急停。所以部署页的设备控制台永远标明"模拟后端"，
    遥测数字来自真实帧时间戳与后端统计 —— 但那条链路不是你的机器人。

那它做什么：**导出一个可带走的包**。真机部署的第一步永远是"把东西交给别人/搬到另一台机器"，
而这一步是可以做实的、也能验证：

    <项目名>_<时间戳>/
      项目.json          —— 模型路径/算法清单/参数，原样
      算法/<插件>.py     —— 当前项目用到的算法**源码**（不是名字引用）
      模型清单.md        —— 模型文件的路径/大小/sha256（**不复制模型本体**：动辄几十 MB）
      从这里开始.md      —— 这个包是什么、缺什么、下一步要接什么

为什么模型不打包：
    `模型/` 下单个资产解包后可达 30 MB+，塞进部署包会让它难以传输；
    而真机侧需要的是**同一个模型文件**，复制一份不如给出**校验和**——
    对方按 sha256 核对，能确认拿到的就是这一份。

★ 为什么"从这里开始.md"是必需项而不是可选：
    一个只有文件的压缩包，接手的人不知道哪一步该做什么，也不知道**什么没有**。
    把"只有模拟后端"写在第一屏，比让他在真机上试半天才发现要强得多。
"""
from __future__ import annotations

import dataclasses
from wire_compatibility import legacy_wire
import copy
import hashlib
import json
import os
import shutil
import tempfile
import time
import uuid
from typing import Any, Callable

from official_api import messages          # 全部走适配层，见 runtime/official_api.py


# ---------------------------------------------------------------------------
# 界面 → 仿真侧
# ---------------------------------------------------------------------------
@legacy_wire('部署命令', {'action': '动作'})
@dataclasses.dataclass(frozen=True)
class DeploymentCommand(messages.Snapshot):
    action: str = "导出"           # 目前只认"导出"


# ---------------------------------------------------------------------------
# 仿真侧 → 界面
# ---------------------------------------------------------------------------
@legacy_wire('部署状态', {'state': '状态', 'directory': '目录', 'file_count': '文件数', 'bytes': '字节', 'time': '时间', 'manifest': '清单', 'description': '说明', 'errors': '出错'})
@dataclasses.dataclass(frozen=True)
class DeploymentState(messages.Snapshot):
    state: str = "空闲"           # 空闲 / 导出中 / ✓ 完成 / ✗ 失败
    directory: str = ""
    file_count: int = 0
    bytes: int = 0
    time: str = ""
    # 每项：{文件, 说明, 字节}
    manifest: tuple = ()
    description: str = ""
    errors: str = ""
    # Everything below comes from the generated package itself, never from the
    # mutable workbench snapshot currently on screen.
    project: str = ""
    model: str = ""
    model_display_name: str = ""
    algorithms: tuple = ()
    model_sha256: str = ""
    revision: str = ""
    export_mode: str = ""


def _sha256(path: str) -> str:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return "（读不到）"


def _deployment_directory(package_root: str) -> str:
    return os.path.join(package_root, "输出", "部署")


def _safe_component(text: str, fallback: str = "未命名") -> str:
    return "".join(c for c in (text or fallback) if c not in '/\\:*?"<>|').strip() or fallback


def _context_revision(context: dict) -> str:
    payload = {
        "project": context.get("project") or "",
        "model_path": context.get("model_path") or "",
        "model_display_name": context.get("model_display_name") or "",
        "algorithms": [str(x) for x in (context.get("algorithms") or [])],
        "parameters": context.get("parameters") or {},
        "saved_project": context.get("saved_project") or {},
        "saved": bool(context.get("saved")),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _document_for_context(context: dict, export_mode: str):
    import project_registry as _project

    project_name = str(context.get("project") or "").strip()
    saved = context.get("saved_project")
    if export_mode == "saved":
        if not isinstance(saved, dict) or not saved:
            raise ValueError("当前项目还没有可导出的已保存版本")
        document = copy.deepcopy(saved)
    else:
        document = copy.deepcopy(saved if isinstance(saved, dict) else {})
        if not project_name:
            raise ValueError("运行实例没有项目名称")
        document["project"] = project_name
        document["model"] = str(context.get("model_path") or document.get("model") or "")
        document["algorithms"] = [{"plugin": str(x)} for x in (context.get("algorithms") or [])
                                  if str(x).strip()]
        document["parameters"] = copy.deepcopy(context.get("parameters") or {})
    if not isinstance(document, dict) or not document:
        raise ValueError("没有可导出的项目配置")
    if not str(document.get("project") or "").strip():
        document["project"] = project_name
    if not str(document.get("project") or "").strip():
        raise ValueError("项目配置缺少 project 字段")
    return document


def export_document(package_root: str, project_name: str, document: dict,
                    *, model_path: str = "", model_display_name: str = "",
                    export_mode: str = "saved", guard: Callable[[], None] | None = None) -> dict:
    """原子发布一个来自**明确配置文档**的部署包。

    返回的摘要字段与生成的文件一一对应；调用方不需要、也不允许再用界面当前
    显示的项目或磁盘上的 last_project 覆盖它。
    """
    import project_registry as _project

    config = copy.deepcopy(document)
    if not isinstance(config, dict) or not config:
        raise ValueError("没有可导出的项目配置")
    config_project = str(config.get("project") or project_name or "未命名")
    config["project"] = config_project
    relative_model_path = str(config.get("model") or model_path or "")
    absolute_model_path = _project.absolute_path(relative_model_path) if relative_model_path else ""
    if not absolute_model_path or not os.path.isfile(absolute_model_path):
        raise FileNotFoundError(f"模型文件不存在：{relative_model_path or model_path}")
    model_sha256 = _sha256(absolute_model_path)
    display_name = str(model_display_name or "").strip() or _project.display_model_name(absolute_model_path)

    entries = _project.parse_algorithms(config)
    config["algorithms"] = [{"plugin": str(item.get("plugin") or "")} for item in entries]
    algorithms = tuple(str(item.get("plugin") or "") for item in entries)

    timestamp = time.strftime("%Y%m%d_%H%M%S") + f"_{time.time_ns() % 1_000_000_000:09d}"
    parent = _deployment_directory(package_root)
    os.makedirs(parent, exist_ok=True)
    safe_name = _safe_component(config_project)
    temporary = tempfile.mkdtemp(prefix=f".{safe_name}_{timestamp}_", dir=parent)
    manifest: list[dict] = []
    target = ""
    try:
        algorithm_directory = os.path.join(temporary, "算法")
        os.makedirs(algorithm_directory, exist_ok=True)

        def record(file: str, description: str) -> int:
            path = os.path.join(temporary, file)
            size = os.path.getsize(path) if os.path.exists(path) else 0
            manifest.append({"文件": file, "说明": description, "字节": size})
            return size

        with open(os.path.join(temporary, "项目.json"), "w", encoding="utf-8") as handle:
            json.dump(config, handle, ensure_ascii=False, indent=2)
        record("项目.json", "模型路径 / 算法清单 / 参数")

        # Real controller sources, in exactly the order recorded in 项目.json.
        for entry, name in zip(entries, algorithms):
            source = _project.algorithm_file(entry)
            if not source or not os.path.isfile(source):
                raise FileNotFoundError(f"算法源码缺失：{name}")
            shutil.copyfile(source, os.path.join(algorithm_directory, f"{_safe_component(name)}.py"))
            record(f"算法/{_safe_component(name)}.py", f"算法源码（{name}）")

        lines = ["| 文件 | 大小 | sha256 |", "|---|---|---|"]
        lines.append(f'| `{os.path.basename(absolute_model_path)}`（入口模型） | '
                     f'{os.path.getsize(absolute_model_path) / 1024:.0f} KB | `{model_sha256}` |')
        lines.append("")
        lines.append(f'相对路径：`{relative_model_path}`  ')
        lines.append(f'绝对路径（生成时）：`{absolute_model_path}`  ')
        lines.append("")
        lines.append("> **模型本体没有复制**：单套资产解包后可达 30 MB+，塞进包里不便传输。")
        lines.append("> 请把上表里那个模型文件一并带到真机侧，并用 sha256 核对。")
        with open(os.path.join(temporary, "模型清单.md"), "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        record("模型清单.md", "模型文件的路径 / 大小 / sha256")

        parameters = config.get("parameters") or {}
        algorithm_lines = "\n".join(f"- `{name}`" for name in algorithms) or "- （这个项目没挂算法）"
        parameter_lines = ("\n".join(f'- `{plugin_id}`：{len(values or {})} 个参数'
                            for plugin_id, values in parameters.items())
                           if isinstance(parameters, dict) and parameters else "- （没有存过参数）")
        description = (
            f"# {config_project} —— 部署包\n\n生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            "生成工具：驭臂（小软件）\n\n"
            f"导出配置：{'已保存版本' if export_mode == 'saved' else '当前生效配置'}\n\n"
            "## 这个包里有什么\n\n| 文件 | 内容 |\n|---|---|\n"
            "| `项目.json` | 模型路径、算法清单、参数（与摘要指向同一份配置） |\n"
            "| `算法/*.py` | 当前项目用到的算法**源码**（可直接读、可改） |\n"
            "| `模型清单.md` | 模型文件的路径 / 大小 / sha256 |\n\n"
            f"算法：\n{algorithm_lines}\n\n参数：\n{parameter_lines}\n\n"
            "## ⚠️ 这个包里**没有**什么\n\n"
            "- **没有真机协议后端**。软件有设备抽象、安全层与模拟后端，但没有 UDP/串口/CAN\n"
            "  实现，也没有物理急停。所以它不会连你的机器人，也不会替你下发指令。\n"
            "- **没有模型本体**（见 `模型清单.md` 的说明）。\n\n"
            "## 下一步要接什么\n\n"
            "1. 把 `模型清单.md` 里那个模型文件一起带到真机侧，用 sha256 核对；\n"
            "2. 读 `算法/*.py` —— 里面是控制律本体（`每步控制()` 每步算一次 `data.ctrl`）；\n"
            "3. 参照 `runtime/设备/契约.py` 实现一个协议后端：读真机状态 → 填状态帧 →\n"
            "   走安全层的限幅与看门狗 → 把 `ctrl` 下发；\n"
            "4. 真机必须另做硬件看门狗与独立的物理急停回路，不能只依赖软件。\n\n"
            "> 之所以把这段写在第一屏：一个只有文件的包，接手的人不知道**什么没有**，\n"
            "> 会先在真机上试半天才发现缺协议后端。\n"
        )
        with open(os.path.join(temporary, "从这里开始.md"), "w", encoding="utf-8") as handle:
            handle.write(description)
        record("从这里开始.md", "这个包是什么 / 缺什么 / 下一步接什么")

        # The revision is computed from the actual generated bytes, not from a
        # pre-export UI snapshot. Any later mismatch is therefore objective.
        revision_rows = [[item["文件"], _sha256(os.path.join(temporary, item["文件"]))]
                         for item in manifest]
        revision = hashlib.sha256(json.dumps(revision_rows, ensure_ascii=False,
                                             separators=(",", ":")).encode("utf-8")).hexdigest()
        if guard is not None:
            guard()
        target = os.path.join(
            parent, f"{safe_name}_{timestamp}_{uuid.uuid4().hex[:8]}")
        if os.path.exists(target):
            target = os.path.join(parent, f"{safe_name}_{timestamp}_{uuid.uuid4().hex}")
        os.rename(temporary, target)
        return {
            "目录": target, "文件数": len(manifest), "字节": sum(x["字节"] for x in manifest),
            "清单": manifest, "project": config_project,
            "model": str(config.get("model") or relative_model_path),
            "model_display_name": display_name, "algorithms": algorithms,
            "model_sha256": model_sha256, "revision": revision,
            "export_mode": export_mode,
        }
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        if target and os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
        raise


def export(package_root: str, project_name: str) -> dict:
    """Compatibility wrapper: export the project's saved version as a package."""
    import project_registry as _project

    config = _project.load_project(project_name) if project_name else None
    if not config:
        raise ValueError(f"读不到项目「{project_name}」")
    return export_document(
        package_root, project_name, config, export_mode="saved",
        model_path=str(config.get("model") or ""),
    )


class Deployer:
    """收到「部署命令」就导出一个包，然后发「部署状态」。

    The context comes from the simulation instance (``set_context`` or a provider
    bound by the host). This class deliberately never falls back to a shared
    `last_project` setting: a second CLI instance cannot redirect its package.
    """

    def __init__(self, send: Callable[[Any], None], package_root: str,
                 context_provider: Callable[[], dict | None] | None = None):
        self._send = send
        self._package_root = package_root
        self._last_report: DeploymentState | None = None
        self.export_count = 0
        self._context: dict | None = None
        self._context_provider = context_provider

    def set_context(self, context: dict | None) -> None:
        self._context = context

    def bind_context_provider(self, provider: Callable[[], dict | None]) -> None:
        self._context_provider = provider

    def _read_context(self) -> dict:
        context = self._context_provider() if self._context_provider is not None else self._context
        if not isinstance(context, dict) or not str(context.get("project") or "").strip():
            raise ValueError("当前运行实例没有可用的项目上下文，无法导出")
        return context

    @messages.handler
    def receive_command(self, command: DeploymentCommand) -> bool:
        action = str(getattr(command, "action", ""))
        if action not in ("导出", "export", "导出当前", "导出已保存"):
            return False
        self.export(action)
        return False

    def export(self, action: str = "导出") -> None:
        try:
            self._send(DeploymentState(state="导出中", time=time.strftime("%H:%M:%S")))
        except Exception:                                             # noqa: BLE001
            pass
        try:
            context = self._read_context()
            if action in ("导出已保存", "saved"):
                export_mode = "saved"
            elif action in ("导出当前", "current"):
                export_mode = "current"
            else:
                export_mode = "saved" if context.get("saved") else "current"
            before = _context_revision(context)
            document = _document_for_context(context, export_mode)

            def guard() -> None:
                # Re-read the provider immediately before publishing the folder.
                # If another model/algorithm change slipped in, abort and clean up.
                if self._context_provider is not None:
                    current = self._read_context()
                    if _context_revision(current) != before:
                        raise RuntimeError("导出期间运行配置发生变化，请重新导出")

            result = export_document(
                self._package_root, str(context.get("project") or ""), document,
                model_path=str(context.get("model_path") or document.get("model") or ""),
                model_display_name=str(context.get("model_display_name") or ""),
                export_mode=export_mode, guard=guard,
            )
            state = DeploymentState(
                state="✓ 完成",
                directory=result["目录"],
                file_count=result["文件数"],
                bytes=result["字节"],
                time=time.strftime("%H:%M:%S"),
                manifest=tuple(result["清单"]),
                description=f"已导出到 {result['目录']}",
                errors="",
                project=result["project"],
                model=result["model"],
                model_display_name=result["model_display_name"],
                algorithms=tuple(result["algorithms"]),
                model_sha256=result["model_sha256"],
                revision=result["revision"],
                export_mode=result["export_mode"],
            )
            self.export_count += 1
        except Exception as exc:                                         # noqa: BLE001
            state = DeploymentState(
                state="✗ 失败",
                time=time.strftime("%H:%M:%S"),
                description="",
                errors=f"{type(exc).__name__}: {exc}",
            )
        self._last_report = state
        try:
            self._send(state)
        except Exception as exc:                                         # noqa: BLE001
            print(f"⚠ 部署状态发送失败：{type(exc).__name__}: {exc}", flush=True)


WIRE_CLASS_ALIASES = {'DeploymentState': '部署状态', 'DeploymentCommand': '部署命令'}
