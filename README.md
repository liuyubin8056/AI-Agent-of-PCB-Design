# nl2board — 自然语言生成 KiCad 原理图

> **这是课程大作业「AI Agent 电路板设计」的实现仓库，也是一份可直接交接的工程说明。**
>
> | 项 | 值 |
> | --- | --- |
> | 交接状态 | 可演示：LED / NE555 端到端通过；**有 1 个已知阻塞**（加法器密集拓扑网表短路，见 §6.1） |
> | 最后更新 | 2026-12-04 |
> | 分支 / 最新提交 | `dev`；上一版代码提交 `f5f7d8f`，最新一次为本交接文档提交（共 20 个提交，见 `git log`；`main` 从未读写） |
> | 验证基线 | `PYTHONPATH=src python -m unittest discover -s tests` → **22 tests OK** |
> | 运行环境 | Windows 11 · Python 3.13.7 · KiCad 10.0.7（`F:\KiCard`）· Node 22.19 |

---

## 0. 给下一位接手者的 60 秒说明

### 0.1 这个项目是什么

一句话需求（如「用 NE555 做一个 1Hz 闪烁 LED」）→ 大模型产出**结构化电路 IR（元件 + 网表 + 引脚级连接）** → 确定性代码完成**布局、布线与 KiCad 原理图发射** → `kicad-cli` / KiCAD-MCP-Server 做 **ERC、网表回读、渲染** → 两轮独立子智能体审查 → 本地网页应用展示、可继续下「修改指令」。

**LLM 只输出 JSON，不写 S 表达式、不碰坐标；几何与文件格式全部由代码决定。**

### 0.2 三条红线（上一轮用户明确要求，必须遵守）

1. **禁止读取**工作区根目录下的 `old/` 与 `pcb-agent/`（全程未读）。
2. **禁止读写 `main` 分支**；一切改动只在 `dev` 分支，验收通过才 push。
3. **不安装 KiCad 8**。本机是 KiCad 10.0.7，生成文件仍固定写 KiCad 8 格式（`version 20231120`）。

### 0.3 五分钟复现（详细步骤见 §3）

```bash
cd nl2board
copy .env.example .env          # 填入 LLM_API_KEY（程序只读 .env）
PYTHONPATH=src python -m nl2board.cli doctor
PYTHONPATH=src python -m nl2board.cli run "5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯"
PYTHONPATH=src python -m nl2board.cli web --port 8765
```

LED 应在 1~3 分钟内产出 `status=pass` 的原理图；555 提示词约 3~6 分钟。

### 0.4 接手后第一件事

先修 §6.1 的加法器短路（有完整复现命令与已排查结论），再推进 §7 的进阶任务。**不要在没跑通回归的情况下改布局/布线**——这两块是全局耦合的，很容易「修好一处、弄坏三处」。

### 0.5 文档地图（需求 → 章节）

| 你想知道 | 看哪节 |
| --- | --- |
| 课程到底要求什么（PPT 原文） | §1（基础五步 / 进阶四项 / 评分 / 交付物 / 诚信） |
| 现在做到哪一步、能不能跑 | §2（能力矩阵 + 最近验证 + 唯一阻塞） |
| 怎么在 5 分钟内跑起来 | §3（一键启动 / 手动 / doctor） |
| 代码怎么组织的、数据长什么样 | §4（流水线 / 契约 / 三态 / 候选决策 / 模块地图） |
| 以前踩过什么坑 | §5（症状→根因→修法）+ §8.3（失败案例） |
| 还没解决什么、风险在哪 | §6（P0→P6，含复现命令与验收标准） |
| 后面要做什么、怎么验收 | §7（阶段 A/B/C + 验收顺序） |
| 每轮做了什么、为什么 | §8（里程碑表 + 关键决策与教训） |
| 产物/命令/配置 | §9–§11 |
| 引用与 AI 使用申报 | §12 |

---

## 1. 课程原始需求（来自宣讲 PPT 原文）

> 本节内容提取自 `PPT`（13 页，工作区根目录）。**可长期引用的副本已入库：`docs/课程需求-PPT原文提取.txt`**（逐页文本）。后续所有进度都以本节为验收基准；若本节与 PPT 原件有出入，以 PPT 原件为准。

### 1.1 题目与总目标

- 题目：AI Agent 电路板设计；8 周项目制；技术路线 **KiCad + LLM Agent**。
- 总目标：**一句自然语言 → BOM + 网表连接 + KiCad 可打开的原理图**。
- 原话：「你要做的不是画板子，而是设计一个『会画板子的 AI』。」

### 1.2 基础任务（40 分，五步）

| # | PPT 原始要求 | 本项目实现 | 证据（代码 / 产物） | 状态 |
| --- | --- | --- | --- | --- |
| 01 | 环境搭建：装 Python 3.10+ 与 KiCad 8，跑通流程 | Python 3.13.7 + **KiCad 10.0.7**（用户要求不装 8）；`doctor` 自检 6 项 | `src/nl2board/config.py`、`render.py`；`nl2board doctor` | ✅（版本偏差见 §1.6） |
| 02 | 自然语言 → BOM：设计提示词，让 LLM 生成元器件清单 | BOM 不是单独阶段，而是由 IR 的元件表直接导出（`bom.csv`），并在网页/报告里渲染元件表 | `emitter`→`render.export_bom`；`runs/<id>/bom.csv` | ✅（形式不同，能力等价） |
| 03 | 电路连接关系生成：引脚级连接，先输出结构化 JSON | Spec + Plan + IR 三层 JSON；引脚用「位号:引脚名」引用，发射时查符号库转编号 | `schema.py`、`prompts.py`、`planner.py`；`01_plan.json`、`02_design.json` | ✅ |
| 04 | 导入 KiCad 生成原理图：用 KiCad Python 脚本接口把 JSON 变真实原理图 | **自写 S 表达式发射器**直接写 `.kicad_sch`（KiCad 8 格式），再用官方 CLI 当裁判；未驱动 eeschema | `sexpr.py`、`kicadlib.py`、`emitter.py`、`layout.py`、`router.py` | ✅（等价实现，理由见 §1.6） |
| 05 | 简单交互修正：支持追问改需求（如「把电容换成 100nF」）并重新生成 | 网页底部「修改指令」；基于上次设计生成新版本并记录 `parent_run`（底层 `Options.seed_design` / `instruction` 已具备） | `pipeline.apply_change`、`webapp /api/modify` | ✅（CLI 尚无 `--instruction` 入口，见 §7.1） |

