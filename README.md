# nl2board — 自然语言生成 KiCad 原理图

> **这是课程大作业「AI Agent 电路板设计」的实现仓库，也是一份可直接交接的工程说明。**
>
> | 项 | 值 |
> | --- | --- |
> | 交接状态 | 原理图门禁、PCB 审计/评审、多会话并行与“单轮气泡”均已落地；最新 BQ24295 run 原理图 0 错误，PCB 仍有 2 个网络未布通，详见 §2.3.1 |
> | 最后更新 | 2026-12-09 |
> | 分支 / 最新提交 | `dev`；本轮提交见文末变更记录；`main` 未读写 |
> | 验证基线 | `python -m pytest tests -q -p no:cacheprovider --basetemp=.pytest-tmp` → **136 passed**（danger-full-access 下运行） |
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

固定 IR 回归现为 62 项全绿；真实方波 LLM 流程也已完成，计划通过、ERC 0、网表 0 mismatch。当前 `status=warning` 保留视觉排版建议及输出负载/旋钮耦合提示；推进 §7 前先阅读 §2.2 的排错时间线和 §6 的风险。

若 8765 端口仍由之前启动的 Python 服务占用，代码修改不会热加载。更新后在仓库根目录执行
`start.bat -Reload -NoBrowser`（或 `powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -Reload -NoBrowser`），
再从网页验证；不要误把旧服务生成的结果当作新代码的验证。启动后先访问 `GET /api/health`，
确认 `features.events=true` 才是含「智能体轨迹」的新版本。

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
| 基础功能 | 40 | 五步走通，输入需求能产出可用原理图 | 见 §1.2；LED/555 可复现，历史加法器 IR 回归通过 | 完整 LLM 端到端仍需复验 |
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

## 2. 当前进度快照（2026-12-09）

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
| 网页应用 | ✅ | 多会话并行 / 单轮可折叠气泡（日志·轨迹·结果）/ 上下文与文本引用 / 修改指令 / 历史 / Prompt trace |
| PCB 布局布线 | ⚠️ | `src/nl2board/pcb.py` + `tools/kicad_pcb/build_board.py`：真实库封装、按功能组逐行摆放（75mm 换行）、0.5mm 网格 A* 双层布线（换层 via）。LED 板 DRC 全 0；555/加法器仍有残留（多次运行有 ±1 抖动），见 2.3 |
| PCB DRC 闭环 | ⚠️ | `kicad-cli pcb drc --format json` 解析 `violations`+`unconnected_items`，写 `10_pcb.json`、出 `pcb.png`/`pcb3d.png`；尚不能自动回灌修复 |
| 多 Agent 三角色 | ⚠️ | 已有四个审查者，但未拆成显式三 Agent |
| 仿真评测 | ❌ | 未开始 |

### 2.2 最近一次验证（2026-12-04，KiCad 10）

| 用例 | 引擎/评分 | ERC | 网表回读 | 两轮审查 | `status` | 产物 |
| --- | --- | --- | --- | --- | --- | --- |
| 5V LED | classic 单引擎 | 0 | 0 差异 | pass / pass | `pass` | `runs/20261201-201830-…/` |
| NE555 1Hz | classic 885（elk 1015 / elk-flat 983 / elk-dock 1015 / elk-ports 1015） | 0 | 0 差异 | pass / pass | `pass` | `runs/20261201-201844-…/` |
| 1 位全加器 | classic（五候选都被闸门判负） | 14 | **8 处 mismatch** | — | **`fail`** | `runs/20261201-201548-…/` |
| 可调方波发生器 | classic 1018（ELK 候选因 mismatch 淘汰） | 0 | 0 mismatch | pass / warning | `warning` | `runs/20261204-205637-…/` |

复现命令：

```bash
PYTHONPATH=src python -m nl2board.cli run "5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯" --backend mcp
PYTHONPATH=src python -m nl2board.cli run "用 NE555 做一个 1Hz 闪烁的 LED，5V 供电，占空比接近 50%" --backend mcp
PYTHONPATH=src python -m nl2board.cli run "用基础门电路电路芯片搭建一个加法器" --backend mcp
```

> LED / NE555 行是 12-01 的基线记录；方波行是 12-04 的真实 LLM 全流程。该次计划与网表审查通过，ERC 为 0、网表回读为 0 mismatch；总状态为 warning，因为视觉审查有 4 条排版建议，网表审查也提示输出未缓冲、频率与占空比存在耦合。最新确定性回归为 44 tests OK；网页生成/打开/修改 API 仍由固定 LED IR 离线验证。

#### 2026-12-04 方波请求排错时间线

