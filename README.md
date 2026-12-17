# 驭臂 · Yubi

> 基于 [MuJoCo](https://mujoco.readthedocs.io/) 的机械臂仿真与控制工作台。
> 自带桌面窗口：左边是 React 工作台，右上是 MuJoCo 原生 3D 视口，右下是运行信息。

![Python](https://img.shields.io/badge/Python-3.10-3776AB?logo=python&logoColor=white)
![MuJoCo](https://img.shields.io/badge/MuJoCo-3.13.0-1f6feb)
![Platform](https://img.shields.io/badge/platform-macOS-lightgrey)
![License](https://img.shields.io/badge/license-MIT-green)

![驭臂主界面：左侧工作台，右侧原生 3D 视口](docs/screenshot.png)

## 这是什么

驭臂是一个面向机械臂算法开发与实验的桌面仿真软件。它把「选模型 → 配算法 → 调参数 → 规划轨迹 → 看曲线 → 辨参数 → 导出部署包」串成一条连续的工作流，而不是一堆互不相干的脚本。

和直接开 `mujoco.viewer` 或写 Python 脚本相比，它多了这些：

- **一个完整的桌面工作台**：11 个页面按「流程 / 运行 / 信息」组织；Windows 右上原生 3D 常驻，右下集中显示状态、输入和 3D 诊断。
- **真正的原生 3D**：3D 不是网页里画的运动学动画，而是 MuJoCo 在自研窗口右侧的原生 OpenGL 视口里渲染的；界面与物理各跑各的线程，不共享 `MjData`。
- **可插拔控制算法**：往 `controllers/common/` 放一个 `.py`，在项目文件里写上名字就能用；新增算法不需要改主程序。
- **项目配置驱动**：一个项目 = 模型 + 算法列表 + 参数。换模型时自动按项目重新装配算法。
- **把「结论」而不只是「数字」给出来**：监控页会判定振荡 / 发散 / 跟踪超差 / 饱和，每条告警都带量化证据。

> 这个项目不连接真机。部署页提供的是**可带走的部署包**与**设备链路模拟器**，不是硬件驱动。真机还需要协议后端（UDP / 串口 / CAN）和独立的物理急停回路。

## 功能一览

| 页面 | 能做什么 | 边界 |
|---|---|---|
| **定义** | 6 台机械臂的资产库，点选即加载；查看当前项目、自由度、执行器数、装配报告；按路径换模型 | 资产库只列本机已有模型，不支持远端下载 |
| **规划** | 记录关节航点 / 导入 CSV / 输入笛卡尔点；按真实关节限位做时间参数化，回算校验；轨迹落盘、一键执行（需先挂跟踪控制器）、换约束后与上次对比 | 笛卡尔只支持位置，姿态约束未实现；jerk 只校验不整形 |
| **验证** | 逐关节实时跟踪面板（位置/误差/实际执行器力矩）；最近 120 秒历史；各算法声明的参数表可直接编辑 | 跟踪面板用仿真时间；通用插件指标仍用墙钟；首版未接入控制器摩擦补偿项 |
| **辨识** | 闭环激励采样 → 后台辨识惯性参数 → 用新参数验证轨迹拟合 | 拟合更好只说明更贴近这段数据，不等于找到物理真值 |
| **部署** | 导出部署包（项目配置 + 算法源码 + 模型清单和 SHA-256）；设备控制台可连接模拟后端、走安全状态机、注入延迟/抖动/丢包/量化、演练断线、导出审计 | 只有模拟后端；没有真机协议后端和物理急停 |
| **监控** | 实时率 RTF、物理步频、进程内存；病态检出（振荡 / 发散 / 跟踪超差 / 饱和） | 没有热模型、驱动器侧跟随误差，也没有「没告警 = 没问题」的保证 |
| **诊断** | 在界面里真跑 11 套本机检查脚本，逐项报告通过/失败，可导出 JSON | 每次点击都重跑，没有「上次全绿」缓存 |
| **插件** | 只读列出本机算法库的插件、版本、作者、被哪些项目使用；启用/停用统一在「定义 → 算法库」完成 | 不是插件市场：不下载、不安装、没有远端仓库 |
| **外观** | 6 套皮肤（默认「工作台」）、中/英文切换 | 皮肤只改视觉，不改布局 |
| **关于** | 版本、构建方式、许可证、第三方组件、契约与后端连接信息 | — |

此外：

- **3D 视口**：macOS 与 Windows 都由 MuJoCo 真正渲染，并通过状态快照跟随仿真。模型库中的纯机械臂 XML 会在加载时自动与 `模型/公共场景.xml` 组合，因此换机器人不会丢掉地面；本身已有平面的场景模型则保留自己的环境。macOS 相机操作与 MuJoCo Studio 一致：左键拖动旋转、右键拖动平移、滚轮缩放、双击或 `F`/`R` 适配；Windows 当前支持模型切换、左键旋转、Shift + 拖动平移、滚轮缩放、双击或 `F`/`R` 自动适配，末端坐标和关节高亮仍只在 macOS 宿主中提供。
- **工作台控制台**：输出 / 事件 / 问题 / 诊断四个页签，支持按等级、来源、插件、主题、时间筛选；Windows 默认收起，需要时再展开。
- **工程面板**：窗口较窄时在 3D 下方出现原生日志镜像，展开时网页控制台自动让位，避免两份日志打架。

## 快速开始

### 环境要求

- macOS（PyObjC + AppKit / WebKit，含原生 3D 视口）
- Windows（PySide6 + Qt WebEngine；桌面窗口、仿真后端和嵌入式 MuJoCo 3D 已接入）
- Python 3.10（macOS 实测 3.10.21）；Windows 实测 Python 3.12.7
- MuJoCo 3.13.0
- 运行不需要 Node.js；前端构建产物已经入库

> 仓库里**没有** `.venv/`、`输出/` 和 `*.app/`。`.venv` 约 190 MB，用脚本重建；`.app` 是本机生成物，需要时自己打。

### 1. 取代码并重建环境

```bash
git clone https://github.com/cyberhu-riaty/yubi.git
cd yubi
bash tools/rebuild_environment.sh
```

脚本会创建 `.venv`、安装 MuJoCo 3.13.0、WebSocket 通信和 macOS 窗口依赖，并同步前端生成物。

Windows 使用仓库独立环境：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
```

如果只想手工处理：

```bash
.venv/bin/python -m pip install -r requirements.lock
```

### 2. 启动

```bash
# 推荐主入口（ASCII 路径）：自研窗口 = React 界面 + 原生 3D 视口
.venv/bin/python run_yubi.py

# 浏览器入口：同一个数据层，没有原生 3D
.venv/bin/python run_yubi_web.py
```

Windows 启动方式：

```powershell
# Qt 桌面窗口：React 工作台 + 嵌入式 MuJoCo 3D
.\.venv\Scripts\python.exe run_yubi.py

# 排查用浏览器入口
.\.venv\Scripts\python.exe run_yubi_web.py
```

普通启动会先显示带地面、灯光和背景的**空场景**，不自动恢复上次的机器人；
物理默认也是冻结的。要跑起来：

1. 在空场景的「打开 UR5e 跟踪示例」一键加载模型、项目与控制器；也可以到「定义 → 模型库」手动选择模型；
2. 需要换控制算法时，到「定义 → 算法库」勾选并临时应用（或保存到项目）；「插件」页只读；
3. 点工作台顶部并排的「运行 / 暂停 / 复位」控制仿真。也可以在启动时加 `--enable-gravity`。

「帮助」页给出同样路径的可点击入口，并按当前是否已有生效控制器显示下一步。

常用参数：

```bash
.venv/bin/python run_yubi.py --check                        # 不开窗，只自检
.venv/bin/python run_yubi.py --model 模型/universal_robots_ur5e/ur5e_torque.xml
.venv/bin/python run_yubi.py --project UR5e_基础PD
.venv/bin/python run_yubi.py --enable-gravity
.venv/bin/python run_yubi.py --experiment ur10_reference_replay # UR10 参考实验对比
.venv/bin/python run_yubi.py --no-3d                        # 不要 3D 视口（排查用）
.venv/bin/python run_yubi.py --web-port 8899                # Web 服务换端口（默认 8712）

.venv/bin/python run_yubi_web.py --no-browser
.venv/bin/python run_yubi_web.py --web-port 8899
```

UR10 参考实验对比：加载实验「UR10 参考实验对比」后进入「验证」，点击运行，
左侧查看实机存档的电流/估算力矩及模型预测，右侧原生 3D 按同一条参考轨迹回放。
详细操作与数据含义见 [UR10 参考回放说明](docs/UR10参考图回放界面说明.md)。

无界面实验和控制算法对比也提供 ASCII 入口：

```bash
.venv/bin/python run_experiment_cli.py --list
.venv/bin/python run_experiment_cli.py ur5e_pd_plain
.venv/bin/python compare_experiments_cli.py
.venv/bin/python scripts/check_naming.py
```

### 3. 想要桌面图标（macOS，可选）

```bash
.venv/bin/python tools/package_macos_app.py \
  --name 小软件 \
  --output-name 小软件 \
  --entry run_yubi.py
```

生成的 `.app` 在包根目录，双击即可启动。它只是启动器 + 图标，不含 Python 环境；换机器后仍要先跑 `tools/rebuild_environment.sh`。

## 项目结构

```text
yubi/
├── run_yubi.py            桌面入口（ASCII 路径，供启动器/终端/打包用）
├── run_yubi_web.py        浏览器入口
├── experiments/           无界面实验定义与运行入口（run_experiment_cli.py）
├── scripts/               命名审计等仓库维护脚本
├── runtime/                  runtime/plugin/project/model 核心、宿主及各消息桥
├── frontend/                  React 19 + Vite 7 + Tailwind 4 源码（构建产物在 runtime/web/）
├── controllers/common/    控制、录制、辨识插件与算法模板
├── 模型/                  MuJoCo 模型与网格资产（6 台机械臂 + Robotiq 2F85 + Panda MPC 任务）
├── projects/              项目配置：一个项目 = 模型 + 算法列表 + 参数（版本 2）
├── tools/                  环境重建、模型导入、URDF→MJCF、打包、前端资产生成
│   └── 验证/              19 个可独立运行的检查脚本（诊断页跑其中 11 个）
├── docs/                  使用手册与界面截图
├── .github/workflows/     命名审计 CI
├── CHANGELOG.md           版本变更记录
├── CONTRIBUTING.md        协作约定
└── requirements.lock      依赖版本基线
```

运行期产物写在 `输出/`（首次运行自动创建，已在 `.gitignore` 中）：

| 目录 | 内容 |
|---|---|
| `输出/04_记录/` | 数据录制文件与 `.meta.json` |
| `输出/05_轨迹/` | 规划结果（CSV + 元信息） |
| `输出/部署/` | 导出的部署包 |
| `输出/设置.json` | 上次使用的模型、项目、语言等本机偏好 |

## 扩展一个控制算法

**不需要改主程序。** 三步：

```bash
# ① 复制模板
cp controllers/common/controller_template.py controllers/common/my_controller.py

# ② 改类名和元信息，在 step() 里写控制律
# ③ 在项目文件里登记，或在「定义 → 算法库」启用
```

一个最小插件长这样：

```python
import plugin_system as studio
from plugin_system import ControlPlugin, step_handler


class MyController(ControlPlugin):
    name = "我的控制算法"
    version = "0.1"
    english_name = "My controller"
    description = "一句话说清它干什么"

    @step_handler
    def step(self, event: studio.messages.StepEvent) -> bool:
        data = event.data
        data.ctrl[:] = data.qfrc_bias      # 6 个关节的力矩，N·m
        return False
```

注意：

- `@step_handler` 方法必须标注 `event: studio.messages.StepEvent`，否则官方插件系统会拒绝；
- 文件名不能以数字开头；
- 控制的是 `event.data.ctrl[:]`（关节力矩），不是位置；
- `name` / `description` 是显示信息，`english_name` 用于英文界面。

登记到项目：

```json
{
  "schema_version": 2,
  "project": "UR5e_基础PD",
  "model": "模型/universal_robots_ur5e/ur5e_torque.xml",
  "algorithms": [{ "plugin": "joint_pd_control" }, { "plugin": "my_controller" }],
  "parameters": { "joint_pd_control": { "KP": 320.0 } }
}
```

`algorithms` 写 `"*"` 表示使用算法库中的全部插件。列表顺序就是每步执行顺序，最后一个写 `ctrl` 的插件说了算。旧版本的中文键项目文件仍会通过 `project_schema.py` 自动读取。

## 模型库

| 模型 | 自由度 | 推荐文件 | 许可证 |
|---|---|---|---|
| Universal Robots UR5e | 6 | `ur5e_torque.xml` | BSD-3-Clause |
| Universal Robots UR10 | 6 | `ur10_torque.xml` | BSD-3-Clause |
| Universal Robots UR10e | 6 | `ur10e_torque.xml` | BSD-3-Clause |
| Franka Emika Panda | 7 | `panda_torque.xml` | Apache-2.0 |
| KUKA LBR iiwa 14 | 7 | `iiwa14_torque.xml` | BSD-3-Clause |
| UFACTORY xArm7 | 7 | `xarm7_torque.xml` | BSD-3-Clause |
| Robotiq 2F85（夹爪） | 8（非独立控制） | `2f85.xml` | BSD-2-Clause |
| Panda MPC（任务模型） | nu=7 / nq=16（末端力控 + 夹爪） | `panda_mjpc/task.xml` | Apache-2.0 |

控制插件要驱动机械臂，务必使用 `*_torque.xml`：这些变体把执行器改成力矩输入，`ctrl` 能直接被控制插件驱动。原始模型用于可视化或别的用途，不保证 `nu == nv == nq`。

模型来源与许可见各模型目录内的 `LICENSE`。需要导入更多模型：

```bash
.venv/bin/python tools/import_model.py --列表
.venv/bin/python tools/import_model.py universal_robots_ur5e
```

## 验证

界面「诊断」页可以一键跑 11 套检查。也可以在终端单独跑：

```bash
.venv/bin/python tools/selfchecks/contract_selfcheck.py
.venv/bin/python tools/selfchecks/project_selfcheck.py
.venv/bin/python tools/selfchecks/trajectory_planning_selfcheck.py
.venv/bin/python tools/selfchecks/parameter_transaction_selfcheck.py
.venv/bin/python tools/selfchecks/observation_selfcheck.py
.venv/bin/python tools/selfchecks/device_contract_selfcheck.py
```

另有入口自检：

```bash
.venv/bin/python run_yubi.py --check
```

这些脚本都是独立可执行的：有自己的退出码，不依赖界面。诊断页用子进程调用它们，跑的就是你在终端里敲的同一批脚本。

## 已知边界

这份清单是刻意写出来的，避免把「没有」误当成「有」：

- **平台**：macOS 宿主功能较完整；Windows 已验证 Qt + React、MuJoCo 3D、状态同步与模型切换，但原生 3D 工具条、网格、末端坐标和关节高亮尚未补齐。Linux 宿主尚未实现。
- **真机**：没有 UDP / 串口 / CAN 后端，也没有物理急停。部署页的「急停」只是软件请求。
- **轨迹规划**：只做关节空间时间参数化；笛卡尔航点只支持位置，不支持姿态约束；不支持圆弧/直线基本元；jerk 只校验，不做 S 曲线整形。
- **参数辨识**：验证的是「辨识结果比标称值更贴近这段数据」，不是「找到了物理真值」。
- **监控**：病态检出只覆盖四类已知模式；没有模型失配、温度、驱动器侧跟随误差。
- **插件**：只有本机算法库，没有远端安装、签名校验或版本服务器。
- **3D**：没有幽灵姿态、录制回放等叠加显示。

如果你要拿它做真机控制，请把 `runtime/设备/` 当作接口参考，而不是安全认证组件；真机必须自己实现协议后端、硬件看门狗和独立的物理急停。

## 文档

- [使用手册](docs/使用手册.md) —— 11 个页面逐页说明、典型工作流、故障排查
- [前端约定](frontend/CONVENTIONS.md) —— 前端目录边界、数据流、构建方式
- [UR10 参考图回放界面说明](docs/UR10参考图回放界面说明.md) —— 六关节电流/力矩对比、离线回放与 1/7 接触差异
- [变更记录](CHANGELOG.md) —— 每个版本改了什么、影响了谁
- [参与贡献](CONTRIBUTING.md) —— 分支、验证与 PR 要求

## 许可证

驭臂自身的源代码与文档采用 [MIT License](LICENSE)。

`模型/` 中的模型与网格来自多个上游项目（MuJoCo Menagerie 等），分别遵循各自目录下的 `LICENSE`，再分发时请一并保留。前端依赖（React、Vite、Tailwind 等）遵循各自的许可证。MuJoCo 由 Google DeepMind 开发，采用 Apache-2.0 许可证。

## 控制器与实验扩展

GUI 已作为稳定载体使用。控制算法通过 `ControllerRegistry` 按名称创建，完整实验通过
`ExperimentRegistry` 组合模型、控制器、轨迹说明、初始状态、停止条件与记录策略。
内置示例：`ur5e_pd_tracking`、`ur5e_pid_tracking`。详细用法见
[`experiments/README.md`](experiments/README.md)。

GUI 顶部可直接选择实验；加载后复用原来的“开始/暂停/复位”。开始时自动记录，
达到实验停止时间后自动暂停并导出 CSV、指标 JSON 和离线曲线。


代码英文化状态：自有源码标识符、文件/目录名与 JSON 机器键均已通过严格检查。运行代码在 `runtime/`；旧插件名通过 `runtime/legacy_imports.py` 的显式导入适配保留。旧命令行路径与退役规则见 [兼容入口登记](docs/legacy-compatibility-registry.md)。