### 1.3 进阶挑战（20 分，任选其一或多个）

| 挑战 | 难度 | PPT 要求 | 现状 | 缺口 |
| --- | --- | --- | --- | --- |
| 自动布局布线探索 | ★★★★ | 让 Agent 参与 PCB 布局布线的生成或参数调优 | **原理图侧已完成**：多候选布局（classic / ELK 四种策略）+ 正交 A* 布线 + 确定性评分取优；PCB 侧未做 | PCB 布局布线、Gerber/DRC |
| DRC 检查闭环 | ★★★ | 自动跑 DRC、读报告、改设计、再检查，直到通过 | **ERC 闭环已做**：ERC → 诊断 → LLM 修复（≤3 轮）→ 再 ERC；PCB DRC 未接 | `pcb drc` 接入与闭环 |
| 多 Agent 协作 | ★★★★ | 需求分析 / 设计 / 审查三角色互相审稿 | **两轮审查 + 计划评审已做**（设计者、网表审查、视觉审查、计划评审）；尚未显式拆成三个独立 Agent 进程 | 角色显式化、消息总线、审查记录 |
| 仿真软件评测 | ★★★★★ | 用仿真软件测数据验证设计 | 未做 | ngspice 接入、测试向量、指标 |

> 结论：目前**有把握拿分的是「原理图侧自动布局布线」与「ERC 闭环」**，多 Agent 是「部分完成」，仿真是空白。

### 1.4 交付物与评分（100 分）

| 项 | 分值 | 要求 | 现有素材 | 待补 |
| --- | --- | --- | --- | --- |
| 基础功能 | 40 | 五步走通，输入需求能产出可用原理图 | 见 §1.2；LED/555 可复现 | 加法器阻塞（§6.1） |
| 进阶挑战 | 20 | 任选完成并验证 | 见 §1.3 | PCB / DRC / 仿真 |
| 设计报告 | 20 | 需求分析、Agent 架构、Prompt 设计、实验结果、失败案例 | `docs/`、§8 工作历程、§6 失败案例、`experiments/metrics.py` 数据 | 正式报告文件 |
| 答辩演示 | 10 | 现场 5 分钟讲清「教会 AI 做了什么」 | 网页应用 + 一键启动 + 多轮截图 | PPT |
| 过程表现 | 10 | 每周 check-in，commit 为证 | 20 个提交（截至本文）、里程碑表（§8.1） | 每周记录 |

提交物四项：代码仓库（含 README，助教 5 分钟跑通）、设计报告、3–5 分钟真实录屏、答辩 PPT。

### 1.5 学术诚信要求 → 我们的申报方式

| PPT 要求 | 本项目做法 |
| --- | --- |
| 如实申报 AI 使用 | 见本文 §12.3；报告需列明「哪些代码/文案/图由 AI 生成、用了什么模型」 |
| 关键设计决策能口头解释 | 每个关键决策都在 §8.2 记录了「为什么这样做、替代方案是什么、代价是什么」 |
| 参考他人代码注明出处 | 见 §12.1；外部仓库只「借鉴思路/数值方法」，未拷贝代码；`kicad-pcb-design` 仅吸收流程与公式 |
| 禁止抄袭 / 黑箱 / 代做 | 生成链路每一步都有确定性校验与可复现命令，不是「调一次 API 贴结果」 |

### 1.6 与 PPT 的三处已知偏差（必须在报告里说明）

1. **KiCad 版本**：PPT 要求 KiCad 8；本机装的是 **KiCad 10.0.7**，且用户明确「不装 KiCad 8」。缓解措施：发射器固定输出 **KiCad 8 文件格式**（`(version 20231120)`），并用 KiCad 10 的 CLI 验证「新读旧」兼容。
2. **不用 KiCad Python 脚本接口驱动 eeschema**：KiCad 的 Python API（`pcbnew`）主要覆盖 PCB，原理图没有稳定的进程内 API；驱动 GUI 无法回归/CI。改为**自写文本发射器 + 官方 CLI 裁判**，属于等价实现，且更适合录屏与自动化。
3. **BOM 不是独立阶段**：由 IR 元件表直接导出（`bom.csv` + 网页元件表）。如果答辩要求「独立的提示词→BOM 步骤」，可在报告里把它拆成「阶段 2.5」并展示 `02_design.json` 的 components 段。

---

## 2. 当前进度快照（2026-12-04）

### 2.1 能力矩阵