| run | 现象 | 根因与处理 |
| --- | --- | --- |
| `20261204-191844`、`200327`、`201334` | planner JSON 解码失败（不同 run 报错位置不同） | 响应以 `finish_reason=length` 截断；LLM 客户端现对空/非空截断响应递增 `max_tokens` 重试（最多 64,000），planner 对结构无效的 JSON 再附解析错误重试。截断响应不缓存。 |
| `20261204-202006` | planner 通过，但发射网表有 3 处电源短路 mismatch | 固定电源支线可能跨过异网支线。普通电源 pin 改为在 pin-stub 端点直接放电源符号/PWR_FLAG，避免额外几何支线；同一电源网的 power-only bus 仍单独处理。 |
| `20261204-204238` | 不再有 JSON 错误，但只生成 4 个被动件，计划评审失败，结果不能实现振荡/调节 | 中文需求词未映射到 KiCad `Timer:NE555P` / `Device:R_Potentiometer`，提示词目录因此漏掉可用元件；补齐检索映射。计划生成/评审失败现在会停止后续绘图，不会再把不完整前端当作可交付原理图。 |
| `20261204-204804` | 计划和网表审查通过，发射器报 `R3:1` 与 `J2:2` 在 `(63.5, 101.6)` 冲突 | 这是连接器 pin-stub 终点与另一 pin 的坐标重叠，可通过调整 stub 解决；旧流程在 stub 分离前先拒绝。现先分离不同网络的 stub，再做硬冲突检查。 |
| `20261204-205637` | 完整流程结束并生成原理图 | 15 个元件、11 个网络；计划通过，Classic 候选胜出，ERC 0 error、网表 0 mismatch、几何分析 0 issue。最终状态为 `warning`，限制见下方。 |

### 2.3 PCB 阶段基线（2026-12-05，已验证页面展示）

| 用例 | 封装/网 | 走线 | DRC violations | error | unconnected | 3D 预览 |
| --- | --- | --- | --- | --- | --- | --- |
| 5V LED | 3 / 3 | 13 | 0 | 0 | 0 | `runs/_pcb_led/pcb3d.png` |
| NE555 1Hz | 10 / 7 | 117 | 3 | 2 | 2 | `runs/_pcb555/pcb3d.png` |
| 1 位全加器 | 10 / 10 | 189 | 14 | 10 | 6 | `runs/_pcb_adder/pcb3d.png` |

生成命令：

```bash
PYTHONPATH=src python -m nl2board.cli pcb --design runs/<run>/02_design.json --out runs/_pcbX
# 或让 CLI 全流程顺带出板：
PYTHONPATH=src python -m nl2board.cli run "<需求>" --pcb
```

已知限制：网格 A* 只在 pad 周围留 0.4mm 边距、走线净空 0.45mm，密集板（555/加法器）仍会留下 `clearance`/`track_dangling` 与少量未连网；`_relax()` 力导向布局已写但未启用（会重叠）。PCB 尚未进入 HTML 报告与多候选评分。

复跑命令（PowerShell，`--fresh` 禁用 LLM 缓存）：

```powershell
$env:PYTHONPATH = 'src'
python -m nl2board.cli run '做一个产生方波、可调节幅值、频率和占空比的电路发生器' --fresh
```

完整产物目录：`runs/20261204-205637-做一个产生方波-可调节幅值-频率和占空比的电路发生器/`，其中 `schematic.kicad_sch`、`preview.html`、`prompt_trace.jsonl`、`01_plan.json`、`01_plan_review.json`、`03_review_netlist.json`、`06_review_visual.json`、`07_netlist_check.json` 和 `erc.json` 可用于复核。该次调用 9 次 LLM 请求，耗时约 457 秒。

#### 本轮代码变更索引

| 文件 | 变更 | 对应验证 |
| --- | --- | --- |
| `src/nl2board/llm.py` | 检查 `finish_reason=length`；空/非空截断都按预算翻倍重试（上限 64,000），不缓存截断结果；保留 prompt/usage/截断状态 trace | `tests/test_llm.py` 连续截断后完整响应回归 |
| `src/nl2board/planner.py`、`pipeline.py` | planner JSON 错误附反馈重试；计划评审响应严格校验；计划生成失败或两轮评审未通过时停止，不再继续画图 | `tests/test_planner.py` 覆盖 JSON 重试、评审不可用和无效 payload fail-closed |
| `src/nl2board/prompts.py` | 方波、振荡、频率、占空比、幅值等中文词检索 555/电位器符号；提示模型不得无依据声称 0–VCC 或旋钮完全独立 | `tests/test_prompts.py` 检查实际目录包含 `Timer:NE555P`、`Device:R_Potentiometer` |
| `src/nl2board/emitter.py`、`router.py` | 先分离不同网络的 stub 再做硬坐标检查；普通电源符号/PWR_FLAG 直接锚定在 pin-stub 端点；栅格扩到页边距，右/下界保持不变 | `tests/test_emitter.py` 增加 stub 终点碰 pin 回归；真实方波 emitter 网表 0 mismatch / ERC 0 |
| `tests/` | 保留 LED、NE555、历史加法器、多单元及连接器确定性 IR；覆盖 LLM 截断、提示词检索、计划门禁和 pin-stub 碰撞 | `PYTHONPATH=src python -m unittest discover -s tests -v` → 62 tests OK |

**warning 的含义及剩余限制**：这是已生成的可调 NE555 方波电路，不是 JSON/发射失败。CLI 对 `warning` 状态返回退出码 1；本次确定性检查仍全部通过。网表审查提醒：输出没有缓冲，低阻负载会使幅值下垂；频率与占空比的调节互相影响；二极管压降会令极限频率/占空比偏离估算。不能把当前设计宣传为保证 `0–5V` 或频率/占空比完全独立。视觉审查另有 4 条排版建议：定时线跨功能框、+5V 符号靠近定时线、NE555 引脚名拥挤、网络标签重复。需要输出带载/严格 0–5V 或独立调节时，应先加入合适缓冲/重新设计定时网络，再以仿真和实测验收；当前尚未做 SPICE 仿真。