| 能力 | 状态 | 说明 |
| --- | --- | --- |
| 符号库解析 | ✅ | 22,905 个符号；KiCad 10 → 8 语法降级；`extends` 继承展开 |
| IR 契约与校验 | ✅ | `validate.py` 13 类结构/电气检查（V001/V010–V018/V023/V030/V031）+ 网表回读 V040/V041（共 15 类）；覆盖引脚名幻觉、单脚网、电源短路、空网、未连接元件、LED 无限流电阻等 |
| 计划模式 | ✅ | 计划 → 独立评审 → 按计划清单生成；可 `--no-plan` |
| 布局 | ✅ | 手写 placer（功能块带 + 簇内聚 + 电源分区）+ ELK 五候选 |
| 布线 | ✅ | 1.27mm 栅格 A*（折弯 24、线宽代价 3）+ 通道路由 + L 形 + dogleg 兜底；0 标签为目标 |
| 原理图发射 | ✅ | 电源符号/PWR_FLAG/junction/no_connect/功能框/中文标题；A4/A3 自适应 |
| ERC | ✅ | MCP 优先，回退 `kicad-cli`；错误可回灌修复 |
| 网表回读 | ✅ | 导出网表与输入 IR 逐网比对（V040/V041），候选闸门的一部分 |
| 独立分析 | ⚠️ | kicad-happy 分析器已接（电源树/去耦/ESD/几何近失），默认只作旁证 |
| 视觉审查 | ⚠️ | 已明确「不裁决连通性」；仍会产生排版类 warning |
| 网页应用 | ✅ | 生成 / 实时日志 / 一键打开 `.kicad_sch` / 修改指令 / 历史 |
| PCB 布局布线 | ❌ | 未开始 |
| PCB DRC 闭环 | ❌ | 未开始 |
| 多 Agent 三角色 | ⚠️ | 已有四个审查者，但未拆成显式三 Agent |
| 仿真评测 | ❌ | 未开始 |

### 2.2 最近一次验证（2026-12-01 20:18，KiCad 10 + `--backend mcp`）

| 用例 | 引擎/评分 | ERC | 网表回读 | 两轮审查 | `status` | 产物 |
| --- | --- | --- | --- | --- | --- | --- |
| 5V LED | classic 单引擎 | 0 | 0 差异 | pass / pass | `pass` | `runs/20261201-201830-…/` |
| NE555 1Hz | classic 885（elk 1015 / elk-flat 983 / elk-dock 1015 / elk-ports 1015） | 0 | 0 差异 | pass / pass | `pass` | `runs/20261201-201844-…/` |
| 1 位全加器 | classic（五候选都被闸门判负） | 14 | **8 处 mismatch** | — | **`fail`** | `runs/20261201-201548-…/` |

复现命令：

```bash
PYTHONPATH=src python -m nl2board.cli run "5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯" --backend mcp
PYTHONPATH=src python -m nl2board.cli run "用 NE555 做一个 1Hz 闪烁的 LED，5V 供电，占空比接近 50%" --backend mcp
PYTHONPATH=src python -m nl2board.cli run "用基础门电路电路芯片搭建一个加法器" --backend mcp
```

> 上表是**最近一次全量端到端记录（2026-12-01）**。2026-12-04 交接时只复跑了 `unittest`（22 OK）与 `doctor`（全 ok），没有重跑三个用例——LLM 输出带随机性，重跑会改动基线数字；接手者需要新证据时，请按上面的命令自行跑一遍，产物落在新的 `runs/<时间戳>-<提示词>/`。

### 2.3 当前唯一的阻塞

加法器（12~18 元件、多单元 74 系列芯片 + 两个连接器）在**密集摆放**下发射器会产出短路网表（`V041` 出现同时含 GND 与多个信号的巨型网）。五个布局候选全部被网表闸门判负，因此 `status=fail`。两次复现分别有 8 处与 9 处 mismatch、ERC 14~16 条。详见 §6.1。

### 2.4 代码与测试规模

| 指标 | 数值 |
| --- | --- |
| Python 源码 | `src/nl2board/` 27 个 Python 模块 + `knowledge/` 与 `web/` 资源 |
| 单元测试 | 4 个测试文件（sexpr / validate / emitter / pcbcalc）、**22 个用例**，全绿（2026-12-04 复核） |
| 提交 | 19 个（`299c598` → `f5f7d8f`），全部在 `dev` |
| 运行产物 | `runs/` 下累计 100+ 次运行，可逐次回溯 |

---

## 3. 快速开始

### 3.1 一键启动（推荐）

- Windows：双击 `start.bat`
- 命令行：`powershell -ExecutionPolicy Bypass -File start.ps1`
- macOS / Linux / Git-Bash：`./start.sh`

脚本依次：找 Python → 检查 `.env`（缺失则复制模板并打开记事本）→ 跑 `doctor` → 挑空闲端口（默认 8765，占用则 +1）→ 启动后端并打开浏览器。

可选参数：`-Port 9000`、`-NoBrowser`、`-SkipDoctor`、`-Reload`（先杀掉占用端口的旧进程）、`-SmokeTest`（起服务、自检 200、自动退出，用于 CI）。

网页应用只有一个进程：`webapp.py` 同时提供 JSON API 与静态单页，所以「前后端」是同一服务。

### 3.2 手动启动

```bash
# 1. 配置密钥（程序只读 .env，不读系统环境变量）
copy .env.example .env     # Windows；macOS/Linux 用 cp .env.example .env
# 编辑 .env，填入 LLM_API_KEY（可同时改 LLM_BASE_URL / LLM_MODEL）

# 2. 环境自检（KiCad 不在 PATH 也可以，会自动找常见安装位置）
PYTHONPATH=src python -m nl2board.cli doctor

# 3. 一句话生成原理图
PYTHONPATH=src python -m nl2board.cli run "5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯"

# 4. 启动网页应用
PYTHONPATH=src python -m nl2board.cli web --port 8765
```

页面左侧是历史设计，右侧可输入自然语言、看实时日志、在结果卡里点「打开原理图」直接拉起 KiCad，底部输入框可下达修改指令（如「把限流电阻改成 1kΩ」）。

`PYTHONPATH=src` 是为了免安装运行；也可以 `python -m pip install -e .` 后直接用 `nl2board` 命令。

### 3.3 `doctor` 检查什么

| 检查项 | 期望值 | 失败时 |
| --- | --- | --- |
| Python | ≥ 3.10（本机 3.13.7） | 换解释器 |
| `kicad-cli` | 找到 8/9/10 任一版本 | 设 `KICAD_CLI` 环境变量或 `.env` |
| 符号库 | 目录可读、符号数 > 20000 | 设 `KICAD_SYMBOL_DIR` |
| PyMuPDF | 可 import | `pip install pymupdf` |
| LLM key | `.env` 中存在 | 复制 `.env.example` |
| runs 目录 | 可写 | 检查权限 |

---

## 4. 系统架构

### 4.1 端到端流水线

```
自然语言
  └─(LLM)─> Plan（功能块 / 选型 / 电源轨 / 对外接口 / 验收检查）
        └─(子智能体)─> 计划评审（覆盖度、器件真实性、连通性、可画性、去重）
              └─(LLM)─> Spec + 电路 IR（JSON：元件、网络、引脚、unit、block）
                    └─> 确定性校验 V0xx（引脚名、单脚网、电源短路、无驱动、去耦…）
                          └─> 子智能体第一轮审查（只看 JSON + 权威引脚表）
                                └─> 布局候选（classic / elk / elk-flat / elk-dock / elk-ports）
                                      └─> 布线（A* + 通道 + L 形 + dogleg；0 label 目标）
                                            └─> KiCad 发射器（纯 Python 写 .kicad_sch）
                                                  └─> 候选闸门：网表导出 + 逐网比对（mismatch 直接淘汰）
                                                        └─> ERC（MCP 优先 / kicad-cli 回退）
                                                              └─> PDF / SVG / PNG / 网表 / BOM
                                                                    └─> 独立分析（kicad-happy，旁证）
                                                                          └─> 子智能体第二轮审查（看渲染图）
                                                                                └─> runs/<id>/preview.html
```

### 4.2 数据契约

| 结构 | 字段 | 说明 |
| --- | --- | --- |
| `Spec` | `title / board_type / supply / functions / constraints` | 需求规格 |
| `Plan` | `summary / blocks / parts / rails / interfaces / assumptions / risks / acceptance` | 计划阶段产物，可评审 |
| `IR` | `components[{ref, lib_id, value, footprint, block, unit}]`、`nets[{name, cls, pins}]`、`no_connect` | 核心契约；`pins` 用 `REF:PINNAME` |
| `Diagnostic` | `code / severity / target / message / hint / source` | 校验、ERC、分析器的统一问题格式 |
| `Patch` | `set_value / add_net / remove_net …` | 修复阶段的受限操作集 |

**硬规则**：`lib_id` 必须来自本次检索目录；引脚名必须能在符号库里解析；电源网 `cls=power`；信号网至少 2 脚；LED 必须串限流电阻；对外输入/输出必须用连接器引出。

### 4.3 判定与三态

| `status` | 含义 | 退出码 |
| --- | --- | --- |
| `pass` | 确定性检查 + 两轮审查全部通过 | 0 |
| `warning` | 确定性检查通过，但存在 warning / suggestion | 1 |
| `incomplete` | 审查未执行、渲染失败、工具缺失 | 2 |
| `fail` | 确定性检查（校验/ERC/网表回读）失败 | 3 |

`incomplete` 绝不折算成 pass；**候选闸门**保证「网表 mismatch 的图即使几何评分再低也不会被选中」。

### 4.4 布局引擎（多候选取优）

| 候选 | 策略 | 适用 | 历史胜出 |
| --- | --- | --- | --- |
| `classic` | 手写 placer：功能块横向带 + 簇内聚 + 电源分区 + 连接器锚定 | 小规模、串联链、555 类 | LED（≤4 元件强制）、555 |
| `elk` | ELK layered，`FIXED_SIDE` 端口，链式边 | 多分支、少元件 | 早期 LED |
| `elk-flat` | ELK 关闭 `considerModelOrder` | 多网汇聚 | 加法器（1300 分时代） |
| `elk-dock` | ELK + 连接器左缘停靠 | 接口多的板子 | 未胜出（交叉变多） |
| `elk-ports` | ELK 二次布局，`FIXED_ORDER` 端口序号 | 端口多的芯片 | 未胜出 |

评分：`bends + wire_mm/1.27 + 15×crossings + 标签惩罚 + 悬挂端点惩罚`；每种候选写独立文件，胜者复制为 `schematic.kicad_sch`。

### 4.5 模块地图

| 文件 | 职责 | 关键入口 |
| --- | --- | --- |
| `src/nl2board/cli.py` | 子命令：doctor / run / emit / list / web / pcbcalc | `main()` |
| `src/nl2board/pipeline.py` | 主流程、候选布局、修复循环、报告 | `run()`、`_emit_best()` |
| `src/nl2board/planner.py` | 计划生成与评审 | `generate_plan()`、`review_plan()` |
| `src/nl2board/prompts.py` | 目录检索、设计/审查/修复提示词 | `design_messages()`、`REVIEWER2_SYSTEM` |
| `src/nl2board/schema.py` | Spec / Plan / IR / Design 契约 | `Design.from_dict()` |
| `src/nl2board/validate.py` | V0xx 确定性校验 | `validate()` |
| `src/nl2board/llm.py` | LLM 客户端、缓存、重试、usage 日志 | `LLMClient.chat()` |
| `src/nl2board/layout.py` | 手写布局（块带/簇内聚/电源分区/旋转） | `Placer.place()` |
| `src/nl2board/router.py` | 1.27mm 栅格 A* | `Router.route()` |
| `src/nl2board/emitter.py` | 写 `.kicad_sch`（符号、导线、电源、功能框） | `SchematicEmitter.emit()` |
| `src/nl2board/elk.py` | ELK 建图与布局 | `layout_design()` |
| `src/nl2board/elk_emit.py` | ELK 版发射（复用 emitter） | `emit_elk()` |
| `src/nl2board/geom_metrics.py` | 折弯/交叉/线长/标签/直链度评分 | `score()` |
| `src/nl2board/verify.py` | 网表回读比对 | `check_netlist()` |
| `src/nl2board/render.py` | kicad-cli / MCP 封装 | `KicadTools.erc()` |
| `src/nl2board/mcp_kicad.py` | MCP stdio 客户端 | `KicadMCP.call()` |
| `src/nl2board/review.py` | 两轮审查 | `review_netlist()`、`review_visual()` |
| `src/nl2board/external.py` | kicad-happy 分析器接入 | `analyze_schematic()` |
| `src/nl2board/pcbcalc.py` | IPC-2221/2141 线宽、阻抗、叠层、检查单 | `trace_width()`、`stackup_report()` |
| `src/nl2board/webapp.py` + `src/nl2board/web/index.html` | 本地网页应用 | `serve()` |
| `src/nl2board/runstore.py` + `src/nl2board/html.py` | 运行目录与报告渲染 | `RunStore`、`render_preview()` |