### 2.3.1 2026-12-08 变更：原理图门禁、PCB 审查、清理与遗留

#### 原理图门禁（pipeline.py / review.py / prompts.py / html.py）

- 视觉审查不再 advisory：`review_visual` 的 `error` 直接阻断；无 evidence 的错误仍会降为 warning（防空口说）。
- 视觉 warning 会作为改进项进入返工；模型改不动时记 `visual_notes` 并接受，避免死循环。视觉审查调用失败/超时不再当通过，status 至少为 warning。
- 确定性错误未清零时：不导出 PDF/PNG/SVG/网表/BOM、不画 PCB，`artifacts.withheld="schematic-not-clean"`，HTML 只显示错误报告。
- `REPAIR_SYSTEM` 重写：逐条 issue、修根因、保持 refdes 与电气意图、禁止删网/删器件掩盖、输出完整 JSON。
- 新增 `tests/test_gate.py`、`tests/test_review.py` 回归门禁判定与“失败不展示”。

#### PCB 审计 + 专家评审（pcb_audit.py / pcb_review.py）

- `pcb_audit.py`：JLC 2 层工艺规则、电源线宽预算、封装/引脚映射、孤岛网络、去耦距离、板边/安装孔/丝印/庭院等 A1xx 检查。
- `pcb_review.py`：P0/P1/P2 分级、证据强制、12 项 checklist、score/blocking；离线时也 fail-closed。
- 门禁：PCB `drc.errors>0`、`unconnected>0` 或 review `blocking=true` 时 `pcb_hidden=true`，删除 `pcb.png/pcb3d.png`，只保留 `.kicad_pcb`、DRC、audit、review 作为证据；HTML 不再展示未通过板图。

#### 最新验证（20261208-201822，seed=163842 的 `02_design.json`）

| 项 | 结果 |
| --- | --- |
| 原理图 | classic 候选网表 0 mismatch / ERC 0；`schematic_clean=true` |
| 视觉审查 | 1 次，7 条 warning，无 error；adoptions=1 |
| PCB | 18 封装、153 走线；DRC 3 unconnected（VBUS/+3V3 细间距逃逸失败） |
| PCB 审查 | audit 80/100；review 68/100、verdict=fail、12 条 issues、blocking=true |
| 交付 | `status=fail`；`pcb_hidden=true`，报告不显示板图 |

#### 为什么 180035 返工 3 轮仍有“确定性错误”

不是模型能力问题，而是 **classic 发射器/路由器** 的问题：

1. 第 1 轮后 `05_repair0_diagnostics.json` 只剩 `V033` warning，设计 IR 已没有 error；但 `07_netlist_check.json` 仍有 5 条 `V040/V041`。
2. 这 5 条是经典 Router 把 `R3:1/R4:1/U1:1/U1:16` 并网、并漏掉 `C2/C4/U1:10/U2:1/U2:3` 等网，属于 **画线短路/漏连**，不是 JSON 里的连接错误。
3. 返工只让 LLM 改 design JSON，LLM 不掌握坐标与走线，所以 `16→14→14→14` 三轮无进展；模型输出本身是合理且稳定的。
4. 修复在代码侧：`auto` 模式保留 `labels` 候选（每个 pin 一个网络标签，不做几何互连），并让 `Router(isolate_nets=True)` 把异网已用 cell 当硬障碍、`_path_clear` 检查异网 pin/铜线。修复后同一 design 的 classic 候选为 30 走线 / 0 mismatch / 0 ERC，201822 直接选中 classic。

#### 网页原理图预览失败

- 根因：运行详情页无条件写 `<img src="{base}schematic.png">`；被门禁拦截、缺 PNG 或旧 run 无 `run_id` 时，浏览器只显示破图。
- 修复：`webapp /api/run/{id}` 回填 `run_id`；`web/index.html` 给 img 加 `onerror="schImgFailed(this)"`，自动改用 `svg/schematic.svg`，仍失败则显示说明与 SVG/PDF 入口，不再出现破图。

#### 清理

- 删除 126 个 `pytest-cache-files-*` / `tmp*` 目录，以及 `.edge*`、`.nl2board-elk-*`、`.tmp_*`、`.probe*` 等临时物；nl2board 根目录不再有 pytest/tmp 目录。

#### 测试与已知环境限制

- `python -m pytest tests -q --basetemp=.pytest-tmp` → **133 passed**（2026-12-08 路线 B 之后；danger-full-access 下运行）。
- PCB 未布通是当前唯一实质遗留：0.5mm pitch QFN/USB-C 在 2 层板上无逃逸通道，需 4 层、via-in-pad 或人工补线；当前按门禁隐藏板图，不冒充可投产。

### 2.3.3 2026-12-08 修复：修改任务因模型 JSON 信封/多余花括号而整次失败

**现象**：网页“修改任务”在 BQ25895 请求上直接报 `PipelineError: model kept returning empty/invalid JSON`；4 次调用里 1 次 `finish_reason=length`，另外两次设计修复返回的 JSON 分别以 `}},"blocks_used":...}` 结尾、或以 `{"type":"json_object","spec":...}` 开头。