---

## 5. 已解决的问题（症状 → 根因 → 修法）

| # | 症状 | 根因 | 修法 | 证据 |
| --- | --- | --- | --- | --- |
| 1 | 手写 IR 发射后 ERC 报 14 条 `endpoint_off_grid` | 元件坐标不是 1.27mm 整数倍 | 全部坐标对齐栅格（`round(v/1.27)*1.27` + round 2 位） | ERC 0 |
| 2 | KiCad 打不开原理图 | `no_connect` 写成 `(at x y 0)` | 改为两坐标 `(at x y)` | demo ERC 0 |
| 3 | 555 图「DISH」「MNR655P」等乱码 | 旋转后文字角度叠加、文字压在引脚名上 | 文字角度取 `-rotation`，180 归一为 0；IC 文字体上/体下居中 | 220dpi 预览可读 |
| 4 | 图上连着、网表断开 | 导线端点未落在引脚 stub 上 | 新增网表回读（V040/V041），逐网比对 | 曾真实抓到短路 |
| 5 | 第二次运行布局漂移 | 迭代 set/dict 受字符串哈希随机化影响 | 所有迭代改 `sorted()` | uuid 剥离后文件哈希一致 |
| 6 | 多单元 74 芯片解析出 22 个引脚 | 每个 unit 子符号重复定义公共引脚 | 按 `(unit, number)` 去重；IR 增加 `unit` | 74LS08 引脚表 14 个 |
| 7 | `74HC86 extends 74LS86` 加载失败 | 继承展开后保留父符号名 | 按 `_<unit>_<style>` 尾段重命名子符号 | ERC 通过 |
| 8 | `LLMError: empty completion` | reasoning 把 `max_tokens` 吃光 | 默认 16000，截断时空内容翻倍重试（≤64000） | 修复轮次恢复 |
| 9 | 电源轨短路（ERC 5 errors） | 电源符号压在其他引脚上、信号线穿电源脚 | 电源网先布；rail 坐标避让 + `router.mark`；电源脚进障碍 | ERC 0 |
| 10 | 555 多画第二条 LED 支路 | 提示词没有「功能只实现一次」 | 设计规则 13 + 计划评审 P105 | 13 件 → 10 件 |
| 11 | 视觉审查误判「C2 接错电源」 | 视觉模型越权裁决连通性 | 提示词明确连通性归网表回读；error 需 evidence | fail → pass |
| 12 | 功能块无法区分 | 只有自由布局 | `_block_bands` + `_frames`（蓝框 + 中文标题）；A3 自适应 | 555 三框、LED 两框 |
| 13 | 跨块网只剩网络标签 | A* 失败无兜底 | 通道路由 `_detour_path` → L 形 `_l_path` → dogleg；只避符号本体 | 555 0 label / 67 wire |
| 14 | 「折弯」评分恒为 0 | 占位实现未实现 | 端点图统计垂直共享端点 | LED 4、555 23 |
| 15 | 连接器竖排、文字压引脚 | 被当纯电源件旋转 90° | 停靠到信号伙伴附近并强制 0°；文字上下居中 | 图面可读 |
| 16 | 候选布局「修复轮次」丢选项 | 重发射时按默认参数 | `_ENGINE_OPTIONS` 按引擎名取选项 | 复现稳定 |
| 17 | 短路的图拿到最低几何分 | 评分不含电气合法性 | 候选闸门：网表 mismatch +10000 并淘汰 | 加法器被判 fail（诚实） |

---

## 6. 遗留问题与风险（按优先级）

### 6.1 P0 — 加法器（密集多单元 + 多连接器）网表短路 ⛔

- **现象**：同一句提示词重新生成时，五个布局候选全部出现 `V040/V041`（两次复现分别为 8 处与 9 处 mismatch；早期一次 13 处），ERC 14~16 条；`status=fail`。
- **复现**：
  ```bash
  PYTHONPATH=src python -m nl2board.cli run "用基础门电路电路芯片搭建一个加法器" --backend mcp
  # 观察：layout engine=classic（五候选被闸门判负），09_report.json verify 8 处 error
  ```
- **证据**：`runs/20261201-201548-…/07_netlist_check.json`、`05_erc_diagnostics.json`；典型症状是出现一个同时含 `GND` 与多个信号的巨型网。
- **已排查**：
  - 不是网表回读误报（ERC 同向）；
  - 不是电源符号重复（`_strip_power_symbols` 生效）；
  - 与布局无关（五个引擎都失败）；
  - 与「多单元 `unit` 混用」相关（U1/U2/U3 的电源单元与信号单元同时存在）。
- **当前假设**：发射器在「同一 ref 的多个 unit 紧邻 + 连接器引脚扇出」时，stub 端点落在同一坐标，导致两条不同网在端点处被 KiCad 判为同一网（视觉上像共用引脚）。
- **下一步（建议顺序）**：
  1. 在 `emitter` 里为每个 pin stub 端点加断言：同一坐标不得被两个不同网使用（发射期即报错，而不是等网表）；
  2. 对多 unit 元件，按 unit 分组布局（同 ref 的 unit 间距 ≥ 2 格），避免电源单元的 VCC/GND 与信号单元引脚同坐标；
  3. 修复后把「加法器」加入回归脚本，作为 P0 验收。