**根因**：模型输出的是完整设计，但（a）复制当前 design 时多写了一个 `}`，把 `blocks_used` 挤到根对象外；（b）把 API 的 `response_format` 信封误当成业务对象写进内容。旧 `repair_json_text` 用“第一个 `{` 到最后一个 `}`”切片，尾随垃圾一起进入 `json.loads`，三次修复全部被判非法。

**修复**：

- `llm.py` 新增 `_balanced_objects()`：用花括号栈提取完整的顶层对象，忽略根对象后的多余 `}`；按“是否含 spec+ir、长度”优先选择设计对象。
- `llm.py` 新增 `_unwrap_design()`：识别 `{"type":"json_object","spec":...,"ir":...}` 与 `{"design":{...}}` 信封，剥掉外壳；普通 review/plan JSON 不受影响。
- `prompts.py` 的 `REPAIR_SYSTEM` / `MODIFY_SYSTEM` 明确要求“设计对象必须在顶层，禁止信封、禁止根对象后再写任何键”。
- 新增 `tests/test_json_repair.py`（4 例）：多余 `}`+根外 `blocks_used`、`type=json_object` 信封、正常设计、review JSON 不被误改。

**回归验证**：用失败 run `20261208-222734` 的真实 trace 回放，两次畸形修复回复都能解析为 29 个元件、18 个网络、`validate` 0 error 的设计；`apply_change` 第一次修复即返回，不再耗尽重试。全量 `pytest` **133 passed**。

### 2.3.2 2026-12-08 路线 B：模型给“布局/布线意图”，代码负责几何

大模型不擅长直接给出可靠的坐标与走线路径；让它写 `x/y` 和线段，结果是大量重叠、短路和无法收敛的返工。路线 B 把职责切开：

- **模型只写意图**：功能块顺序、器件靠近/靠边/禁布区/固定位置、哪些网络先布/走哪层/多宽。
- **代码负责合法性**：编译成硬约束/软代价，由确定性的 placer、Router、DRC 兜底；非法 hint 只记 warning，不让整次运行失败。

`ir.layout` 示例（所有字段可选）：

```json
{
  "flow": "left-to-right",
  "blocks": [
    {"name": "USB 输入", "order": 1},
    {"name": "充电管理", "order": 2}
  ],
  "constraints": [
    {"type": "edge", "ref": "J1", "side": "left"},
    {"type": "near", "a": "C2", "b": "U1", "max_mm": 8},
    {"type": "keepout", "x": 70, "y": 10, "w": 20, "h": 15},
    {"type": "fixed", "ref": "R1", "x": 60, "y": 60, "rot": 90}
  ],
  "nets": {
    "VBUS": {"route_first": true, "layer": "F.Cu", "width_mm": 0.4},
    "+3V3": {"route_first": true, "layer": "B.Cu"}
  }
}
```

| 意图 | 执行位置 | 行为 |
| --- | --- | --- |
| `blocks.order` | `layout.Placer._intent_order` / `Board.place` | 按块重排元件组，不改变电气连接 |
| `fixed` | 原理图 `_finish` / PCB `_apply_placement_intent` | 直接落位；PCB 上与已有器件重叠则整条回退并记 `intent_failures` |
| `edge` | 原理图 `_finish` / PCB 可选 | 原理图把块移到页边；PCB 默认**跳过**（移动已布线连接器会改变所有焊盘逃逸，实测会短路），需 `NL2BOARD_ALLOW_PCB_EDGE=1` 强制 |
| `near` | 两处 `_finish` / `_apply_placement_intent` | 超距时把对方移到附近；会重叠则回退并记录 |
| `keepout` | 原理图 `_finish` / PCB `_build_grid` | 放置时挪开；PCB 布线栅格直接封锁该矩形 |
| `nets.route_first` | `Board.route` | 提前布该网络，避免被大网堵死 |
| `nets.layer` | `Board._route_leg` | 优先尝试指定层组合，不硬禁止换层 |
| `nets.width_mm` | `Board._width` | 与 IPC 电流预算取 max，再夹到 0.15–0.4mm |

**反馈闭环**：`intent_failures` 会出现在 `pcb_result`、`report["gate"]`、`pipeline_info["pcb"]` 和网页“布局/布线意图未满足”卡片中；repair prompt 允许模型改 `layout`，但不允许改坐标/走线。下一轮可据此换一种 hint，而不是盲目重画。

**验证**：

- 新增 `tests/test_layout_intent.py`（9 用例：解析、roundtrip、非法项 warning、fixed 坐标、near 距离、block order、非数字 rot、未知端点）。
- LED 集成：`fixed R1=(60,60)` + `near D1≤12mm`，KiCad Python 实际构建成功，0 unrouted，`intent_failures=[]`。
- BQ24295 seed + 4 块顺序 + 2 条 near + 2 条 edge + VBUS/+3V3 优先：18 封装、19 段成功布线、0 unrouted；两条 near 因会重叠被回退、edge 在 PCB 默认跳过，2 处细间距未通仍是 2 层工艺限制，与意图机制无关。

**边界**：意图是“建议 + 可回退”，不是“模型对几何负责”；PCB 的 edge 因布线安全默认关闭。要让 0.5mm pitch QFN 的电源脚真正布通，仍需 4 层、via-in-pad 或人工补线，不能靠 prompt 解决。

### 2.3.4 已解决的 P0 阻塞

LED、NE555、历史加法器与 pin-stub 碰撞场景均有固定 IR 回归；多单元 74 系列和多针连接器也覆盖在网表回读测试中。12-04 方波真实生成已通过计划评审、网表回读和 ERC；视觉审查现为建议，不会覆盖确定性失败。当前尚未用真实 LLM 验证网页端的完整交互流程；根因与回归细节见 §6.1。

### 2.3.5 2026-12-09：多会话并行与“单轮一个气泡”

**问题**：网页一次只能跑一个任务，生成期间切换/新建会话被前端拦截；运行日志、智能体轨迹、结果分别挂在三个全局卡片里，历史消息只有一句摘要。用户要求“可以同时跑多个任务”，且“一轮对话的全部输出合并到一个对话气泡，各自可折叠”。

**后端**：

- `webapp.py` 删除全局 `_RUN_LOCK`，`ThreadingHTTPServer` 的每个任务线程真正并行；任务注册表继续用 `_JOBS_LOCK` 只保护短临界区。
- `pipeline.py` 把进程级 `LOGGER/EVENT_SINK` 改成 `ContextVar`（`_LOGGER/_EVENT_SINK`），`Options` 新增 `logger/event_sink`，每个任务线程写自己的日志与事件，不再串台。
- 会话列表/详情返回 `running_job`；任务完成后把 `log/events` 持久化到 `runs/<run_id>/web_job.json`，`GET /api/run/<id>/job` 供历史气泡回放。
- `runstore.new_run_id()` 改为 `mkdir` 原子占位：同一秒启动的多个任务不会再选到同一个 run_id 互相覆盖。

**前端**（`web/index.html`）：

- 每个“用户消息 + 助手结果”渲染成聊天气泡：用户消息右对齐、助手消息左对齐，助手头部显示 `orchestrator` 与状态；默认只展示一句生成摘要，以及“查看运行结果 / 智能体轨迹 / 运行日志”三个轻量按钮。
- 结果、日志、轨迹都收在同一个助手气泡内部，点击按钮原位展开，再点收起；不再默认铺开三块面板。删除 `#progressCard/#traceCard/#resultCard` 三张全局卡片。
- 生成期间允许切换/新建会话：切走时任务继续在后台跑，侧栏显示“生成中”spinner；切回时按 `running_job` 重新挂上轮询并续渲染。
- 只有同一会话内阻止重复启动；不同会话可同时提交。结果写入气泡后，修改框才可用。

**验证**：

- 新增 `tests/test_webapp_concurrency.py`：两个任务用 `threading.Barrier(2)` 证明同时在跑、线程不同、日志/事件不交叉；并验证会话详情带 `running_job`，刷新页面后能重新挂上运行中的任务。
- 新增 `tests/test_runstore.py`：同一秒连续申请 8 个 run id，目录互不重复。
- 全量 `python -m pytest tests -q -p no:cacheprovider` → **136 passed**。
- Playwright 无头浏览器（mock API）验证：任务运行中切到另一会话 → 再切回 → 实时状态续上 → 完成后结果在气泡内展开；无 console 错误。

### 2.4 代码与测试规模

| 指标 | 数值 |
| --- | --- |
| Python 源码 | `src/nl2board/` 35 个 Python 模块 + `knowledge/` 与 `web/` 资源 |
| 单元测试 | 21 个测试文件、**135 个用例**（collected）；本地 **136 passed** |
| 提交 | **36 个**（截至 2026-12-09 多会话提交，全部在 `dev`） |
| 运行产物 | `runs/` 下累计 100+ 次运行，可逐次回溯 |

---

## 3. 快速开始

### 3.1 一键启动（推荐）

- Windows：双击 `start.bat`（或用 `start.bat -Reload` 传参）
- PowerShell 命令行：`powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -Reload`

> **执行策略报错**：若直接运行 `.\start.ps1` 提示「未对文件进行数字签名 / UnauthorizedAccess」，
> 说明本机 `ExecutionPolicy` 限制脚本。不要改全局策略，改用 `start.bat`（内部已带
> `-ExecutionPolicy Bypass`），或显式：
> `powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -Reload`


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

页面左侧可新建、切换和删除会话；不同会话可同时生成，切换不会中断后台任务。右侧采用聊天式布局：用户消息右对齐，助手 `orchestrator` 气泡左对齐，默认是一句完成摘要，点“查看运行结果 / 智能体轨迹 / 运行日志”在原地展开对应内容。会话可保存上下文、引用本地文本/源码/KiCad 文件，底部输入框可下达修改指令。

会话和引用内容保存在本机 `runs/sessions/`，不会提交到模型以外的第三方存储；运行时会随提示词发送给 `.env` 配置的 LLM。单个引用文件最多 50,000 字符，每会话最多 8 个文件。Prompt trace 保存在对应运行目录的 `prompt_trace.jsonl`；视觉请求仅记录图片类型与长度，不保存 base64 图片。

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
| `pass` | 确定性检查与阻塞式网表审查通过；视觉审查无建议 | 0 |
| `warning` | 确定性检查通过，但视觉审查提出建议或存在非阻塞 warning | 1 |
| `incomplete` | 审查未执行、渲染失败、工具缺失 | 2 |
| `fail` | 确定性检查（校验/ERC/网表回读）或阻塞式网表审查失败 | 3 |