- **验收标准**：`verify` 0 error、ERC 0 error、`status=pass`（允许排版 warning）。

### 6.2 P1 — 串联链仍是 L 形（美观）

- 现状：块内是「一行排开」，R+LED 两件必然一横一竖；`_VERTICAL_CHAINS` 已有雏形（`_series_chain`、`_place_chain`、`_forced_rot`）但默认关闭，原因是链内布线与电源符号仍会绕体。
- 下一步：给串联链写**专属布线路由**（链内相邻引脚直连、电源符号只放链两端外侧），再打开开关。
- 验收：LED 图从 +5V 到 GND 是一条直线、0 折弯、0 label。

### 6.3 P2 — 连接器方向与长扇出

- 现状：连接器停靠是候选之一，但加法器最终仍选「不停靠」，导致 5 条输入线横穿主电路区。
- 下一步：把「接口网」当第一类公民——先布接口网并预留竖直 lane，再让内部网避让（当前 lane 已有但未成为胜者）。
- 验收：加法器接口线不跨越主电路功能块。

### 6.4 P3 — 视觉审查的定位

- 现状：已禁止它裁决连通性，但排版类 error 仍会阻塞（`status=fail`）。
- 下一步：把视觉审查降级为**建议器**（只产 warning），`status` 只由确定性检查决定；报告里保留视觉意见。
- 验收：同一张图不会因审美偏好 pass/fail 抖动。

### 6.5 P4 — ELK 依赖 Node

- 现状：`tools/elk/` 需要 `node` + `elkjs`；候选失败会回退 classic（不会崩）。
- 风险：助教机器没有 Node 时只能跑 classic；需在 README/报告说明「可选依赖」。
- 建议：把 `tools/elk/node_modules` 排除出仓库（当前已 gitignore），首次运行 `npm install` 有明确提示。

### 6.6 P5 — PCB 阶段完全未开始

- 现状：`pcbcalc.py` 只有设计规则与计算器；没有 `.kicad_pcb` 生成、没有 `pcb drc`、没有 Gerber。
- 下一步见 §7。

### 6.7 P6 — 需求偏差需在报告中说明

见 §1.6（KiCad 版本、脚本接口、BOM 阶段）。

---

## 7. 后期规划（到 W8 交付）

### 7.1 阶段 A：稳定性（1–2 天）

| 任务 | 对应需求 | 验收 |
| --- | --- | --- |
| 修 §6.1 加法器短路 | 基础五步 | 加法器 `status=pass`，回归脚本三例全绿 |
| 建立回归脚本 `scripts/regress.sh` | 过程/报告 | 一条命令跑 LED/555/加法器 + 单测，输出 pass/fail 表 |
| 补 CLI 修改入口 `run --seed runs/<id>/02_design.json --instruction "..."` | 基础五步⑤ | 与网页 `/api/modify` 等价，便于录屏与回归 |
| 视觉审查降级为建议 | 报告/答辩 | `status` 只由确定性检查决定 |

### 7.2 阶段 B：进阶补齐（3–5 天）

| 任务 | 对应进阶 | 验收 |
| --- | --- | --- |
| 原理图→PCB：`create_board_from_schematic` + 元件摆放 + 简单布线 | 自动布局布线 ★★★★ | 生成 `.kicad_pcb`，`pcb drc` 0 error（或记录违规） |
| PCB DRC 闭环：跑 DRC → 读报告 → 改参数/改布局 → 再跑 | DRC 闭环 ★★★ | 至少 2 轮闭环，违规数下降并留日志 |
| 多 Agent 显式三角色：需求分析 / 设计 / 审查（独立会话 + 共享 IR） | 多 Agent ★★★★ | 三角色各自产出与审稿记录，失败案例可复现 |
| 仿真评测（可选）：ngspice 或 KiCad 仿真导出 | 仿真 ★★★★★ | 至少 1 个电路（如 555）输出波形/频率并比对理论值 |

### 7.3 阶段 C：交付物（2–3 天）

| 交付物 | 内容 | 验收 |
| --- | --- | --- |
| 设计报告 | 需求分析、架构、Prompt 设计、实验数据（评分/ERC/网表）、失败案例（§6） | 20 页左右，图表来自 `experiments/` 真实输出 |
| 演示视频 3–5 分钟 | 输入一句话 → 网页生成 → 打开 KiCad → 修改指令 | 全程真实录屏，不剪辑关键步骤 |
| 答辩 PPT | 问题、方案、数据、失败、下一步 | 5 分钟能讲完 |
| README 定稿 | 本文 + 截图 + 复现命令 | 助教 5 分钟跑通 |

### 7.4 建议的验收顺序

1. 单测 + 三例回归全绿；
2. 网页端从零生成一次并打开 `.kicad_sch`；
3. 录制视频（避免临场翻车）；
4. 报告与 PPT（数据全部从 `runs/` 与 `experiments/` 取）。

---

## 8. 工作历程（可追溯）

### 8.1 里程碑与提交对照

| 日期 | 里程碑 | 验证 | 提交 |
| --- | --- | --- | --- |
| 11-20 | 环境勘察、路线定型（不驱动 GUI，CLI 当裁判） | demo ERC/DRC 0 | — |
| 11-20 | 发射器 spike：S 表达式 + 符号库降级 | 手写 LED IR → ERC 0 | — |
| 11-20 | MVP 流水线（schema/validate/llm/prompts/emitter/render/review/html） | LED 端到端 pass | `299c598` |
| 11-20 | 布局/布线重写（连接性 BFS + A* + 网表回读） | LED 0 折弯、555 pass、网表 0 | `299c598` |
| 11-20 | 网页应用 + `.env` + 修改指令 | HTTP 冒烟 + 生成/修改 pass | `299c598` |
| 11-23 | 多单元 74 系列 + 密集布局 + 电源分区 + V019 | 加法器 18 元件 pass；11 单测 | — |
| 11-23 | 簇内聚 + 四项布线优化 + 一键启动脚本 | 加法器 pass、555 ERC 0；启动脚本 SmokeTest 200 | `ba417d5`、`6d47ef0` |
| 11-27 | plan 模式 + KiCAD-MCP-Server 后端 + kicad-happy + 三态 | 计划评审；LED/555 走 MCP pass | `934e351` |
| 11-27 | pcbcalc（线宽/阻抗/叠层/12 条检查单） | 22 单测 | `934e351` |
| 11-27 | 功能区方框 + 中文标签 + A3 自适应 | 555 三框、LED 两框；ERC 0 | `b5909c0` |
| 12-01 | ELK 布局探针 + 度量 + 候选取优接入流水线 | LED elk 82、555 classic 787、加法器 elk-flat 1300 | `b2c80ca`…`0a1e447` |
| 12-01 | 连接器停靠候选 + 审查器连通性归位 + 折弯代价 24 | 555 交叉 6→3；审查误报消除 | `ca5b308`、`23c2b48`、`4cc8d66` |
| 12-01 | 折弯度量修正 + ≤4 元件走 classic + 端口 FIXED_ORDER + 候选闸门 | 22 单测；加法器暴露短路（闸门判 fail） | `362f6dc`…`f5f7d8f` |
| 12-04 | **README 重写为交接文档**（需求对照/进度/遗留/规划） | 本文自检：22 单测 + 三例状态与产物核对 | 本文提交 |

### 8.2 关键决策与教训（答辩可直接用）

1. **不驱动 GUI**：KiCad 原理图没有稳定进程内 API，驱动 eeschema 无法回归；改为「文本发射 + CLI 裁判」，才能做到 100+ 次运行可回溯。
2. **LLM 只写 IR**：模型不碰坐标与 S 表达式，把幻觉限制在「选型/引脚名」，再用符号库做真值校验。
3. **连通性只认网表**：视觉模型曾被「导线靠近电源符号」骗到判错；现在连通性由网表回读裁决，视觉只评美观。
4. **布局不赌单一路线**：手写 placer 与 ELK 的失败方向相反（一个太挤、一个太散），所以并排出图、确定性评分取优，且候选必须通过网表闸门。
5. **指标要先自证**：「折弯」项曾恒为 0，评分看起来在跑其实少了一项；每个指标都要验证「非零且随图变化」。
6. **局部补丁会互相抵消**：11-20 到 11-27 的布局修改中，多次出现「修好 A、弄坏 B」；根因是缺少全局目标与回归集，这也是转向多候选的原因。

### 8.3 失败案例（报告素材）

| 案例 | 现象 | 结论 |
| --- | --- | --- |
| 首次 555 生成 | 8 元件但只有 label 拼接、线穿器件体 | 布局与布线必须解耦成两个阶段 |
| 多单元加法器（11-23） | 电源单元被甩到左下角成孤岛 | 纯电源件必须有独立的停靠策略 |
| 视觉审查误报（12-01） | C2 被判「接错电源」，实际网表 0 差异 | 连通性不能交给视觉模型 |
| 加法器重生成（12-01） | 五候选全部网表短路 | 密集多单元拓扑仍发射器缺陷（§6.1） |
| ELK 首版 | 元件与框图错位 230mm | 居中平移必须在生成 body 之前 |
| FIXED_SIDE 端口序号 | index 被忽略，两个方向输出相同 | 只有 `FIXED_ORDER` 尊重端口顺序 |

---

## 9. 目录与产物

```
nl2board/
├─ README.md                 # 本文（交接单一事实源）
├─ pyproject.toml            # 包定义与 console_script
├─ .env.example              # 配置模板（.env 已 gitignore）
├─ start.bat / start.ps1 / start.sh
├─ src/nl2board/             # 28 个模块（见 §4.5）
│  ├─ knowledge/blocks.json  # 积木库（LED、去耦、复位、晶振、LDO、MCU 最小系统）
│  └─ web/index.html         # 单页应用
├─ tests/                    # 22 个单元测试
├─ experiments/              # 布局/度量/调参实验脚本（薄壳）
├─ examples/                 # 手写 IR 示例（led_5v.json）
├─ docs/                     # 外部仓库评估、证据材料
├─ tools/                    # 未入库：KiCAD-MCP-Server、elk（按需安装）
└─ runs/<run_id>/            # 每次运行的完整产物（gitignore）
```

单次运行产物：

```
runs/<run_id>/
├─ preview.html                # 单次运行报告（网页同款）
├─ schematic.kicad_sch         # 生成的原理图（可一键打开）
├─ schematic.classic.kicad_sch # 各候选（auto 模式）
├─ schematic.elk.kicad_sch / .elk-flat. / .elk-dock. / .elk-ports.
├─ schematic.pdf / .png / svg/
├─ netlist.net / bom.csv
├─ 00_symbol_catalog.txt       # 本次检索到的符号与权威引脚表
├─ 01_plan.json / 01_plan_review.json
├─ 01_design_attempt*.json / 02_design.json
├─ 03_review_netlist.json
├─ 05_erc_diagnostics.json
├─ 06_review_visual.json
├─ 07_netlist_check.json       # IR 与导出网表的逐网比对
├─ 08_analyzer*.json           # kicad-happy 分析
├─ 09_report.json              # 汇总（含 layout 引擎与各候选分数）
├─ llm_calls.jsonl             # 每次调用与 token 用量
└─ manifest.json
```

---

## 10. 命令速查