`incomplete` 绝不折算成 pass；**候选闸门**保证「网表 mismatch 的图即使几何评分再低也不会被选中」。视觉审查只作建议，不参与通过判定；确定性检查失败始终是 `fail`。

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
| `src/nl2board/session_store.py` | 本地会话、消息、上下文与文本引用持久化 | `SessionStore` |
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

## 4.6 跨块通道分配（2026-12-05）

跨功能块的网不再绕到图顶，而是走**列间竖直 lane**：

1. `_channel_xs()` 取相邻功能框之间的空隙中点（宽 ≥5.08mm，对齐 1.27mm 栅格）；
2. 每个跨块网按 `水平 → 列间竖直 → 水平` 生成候选，按「绕行长度 + 交叉数×40」选最优 lane；
3. 同一 lane 上记录占用区间（2.54mm 内视为同一 lane、重叠需间隔 ≥2mm）；
4. 网排序改为「电源 → 跨块 → 块内」，让 lane 先占位，块内短线后避让。

555 实测：线长 923→724mm（−22%）、网络标签仍为 0、ERC 0。

## 4.7 PCB 阶段在页面里的工作流（2026-12-05）

- 生成区新增「同时生成 PCB」勾选（默认开），请求体带 `pcb: true`；后端 `pipeline.Options.pcb` 控制是否在 `[4c/6]` 执行 PCB 阶段。
- 原理图完成 → 封装映射（KiCad 库真实封装）→ 逐行布局 → 0.5mm 网格 A* 双层布线 → `kicad-cli pcb drc`；成品 `pcb.kicad_pcb`、`pcb.png`、`pcb3d.png` 直接落在 run 目录（与 `schematic.kicad_sch` 同级），中间文件在 `pcb/` 子目录。
- 结果卡与 `preview.html` 都有「PCB 阶段」区块：封装数 / 网数 / 走线数 / DRC 违规 / 未连通，附 3D 与布线预览图、`.kicad_pcb` 下载与 DRC 明细。

## 4.8 PCB 产物放在 run 目录根（2026-12-05）

之前 PCB 只存在于 `pcb/` 子目录、网页上只能「下载」，用户拿到 run 目录时看不到板子。现在：

- `pipeline` 在 PCB 阶段结束后把成品复制到 run 根：`pcb.kicad_pcb`、`pcb.png`、`pcb3d.png`，与 `schematic.kicad_sch`、`schematic.png` 同级；
- `10_pcb.json` 记录 `board_workspace` 指向这份工作区副本；
- 网页结果卡新增「打开 .kicad_pcb」按钮（`/api/open` 直接交给 KiCad），`preview.html` 的下载链接也指向根目录副本；
- `pcb/` 保留全部中间产物（`pcb_plan.json`、`pcb_drc.json`、日志），便于排查。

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
| 8 | planner 返回截断 JSON（`finish_reason=length`） | 长计划超过单次 token 预算 | 对空/非空截断响应递增 token 预算重试（最多 64,000），截断响应不缓存；planner 无效 JSON 回传纠错 | 方波计划解析通过 |
| 9 | 电源轨短路（ERC / 网表 mismatch） | 固定电源支线可与异网导线相交；页边 pin stub 可能落在路由网格外 | 普通电源符号与 PWR_FLAG 直接接 pin-stub 端点；A* 网格覆盖页边距且保持原右/下边界；power-only bus 保持同网约束 | 方波网表 0 mismatch、ERC 0 |
| 10 | 555 多画第二条 LED 支路 | 提示词没有「功能只实现一次」 | 设计规则 13 + 计划评审 P105 | 13 件 → 10 件 |
| 11 | 视觉审查误判「C2 接错电源」 | 视觉模型越权裁决连通性 | 提示词明确连通性归网表回读；error 需 evidence | fail → pass |
| 12 | 功能块无法区分 | 只有自由布局 | `_block_bands` + `_frames`（蓝框 + 中文标题）；A3 自适应 | 555 三框、LED 两框 |
| 13 | 跨块网只剩网络标签 | A* 失败无兜底 | 通道路由 `_detour_path` → L 形 `_l_path` → dogleg；只避符号本体 | 555 0 label / 67 wire |
| 14 | 「折弯」评分恒为 0 | 占位实现未实现 | 端点图统计垂直共享端点 | LED 4、555 23 |
| 15 | 连接器竖排、文字压引脚 | 被当纯电源件旋转 90° | 停靠到信号伙伴附近并强制 0°；文字上下居中 | 图面可读 |
| 16 | 候选布局「修复轮次」丢选项 | 重发射时按默认参数 | `_ENGINE_OPTIONS` 按引擎名取选项 | 复现稳定 |
| 17 | 短路的图拿到最低几何分 | 评分不含电气合法性 | 候选闸门：网表 mismatch +10000 并淘汰 | 加法器被判 fail（诚实） |
| 18 | 中文方波需求收到的符号目录缺少 555 / 电位器 | 概念检索只覆盖显式“555/定时器”等词 | 补齐方波、频率、占空比、幅值等词到 KiCad 符号族的映射 | 固定检索测试包含 `Timer:NE555P` 与 `Device:R_Potentiometer` |
| 19 | 可修复的 pin-stub 端点交叠被提前当硬冲突 | 分离 stub 前就检查了可移动的 stub 终点 | 先分离不同网络的 stub，再检查坐标；绝对 pin 冲突仍明确失败 | 真实方波 emitter 网表 0 mismatch |
| 20 | 计划评审失败或返回无效 JSON 后仍可能进入绘图 | 计划评审曾是 advisory；空/无效响应存在 pass-shaped fallback | 评审 JSON schema 严格校验；修正并复审一次后仍未通过则以 `PipelineError` 停止 | 无效评审回归测试；`20261204-204238` 的不完整设计不再可被继续发射 |

---

## 6. 遗留问题与风险（按优先级）

### 6.1 P0 — 加法器（密集多单元 + 多连接器）网表短路 ✅ 已修复

- **历史现象**：曾产生同时含 GND 与多个信号的巨型网，五个布局候选被网表闸门判负；记录见 `runs/20261201-201548-…/07_netlist_check.json` 与 `erc.json`。
- **根因**：J1 的 GND 引脚 stub 与 R1:A 的 pin stub 几何相交；A* 允许从已占用端点起步。电源引线未全部纳入 router 障碍，且跨不同电源网的连接器/去耦单元会被误选为共用 power bus。
- **修复**：发射前自动调整不同网络相交的 pin stub；逐段标记电源引线；仅当单元多个引脚属于同一电源网时才汇入 power bus；路由失败时将标签直接挂在 pin stub 端点，避免额外短引线碰撞。
- **回归**：历史 IR 固化在 `tests/fixtures/adder_pre_emitter_fix.json`；另有 `tests/fixtures/ne555_1hz.json`、LED、双 unit 与多针连接器夹具。KiCad CLI 导出的网表均与 IR 逐网比对，历史加法器为 0 mismatch、ERC 0 error（非错误级 warning 保留在结果中）。网表回读会忽略 IR 未连接 pin 导出的孤立单 pin 网，但保留 IR 明确声明的单 pin 电源网检查。
- **确定性门禁**：校验、ERC 或网表回读任一失败均保持 `status=fail`；视觉审查的建议和调用失败只降级为 warning，不会把确定性失败改成通过。
- **边界**：尚未重新调用 LLM 复跑加法器自然语言端到端；应在不改变提示词的前提下另行验证流水线最终状态。

### 6.2 P1 — 串联链仍是 L 形（美观）

- 现状：块内是「一行排开」，R+LED 两件必然一横一竖；`_VERTICAL_CHAINS` 已有雏形（`_series_chain`、`_place_chain`、`_forced_rot`）但默认关闭，原因是链内布线与电源符号仍会绕体。
- 下一步：给串联链写**专属布线路由**（链内相邻引脚直连、电源符号只放链两端外侧），再打开开关。
- 验收：LED 图从 +5V 到 GND 是一条直线、0 折弯、0 label。

### 6.3 P2 — 连接器方向与长扇出

- 现状：连接器停靠是候选之一，但加法器最终仍选「不停靠」，导致 5 条输入线横穿主电路区。
- 下一步：把「接口网」当第一类公民——先布接口网并预留竖直 lane，再让内部网避让（当前 lane 已有但未成为胜者）。
- 验收：加法器接口线不跨越主电路功能块。

### 6.4 P3 — 视觉审查的定位

- 现状：视觉审查已标注为建议器；视觉 findings 和视觉调用失败降级为 warning，不阻塞通过。
- 门禁：确定性校验、ERC、网表回读仍决定电气失败；阻塞式网表审查失败仍为 fail。
- 验收：状态回归确认视觉建议不能覆盖确定性失败，视觉建议单独出现时状态为 warning。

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
| LED / NE555 / 多单元加法器固定 IR 回归 | 基础五步 | 已完成：网表逐网比对；NE555 与历史加法器 ERC 无错误；44 项测试全绿 |
| 固定 IR 回归入口 | 过程/报告 | 已有：`PYTHONPATH=src python -m unittest discover -s tests -v`；不调用 LLM，覆盖 LED / NE555 / 加法器 / 多单元 / 连接器 |
| 补 CLI 修改入口 `run --seed runs/<id>/02_design.json --instruction "..."` | 基础五步⑤ | 与网页 `/api/modify` 等价，便于录屏与回归 |
| 视觉审查降级为建议 | 报告/答辩 | 已完成：视觉只发 warning；确定性失败仍明确 fail |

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
| 设计报告 | 需求分析、架构、Prompt 设计、实验数据（评分/ERC/网表）、失败案例（§6） | `docs/项目设计报告.md`（阶段版，明确未完成项） |
| 演示视频 3–5 分钟 | 输入一句话 → 网页生成 → 打开 KiCad → 修改指令 | 全程真实录屏，不剪辑关键步骤 |
| 答辩 PPT | 问题、方案、数据、失败、下一步 | `docs/答辩PPT.pptx`；按 `docs/答辩演示流程.md` 演练 |
| README 定稿 | 本文 + 截图 + 复现命令 | 助教 5 分钟跑通 |