| 命令 | 作用 |
| --- | --- |
| `nl2board doctor` | 检查 Python / kicad-cli / 符号库 / PyMuPDF / API key 来源 |
| `nl2board run "..."` | 完整流水线，产物在 `runs/<时间戳-描述>/` |
| `nl2board run "..." --layout auto`（或 `classic` / `elk`） | 布局引擎选择（默认 auto） |
| `nl2board run "..." --backend auto`（或 `mcp` / `cli`） | ERC/渲染后端 |
| `nl2board run "..." --no-plan` | 跳过计划阶段（调试） |
| `nl2board run "..." --no-review` | 跳过两轮审查（调试） |
| `nl2board run "..." --mode free` | 关闭积木提示（消融实验） |
| `nl2board emit design.json` | 只把已有 IR 发射成原理图 |
| `nl2board web --port 8765` | 启动本地网页应用 |
| `nl2board pcbcalc --current 2 --temp-rise 10` | IPC-2221 线宽 |
| `nl2board pcbcalc --impedance 50 --height-mil 6` | 微带阻抗 |
| `nl2board pcbcalc --stackup --layers 4` | 叠层与建议线宽 |
| `nl2board pcbcalc --rules` | PCB 设计检查单 |
| `nl2board list` | 列出历史运行 |

测试与实验：

```bash
PYTHONPATH=src python -m unittest discover -s tests
PYTHONPATH=src python experiments/compare.py      # 黄金集 A/B
PYTHONPATH=src python experiments/best.py <design.json> <out.kicad_sch>   # 两引擎算分取优
PYTHONPATH=src python experiments/tune_elk.py     # ELK 参数网格
PYTHONPATH=src python experiments/metrics.py <schematic.kicad_sch>   # 单图几何指标
```

---

## 11. 配置

所有配置在 `nl2board/.env`（已 gitignore）：

| 变量 | 说明 |
| --- | --- |
| `LLM_API_KEY` | API key（必填） |
| `LLM_BASE_URL` | 默认 `https://api.deepseek.com`，可指向任意 OpenAI 兼容接口 |
| `LLM_MODEL` | 默认 `deepseek-flash` |
| `KICAD_CLI` | 可选，手动指定 `kicad-cli` 路径 |
| `KICAD_SYMBOL_DIR` | 可选，手动指定符号库目录 |
| `KICAD_MCP_DIR` | 可选，默认 `tools/KiCAD-MCP-Server` |
| `KICAD_PYTHON` | 可选，MCP 的 Python 桥解释器（默认 `F:\KiCard\bin\python.exe`） |
| `NL2BOARD_ELK_SPACING` | 可选，`node,layer` 覆盖 ELK 间距 |
| `NL2BOARD_ELK_OPTS` | 可选，JSON 覆盖 ELK 选项 |
| `NL2BOARD_ELK_PORTS` | 可选，ELK 端口排序策略（`FIXED_ORDER` 二次布局开关） |
| `NL2BOARD_ANALYZER` | 可选，覆盖 kicad-happy 分析器路径 |
| `NL2BOARD_TURN_COST` / `NL2BOARD_WIRE_COST` | 可选，A* 折弯/线长代价 |

外部工具：

- **KiCAD-MCP-Server v2.9.0**：`tools/KiCAD-MCP-Server`（未入库），`npm install && npm run build`；Python 桥依赖装入 `F:\KiCard\bin\Lib\site-packages`。250 个工具，本仓库用 `run_erc` / `get_schematic_view` / `export_netlist`。
- **ELK**：`tools/elk`（未入库），`npm install elkjs@0.12.2`；`layout.js` 供 `elk.py` 调用。
- **kicad-happy 分析器**：工作区 `.agents/skills/kicad/scripts/analyze_schematic.py`（纯标准库）。

---

## 12. 参考资料、致谢与 AI 使用申报

### 12.1 参考资料

- KiCAD-MCP-Server：<https://github.com/mixelpixx/KiCAD-MCP-Server>
- 知乎《KiCad MCP + plan 模式》：<https://zhuanlan.zhihu.com/p/2068000857023583744>（正文需登录，仅作思路参考）
- KiCad CLI 文档：<https://docs.kicad.org/9.0/en/cli/cli.html>
- ELK layered：<https://eclipse.dev/elk/reference/algorithms/org-eclipse-elk-layered.html>
- netlistsvg：<https://github.com/nturley/netlistsvg>
- Weave（原理图生成流水线）：<https://arxiv.org/abs/2607.03835>
- Schemato（LLM 画原理图评测）：<https://arxiv.org/abs/2411.13899>
- tscircuit：<https://github.com/tscircuit/circuit-json-to-kicad>
- IPC-2221 / IPC-2141（线宽与阻抗公式）

### 12.2 致谢

符号库格式参考 KiCad 官方文档与 `kicad-cli` 行为；布局/布线思路参考 ELK layered、netlistsvg 的超边拆解与 SPAR 的 A* 迷宫布线；MCP 路线参考 KiCAD-MCP-Server 与知乎文章；PCB 流程参考 `kicad-pcb-design` 技能（仅吸收流程与数值方法，未拷贝代码）。

### 12.3 AI 使用申报（按课程要求）

- **模型**：DeepSeek（`deepseek-flash`），通过 `.env` 配置的 API 调用。
- **由 AI 生成的产物**：本仓库大部分 Python 代码、提示词、README 与报告草稿由 AI 编程助手（DeepSeek Harness）在人工指令下生成；电路设计的「正确性」由 `kicad-cli` ERC、网表回读与单元测试验证，不由模型自证。
- **人工负责的部分**：需求裁剪、验收标准、每次改动是否合入的判断、以及所有「为什么这样做」的决策（见 §8.2）。
- **未使用**：未拷贝往届仓库（`old/`、`pcb-agent/` 全程未读）；外部仓库仅参考思路并在此注明。