### 7.4 建议的验收顺序

1. 单测 + 固定 IR 回归全绿；
2. CLI 真实 LLM 方波生成已完成；仍需在网页端从零生成并打开 `.kicad_sch`、再提交修改指令（当前 HTTP/API 流程已用固定 IR 离线验证）；
3. 录制视频（隐藏密钥，避免临场翻车）；
4. 报告与 PPT 使用经验证的 `runs/` 与测试数据；PCB 布局和 DRC 闭环仍标注为未完成。

---

## 8. 工作历程（可追溯）

### 8.0 2026-12-05 布局自适应 / 几何门禁 / 中文问题摘要（第 11 轮）

- **布局优先，纸张最后**：`Placer` 改为「多列功能带 + 内容包围盒选纸」：先在 A4 上按 `row_limit=62mm` 排块，超宽换行、超高换列；只有内容确实放不下才依次升 A3/A2（`PAPER_SIZES`）。23 元件信号发生器从「A2 + 内容宽 538mm」变为 **A3（420×297）+ 6 个功能框，全部元件在框内**，空间利用率约 55–58%。
- **几何审查门禁**：新增 `src/nl2board/geom_audit.py`（G101 越界/压标题栏、G102 元件重叠、G103 文字重叠、G104 标签堆叠、G105 导线穿体、G106 标签过多）。发射后立即审查；有 error 时先换布局引擎重画比较；仍失败则把几何问题喂给模型重新生成（最多 `max_repairs` 轮），最终仍有 error → `status=fail` 且不发布为通过。
- **审查结果中文化**：新增 `src/nl2board/diagnostics_i18n.py`（V/G/AN/ERC 全量中文标题、说明、建议；`DS-001`/`SS-001`/`LC-007` 视为噪声不进入摘要）。`preview.html` 与网页端新增「问题摘要」卡（按严重程度排序），两轮审查卡显示中文标题与建议，保留英文原文折叠。
- 修复：`_block_bands` 首版只更新 `col_width` 不推进 `cursor_x`，导致所有功能块叠在同一坐标并触发 stub 相交；`pin_net` 增加「引脚名 → 引脚号」别名，修复 `+5V` 网络被拆成两个。
- 验证：`62 tests OK`；LED/NE555/加法器几何审查 0 error、ERC 0；23 元件设计 A3、0 越界、仅 1 条 G106 提醒。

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
| 12-04 | **README 重写为交接文档**（需求对照/进度/遗留/规划） | 交接文档提交；此前基线 22 单测 |
| 12-04 | 固定 IR 回归、方波全流程验证、网页交付 smoke、视觉审查降级为建议 | 44 tests OK；方波计划通过、ERC 0、网表 0 mismatch；网页 API 使用固定 LED IR 离线通过 | 工作树未提交 |
| 12-04 | 网页交互重构（会话合并、空会话复用、轨迹卡、审查 chip）+ planner JSON 抢救 | 50 tests OK；方波 13 元件/10 网 ERC 0、网表 0、pass | `50e2953` |
| 12-05 | **PCB 封装 + 布局 + 双层 A* 布线 + DRC 闭环（MVP）** | LED 板 DRC 0/0/0；555 板 3 违规/2 未连；加法器 14 违规/6 未连；56 tests OK | `9ab2c7b` |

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
├─ tests/                    # 56 个单元测试；fixtures/ 保存固定设计 IR
├─ experiments/              # 布局/度量/调参实验脚本（薄壳）
├─ examples/                 # 手写 IR 示例（led_5v.json）
├─ docs/                     # 设计报告、答辩 PPT、真实演示流程、外部评估
├─ scripts/build_defense_ppt.py # 从 UTF-8 源码重建答辩 PPT（需 python-pptx）
├─ tools/kicad_pcb/           # PCB 构建器（pcbnew + 网格 A*），随仓库入库
├─ runs/sessions/            # 本机会话、上下文与引用文件（gitignore）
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
├─ pcb.kicad_pcb             # PCB（--pcb 时），与原理图同级，可直接双击打开；中间文件在 pcb/
├─ pcb.png / pcb3d.png       # PCB 布线图与 3D 预览（与 schematic.png 同级）
├─ 10_pcb.json                # PCB 阶段摘要（封装数/走线/DRC）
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
├─ prompt_trace.jsonl          # 分阶段实际请求/响应（图片只记元数据）
└─ manifest.json
```

Prompt trace 会显示 planner、designer、reviewer、repair 等阶段各自收到的系统/用户消息、模型参数、token 用量和响应。当前可复用的提示词知识是 `knowledge/blocks.json`；仓库分析器是本地确定性脚本，不是发送给模型的 Agent Skill。会话消息预留 `agent_role` 字段，后续可在不改存储形状的情况下加入多 Agent 角色输出。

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


## 排错

**`EmitError: pin stubs from different nets intersect`**：同一符号上两个引脚正对（如
`Device:R_Potentiometer_Dual` 的 3/4 脚，间距只有 5.08mm），两根等长引线会重叠。发射器现在
会先把对向引脚改成垂直短引线，再退化为「两脚同时缩短」的组合搜索；仍失败才报错。
