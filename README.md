# nl2board

自然语言 → 电路 IR → KiCad 原理图。LLM 只输出**引脚与接线 JSON**，KiCad 文件由确定性代码发射；生成后经过两轮独立子智能体审批（网表字段审查 + 渲染图视觉审查），并做网表回读校验。

## 快速开始

### 一键启动（推荐）

- Windows：双击 `start.bat`
- 命令行：`powershell -ExecutionPolicy Bypass -File start.ps1`
- macOS / Linux / Git-Bash：`./start.sh`

脚本会依次做：找 Python → 检查 `.env`（缺失就复制模板并打开记事本）→ 跑 `doctor`
→ 挑一个空闲端口（默认 8765，被占用自动 +1）→ 启动后端并**打开浏览器**。
可选参数：`-Port 9000`、`-NoBrowser`、`-SkipDoctor`、`-Reload`（先杀掉占用端口的旧进程）、
`-SmokeTest`（起服务、自检 200、自动退出，用于 CI）。

网页应用只有一个进程：后端（`webapp.py`）同时提供 JSON API 和静态单页，
所以「前后端」是同一服务，脚本一起拉起。

### 手动启动

```bash
# 1. 配置密钥（只读 .env，不读系统环境变量）
copy .env.example .env
# 编辑 .env，填入 LLM_API_KEY

# 2. 环境自检（KiCad 不在 PATH 也可以，会自动找常见安装位置）
python -m nl2board.cli doctor

# 3. 一句话生成原理图
python -m nl2board.cli run "5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯"

# 4. 启动网页应用（输入需求 / 查看结果 / 一键打开 .kicad_sch / 继续改需求）
python -m nl2board.cli web --port 8765
```

网页会打开 `http://127.0.0.1:8765`；页面左侧是历史设计，右侧可输入自然语言、查看实时日志、在结果卡里点「打开原理图」直接拉起 KiCad，底部输入框可下达修改指令（如「把限流电阻改成 1kΩ」）。

如果直接运行 `python -m nl2board.cli` 找不到包，先安装（开发模式）：

```bash
python -m pip install -e .
```

## 它是怎么工作的

```
自然语言
  └─(LLM)─> Plan（功能块 / 选型 / 电源轨 / 对外接口 / 验收检查）
        └─(子智能体)─> 计划评审（覆盖度、器件真实性、连通性、可画性）
              └─(LLM)─> Spec + 电路 IR (JSON：元件、网络、引脚)
              └─> 确定性校验（引脚名/网络/短路/去耦…）
                    └─> 子智能体第一轮审批（只看 JSON + 权威引脚表）
                          └─> 布局（连接性摆放 + 电源朝向）
                                └─> 正交 A* 布线（1.27mm 栅格，折弯计费，禁止穿器件）
                                      └─> KiCad 发射器（纯 Python 写 .kicad_sch）
                                            └─> ERC（KiCAD-MCP-Server，缺省回退 kicad-cli）
                                                  └─> PDF/SVG/PNG/网表/BOM（MCP 渲染优先）
                                                        └─> 网表回读比对（输入 IR == 导出网表）
                                                              └─> 子智能体第二轮审批（看渲染图）
                                                                    └─> runs/<id>/preview.html
```

关键约束：

- **LLM 不写 S 表达式**，也不决定坐标。它只写 IR；摆放、旋转、走线、电源符号全由代码决定。
- **引脚用符号名**（`D1:A`、`U1:XTAL1`）引用，发射时查符号库转成真实引脚，杜绝模型编造编号。
- **连线必须真的连**：信号网优先用导线（正交 A*，折弯有代价、器件体是障碍），只有确实布不通才退回网络标签。
- **原理图自包含**：用到的符号会内嵌进 `lib_symbols`，换台电脑打开不会出现问号。
- 输出格式固定为 **KiCad 8**（`version 20231120`），KiCad 8/9/10 均可打开；本机用 KiCad 10 的 CLI 验证。


## plan 模式（先计划、再审计划）

`run` 默认先让模型写一份可评审的**构建计划**，而不是直接写网表：

1. `planner.generate_plan`：功能块 → 选真实 `lib_id`（只能从本次目录里挑）→ 电源轨 → 对外接口 → 验收检查 → 假设/风险。
2. `planner.review_plan`：独立的计划评审子智能体，只对 error 级问题判定不通过；不通过会把问题回灌给模型重写一次。
3. 计划通过后，`Plan.brief()` 作为硬性检查清单注入设计提示词，再生成电路 IR。

产物：`01_plan.json`、`01_plan_review.json`，网页预览里也会显示计划块与评审意见。跳过计划用 `--no-plan`。

> 为什么有用：让模型先想清楚「这块板由哪些功能块组成、每块用哪颗真实器件、电源怎么分配、对外怎么接」，再落到引脚级网表，能显著减少「选了一个库里根本没有的型号」或「忘记接电源单元」这类错误。

## KiCad MCP 后端

引擎默认把 KiCAD-MCP-Server 当作「裁判」：ERC 判定与原理图渲染优先走 MCP，不可用时自动回退 `kicad-cli`。

```bash
# 安装（本仓库已放在 tools/KiCAD-MCP-Server）
git clone --branch stable https://github.com/mixelpixx/KiCAD-MCP-Server.git
cd KiCAD-MCP-Server && npm install && npm run build
# Python 桥依赖装进 KiCad 自带 Python
"F:/KiCard/bin/python.exe" -m pip install sexpdata kicad-skip colorlog python-dotenv requests pydantic pymupdf
```

```bash
nl2board run "5V 电源供电，点亮一个红色 LED" --backend mcp   # 强制 MCP
nl2board run "..." --backend cli                            # 只用 kicad-cli
```

- 适配层：`nl2board/src/nl2board/mcp_kicad.py`（stdio JSON-RPC，`initialize` / `tools/call`）。
- 用到的方法：`run_erc`、`get_schematic_view`（PNG）、`export_netlist`；详细 ERC JSON 仍由 `kicad-cli` 补充。
- 环境变量：`KICAD_MCP_DIR`（默认 `tools/KiCAD-MCP-Server`）、`KICAD_PYTHON`（默认 `F:\KiCardin\python.exe`）。
- 模型自带的 `power:*` 符号会在进入发射器前被剥离（`_strip_power_symbols`），避免与发射器生成的电源轨重复导致网表分裂。

## 独立分析（kicad-happy）

除 ERC/网表回读外，每次运行还会调用随仓库 vendored 的 kicad-happy 分析器
（`.agents/skills/kicad/scripts/analyze_schematic.py`，纯标准库）：

- 产物：`08_analyzer.json`（完整）、`08_analyzer_summary.json`（报告用）、`08_analyzer_diagnostics.json`（映射后的 finding）。
- 覆盖面：电源树/轨电压、去耦、ESD、选型证据（MPN/数据手册覆盖率）、测试点、**几何连通近失**（符号压在导线上但不在端点，ERC 不报）。
- `DS-001/SS-001` 这类“教学项目常态”默认降级为 warning；只有 `--strict-analyzer` 才会把短路/单脚网/无源驱动升级为 error 并参与判定。
- 摘要会作为第二轮视觉审查的旁证（`review2_text(..., analysis)`），并要求每条 error 带 `evidence`；无证据的 error 自动降级。

## 三态判定

`status` 不再只有 pass/fail：

| 状态 | 含义 | 退出码 |
| --- | --- | --- |
| `pass` | 确定性检查 + 两轮审查全部通过 | 0 |
| `warning` | 确定性检查通过，但存在未消除的 warning / suggestion | 1 |
| `incomplete` | 审查未执行、渲染失败、工具缺失 | 2 |
| `fail` | 确定性检查（校验/ERC/网表回读）失败 | 3 |

`incomplete` 绝不折算成 pass。

## PCB 设计规则与计算器（吸收自 kicad-pcb-design）

从 `kicad-pcb-design` 技能中只吸收**流程与数值方法**，不照抄它的 CLI 配方（其命令有多处笔误，例如 `sch ERC`、`pcb export gerber`、`pcb lib verify` 在 KiCad 10 中并不存在）。实现放在 `src/nl2board/pcbcalc.py`，公式按 IPC-2221 / IPC-2141 重新核对：

| 能力 | 函数 | 说明 |
| --- | --- | --- |
| 载流线宽 | `trace_width(I, dT, oz, internal)` | `A = (I / (k·ΔT^0.44))^(1/0.725)`，外层 k=0.048、内层 0.024；1A/10℃/1oz → 外层 0.300mm、内层 0.781mm |
| 微带阻抗 | `microstrip_impedance(w, h, er, t)` | Hammerstad 两段式 |
| 带状线阻抗 | `stripline_impedance(w, h, er, t)` | IPC-2141 `60/√er·ln(1.9(2h+t)/(0.8w+t))` |
| 差分阻抗 | `differential_impedance(z0, s, h)` | `2·z0·(1-0.48·e^(-0.96·s/h))` |
| 反解宽/间距 | `width_for_impedance` / `width_for_differential` | 二分搜索，可给上下界与容差 |
| 叠层报表 | `stackup_report(...)` | 单端 + 差分成对给出建议线宽/间距 |
| 检查单 | `RULES` / `rules_markdown()` | 12 条：叠层、去耦 ≤2mm、完整地平面、差分等长 5%、3W、避免 90°、过孔短桩、ESD、DRC 0 error、Gerber/ODB++、BOM/坐标核对 |

```bash
nl2board pcbcalc --current 2 --temp-rise 10 --copper-oz 1
nl2board pcbcalc --impedance 50 --height-mil 6 --er 4.2
nl2board pcbcalc --diff 100 --gap-mil 12 --height-mil 6
nl2board pcbcalc --stackup --layers 4
nl2board pcbcalc --rules
```

这些规则目前是**设计阶段的建议与文档输出**，不参与 `status` 判定；PCB 阶段（下一步）才会接 `create_board_from_schematic` / `run_drc` / Gerber 导出。

## 命令

| 命令 | 作用 |
| --- | --- |
| `nl2board doctor` | 检查 Python / kicad-cli / 符号库 / PyMuPDF / API key 来源 |
| `nl2board run "..."` | 完整流水线，产物在 `runs/<时间戳-描述>/` |
| `nl2board run "..." --mode free` | 关闭积木提示（消融实验对照） |
| `nl2board run "..." --no-review` | 跳过两轮审批（调试用） |
| `nl2board emit design.json` | 只把已有 IR 发射成原理图 |
| `nl2board web` | 启动本地网页应用 |
| `nl2board pcbcalc --current 2` | IPC-2221 线宽 / 阻抗 / 叠层 / PCB 设计检查单 |
| `nl2board list` | 列出历史运行 |

## 产物目录

```
runs/<run_id>/
├─ preview.html          # 单次运行的静态报告
├─ schematic.kicad_sch   # 生成的原理图（网页上可一键打开）
├─ schematic.pdf / .png / svg/
├─ netlist.net / bom.csv
├─ 00_symbol_catalog.txt # 本次检索到的符号与权威引脚表
├─ 01_design_attempt*.json
├─ 02_diagnostics.json
├─ 03_review_netlist.json
├─ 05_erc_diagnostics.json
├─ 06_review_visual.json
├─ 07_netlist_check.json # IR 与导出网表的逐网比对
├─ 09_report.json        # 汇总（含 parent_run / instruction）
├─ llm_calls.jsonl       # 每次调用与 token 用量
└─ manifest.json
```

## 配置

所有配置都在 `nl2board/.env`（已 gitignore）：

| 变量 | 说明 |
| --- | --- |
| `LLM_API_KEY` | API key（必填） |
| `LLM_BASE_URL` | 默认 `https://api.deepseek.com`，可指向任意 OpenAI 兼容接口 |
| `LLM_MODEL` | 默认 `deepseek-flash` |
| `KICAD_CLI` | 可选，手动指定 `kicad-cli` 路径 |
| `KICAD_SYMBOL_DIR` | 可选，手动指定符号库目录 |

## 当前状态

- [x] 符号库解析 + KiCad 10 → 8 语法降级
- [x] IR Schema / 确定性校验 / 修复循环
- [x] 原理图发射器（电源符号、PWR_FLAG、正交走线、junction、no_connect）
- [x] 连接性布局 + 正交 A* 布线（折弯计费、器件避障）
- [x] ERC / PDF / SVG / 网表 / BOM 导出
- [x] 网表回读校验（逐网比对，防"看着连了其实没连"）
- [x] 两轮独立审查
- [x] 本地网页应用：生成 / 修改指令 / 一键打开 `.kicad_sch`
- [ ] PCB 布局布线 + DRC 闭环
- [ ] 多 Agent 协作（需求分析 / 设计 / 审查三角色）
- [ ] 仿真评测


## 工作历程

> 按时间记录每个可运行里程碑（对应 commit 见文末表格），供最终报告与答辩引用。

### 2026-11-20 环境勘察与路线定型

- 实测本机：Python 3.13.7、KiCad **10.0.7**（`F:\KiCard`，不在 PATH）、`kicad-cli` 的 `sch erc` / `sch export netlist|svg|pdf|bom` / `pcb drc` 全链路可用；KiCad 自带 Python 3.11.5 可 `import pcbnew`。
- 用 KiCad demo `pic_programmer` 验证：ERC 0 违规、网表/SVG/PDF/BOM 导出、PCB DRC 0 违规，退出码均为 0 —— 确定「**不驱动 GUI，交给官方 CLI 当裁判**」的技术路线。
- 定下编译式流水线：自然语言 → Spec → 电路 IR(JSON) → 确定性校验 → KiCad 发射器 → ERC/网表 → 两轮独立审批 → 渲染图。

### 2026-11-20 发射器 spike：第一个 ERC=0 的原理图

- 自写 S 表达式读写（区分裸原子与引号串，否则 `hide`/`yes` 会被误引号化）。
- 建立符号库索引：`F:\KiCard\share\kicad\symbols` 共 **22,905** 个符号；把 KiCad 10 语法降级为 **KiCad 8**（`version 20231120`），并用 KiCad 10 CLI 验证可读（新读旧）。
- 手写 LED IR 发射原理图：电源符号、PWR_FLAG、正交走线、`no_connect`；首版 14 条 `endpoint_off_grid`，把坐标对齐 1.27mm 栅格后 **ERC 0 违规**。
- 踩坑记录：沙箱内 `subprocess.run(capture_output=True)` 必失败（禁止管道），全部改为重定向到日志文件；`no_connect` 必须是 `(at x y)` 两坐标，写成三坐标会让 KiCad 8 拒绝加载。

### 2026-11-20 MVP 流水线：一句话 → 原理图 → 双审通过

- 模块：`schema.py`（Spec/IR/Design 契约）、`validate.py`（V0xx 确定性检查）、`llm.py`（磁盘缓存 + 重试 + usage 日志）、`prompts.py`（目录检索、设计/审查/修复提示词）、`emitter.py`（纯代码写 `.kicad_sch`）、`render.py`（kicad-cli 封装 + PDF→PNG）、`review.py`（两轮子智能体审批）、`runstore.py`（`runs/<id>/` 版本化）、`html.py`、`pipeline.py`、`cli.py`。
- 首个端到端：「5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯」→ 2 元件 3 网、ERC 0、两轮审批 pass。
- 第二阶段用 555 闪烁电路压测，暴露 label 拼接可读性差、长线穿器件体等问题。

### 2026-11-20 布局/布线重写：从 label 拼接改为真导线

- 参考（子智能体调研）：ELK layered 的分层与端口约束、netlistsvg 的超边拆分、SPAR(1994) A* 迷宫布线、libavoid 的折弯代价、Weave(arXiv 2607.03835) 的「只排信号网 + 并查集回读校验」。
- 新增 `layout.py`：连接性 BFS 摆放 + 电源脚朝向偏好 + 去耦电容横移 + 标题栏禁区；大设计（>8 元件）改为按引脚包围盒行打包。
- 新增 `router.py`：1.27mm 栅格四向 A*，代价 = 步长 3.0 + 转弯 8.0，器件包围盒与已布 stub 都是硬障碍，多端网星形布线并自动补 junction。
- 新增 `verify.py`：导出网表**回读**与输入 IR 逐网比对（V040/V041）——曾真实抓到一次「图上连着、网表断开」的短路。
- 结果：LED 一条竖直线 **0 折弯**；555 全部信号网用导线连接，ERC 0、网表 0 mismatch、两轮审批 pass。
- 确定性修复：布局里所有 dict/set 迭代改为 `sorted()`，两次运行的 uuid-stripped 原理图完全一致。

### 2026-11-20 网页应用与本地配置

- `webapp.py` + `web/index.html`：纯标准库单页应用，支持输入自然语言生成、实时日志、结果卡、**一键打开 `.kicad_sch`**、底部**修改指令**（基于上次设计生成新版本并记录 `parent_run`）。
- 配置迁移到 `nl2board/.env`（`.env.example` 模板）：程序只读 `.env`，不再读取系统环境变量；`doctor` 会打印 key 来源。

### 2026-11-23 多单元封装与「加法器」压测

- 支持 74 系列多单元封装：IR 增加 `unit`，布局/发射/校验按 `(ref, unit)` 索引；修 `extends` 子符号命名（`74HC86 extends 74LS86` 时 KiCad 会拒绝加载）。
- 修 `LLMError: empty completion`：实测 `finish_reason=length`、`reasoning_content` 吃光 8000 token；改为默认 16000、空内容且截断则翻倍重试（上限 64000），并把 `finish_reason` 写进 `llm_calls.jsonl`。
- 修电源轨短路：电源网先布、rail/flag 占位后信号布线避让；密集布局（18 元件）改为行打包。
- 电源/去耦区停靠：纯电源件（芯片电源单元 + 去耦电容）按「一片芯片一组」排到页面底部，不再散落角落。
- 新增 **V019**（信号网只连输入脚 = 无驱动）与提示词规则 12（对外输入/输出必须用连接器引出）；模型因此为加法器补出 J1（A/B/CIN）与 J2（SUM/COUT）。
- 视觉审批口径收敛：只有「会让人接错线」的缺陷算 error，审美问题降为 warning，消除同一张图 pass/fail 抖动。
- 结果：「用基础门电路芯片搭建一个加法器」18 元件 → ERC 0、网表 0 mismatch、两轮审批 pass；LED / 555 回归 pass；11 个单元测试通过。

### 2026-11-23 簇内聚与电源分区（第二次提交）

- 问题：加法器里同一片 74HC86 的 4 个门被分散到不同行，跨芯片的长线横穿整张图；芯片电源单元与去耦电容因为没有信号边，被 BFS 甩到左下角，看起来像孤岛。
- 布局增加两级结构：
  - **簇内聚**：先按 `ref` 把同一片芯片的多个单元聚成一簇，簇之间按信号连接强度做 BFS 排序（`_cluster_order`），再在簇内按 unit 排序后装箱（`_pack_rows`）。
  - **电源分区**：`_dock_power_parts` 识别"所有引脚都在电源网上"的纯电源件，按「一片芯片一组（100nF + 该芯片 VCC/GND 单元）」停靠到页面底部，等间距对齐。
- 密集排版宽度收敛到 203.2mm、簇间 15.24mm、行距 20.32mm，避免所有元件挤成一行。
- 结果：加法器 18 元件两轮审批 pass、ERC 0、网表 0 mismatch；LED / 555 回归 pass；11 个单元测试通过。

### 2026-11-23 四项布线质量优化（待确认后合入单个 commit）

- **端口定向**：`_best_rotation` 的评分加入引线长度估计（pin 旋转后坐标 + stub 5.08，与邻居中心的曼哈顿距离），朝向相同但更短的旋转胜出。
- **簇感知行内排序**：打包后每行按「其他行邻居的平均 x」排序，但先按 `ref` 成组、再排组，保证同一片芯片的单元不会被拆散。
- **电源总线**：纯电源件（芯片电源单元 + 去耦电容）不再一 pin 一个符号，改为上下两条 trunk：每网一个直立符号 + 一个 `PWR_FLAG`，垂直短引线 + junction 接入。加法器电源符号从 12 个降到 2 个。
- **文字避让**：按 Reference/Value 的近似文本框给路由器加障碍；若文本框会盖住任何引脚或 stub 端点则跳过，避免上次 ±5.08 光晕把 stub 挡死的老问题。
- 结果：加法器 18 元件 ERC 0 error（9 条 warning 全部为可读性提示）、网表 0 mismatch、两轮审批 pass；LED / 555 回归 pass（555 ERC 0 违规）；11 个单元测试通过。


### 2026-11-27 plan 模式与 KiCad MCP 路线

- 新增计划阶段：`planner.py`（`Plan` / `PlanBlock` / `PlanPart`、`PLAN_SYSTEM`、`PLAN_CRITIC_SYSTEM`、`generate_plan`、`review_plan`），pipeline 在生成 IR 前先计划、再审计划，产物 `01_plan.json` / `01_plan_review.json`，网页预览同步展示。
- 计划带来的接口约束：新增校验 `V019`（信号网没有驱动引脚 = error）与提示词规则「对外输入/输出必须用连接器引出」，简单指示灯电路因此会带 J1 电源端子。
- 修 `_expand_extends` 的子符号命名：不再依赖父名前缀，按 `_<unit>_<style>` 尾段重建，`8P8C_LED` / `74HC86` 这类继承符号才能被 KiCad 正确加载。
- 安装 KiCAD-MCP-Server（v2.9.0，`tools/KiCAD-MCP-Server`）：npm 构建 + Python 桥依赖装入 KiCad 自带 Python；新增 `mcp_kicad.py` 适配层，`--backend auto|mcp|cli` 三档，ERC/渲染优先 MCP、失败回退 `kicad-cli`。
- 修「模型自带 power 符号」导致的网表分裂：发射前剥离 `power:*` 元件与其引脚。
- 验证：LED（计划 2 块 5 件）与 555（计划 4 块 12 件）走 `--backend mcp` 均 ERC 0、网表 0 mismatch、两轮 pass。
- 已知问题：MCP 的 `list_schematic_nets` 对 label/global_label 画法解析不到（返回 No nets found），网表校验仍用 `kicad-cli`；555 的计划有时会多画一条冗余 LED 支路，属于计划评审要拦的质量问题。

### 2026-11-27 PCB 设计规则吸收与连接器/文字修正

- 评估并安装 `kicad-pcb-design`（设计流程指南），只吸收可验证的部分：新增 `pcbcalc.py`（线宽/阻抗/叠层/12 条检查单）与 `pcbcalc` 子命令，配 10 条单元测试；对技能里写错的 KiCad CLI 命令逐条核对，未并入代码。
- 布局：连接器不再参与「纯电源件」停靠，改为锚定到其供电网上的第一个消费元件附近并强制 `rotation=0`，避免竖排文字压在自身引脚上。
- 发射：路由障碍从「引脚包围盒」扩到「符号本体」，修掉两引脚器件内部夹线被视觉审查判成短路的问题；IC 的 Reference/Value 改为体上/体下居中，不再压住左侧引脚名。
- 计划：`PLAN_SYSTEM` 与 `PLAN_CRITIC_SYSTEM` 增加「每个功能只实现一次」规则（P105），消除 555 反复多画第二条 LED 支路。
- 复核结论：此前报的「D2 阳极悬空」是视觉误读（网表 0 mismatch、ERC 0）；已在 Review2 提示词中写明「线停在 stub 末端即已连接」「LED 极性看符号三角形/横杠，不看走线」。
- 验证：555（10 元件 7 网）与 LED（3 元件 3 网）走 `--backend mcp` 均 ERC 0、网表 0 mismatch、两轮 pass（`status=warning`，仅剩文字/摆位类 warning）；`22 tests OK`。

### 2026-11-27 功能区方框与标签（可读性）

- 布局改为「一个功能块一条横向带」：`_block_bands()` 按 IR 的 `component.block` 分组，块内按位号排序、按符号包围盒装箱；块与块之间留白，整列在页面上水平居中。
- 发射器新增 `_frames()`：每个块画一个蓝色矩形框 + 中文标题（电源与去耦 / 定时·振荡 / 逻辑运算 / 输出·指示 / 对外接口 / 控制 / 保护），标题栏预留 16.5mm，底部多留 10mm 给 GND 符号。
- 页面自适应：内容高度 >190mm 时自动换 **A3**（`paper` 字段随内容变化），否则 A4。
- 配套修正：连接器不再参与「纯电源件」停靠、固定 `rotation=0`；IC 的 Reference 在体上、Value 在体下居中（不再压 GND 引脚名）；路由障碍包含符号本体（避免线从两引脚器件体内穿过被判短路）。
- 验证：555（10 元件 7 网，3 个功能框）与 LED（3 元件 3 网，2 个功能框）走 `--backend mcp` 均 ERC 0、网表 0 mismatch、两轮 pass；`22 tests OK`。
- 收尾三个 warning：
  - 跨功能块的长信号网：A* 失败时依次尝试「沿功能框上下通道绕行」(`_detour_path`) 与「L 形两段线」(`_l_path`)，OUT 网不再退化成网络标签；
  - 连接器位号/值文字改到符号正上/正下居中，`Conn_01x02` 不再压住相邻电容；
  - 功能框标题栏加高到 19.05mm，`+5V` 箭头不再顶到「电源与去耦」标题；标题栏去掉重复的 company 文本，避免与 comment 叠字；
  - 仍用标签的网（CONT）改为「2.54mm 侧向引线 + 标签」，标签不再落在 +5V 引线上。
- 收尾最后两点：
  - 网络标签归零：`_channel_ys()` 取「首框之上 / 相邻框之间 / 末框之下」三条水平通道，`_detour_path()` 只在**符号本体**的障碍下寻路（文字框不阻断通道），跨块网（CONT）也变成实线；555 现在 **0 label / 67 段导线 / 3 个功能框**；
  - 跨块长线走**框间通道**：OUT 不再绕到图顶，而是从「定时」框底部与「输出」框顶部之间穿过，蓝框只被穿越一次。

### 2026-12-01 ELK 布局实验（experiments/elk_emit.py）

- 动机：手写贪心布局 + A* 在「10 元件以上 + 多功能块」时靠补丁维持，边际收益趋零；改用 KIELER 的分层算法做**摆放**，保留现有发射器/校验/网表回读。
- 组成：
  - `tools/elk/`：`elkjs@0.12.2` + `layout.js`（Node 侧调用 `elk.layout`，`layered` + `ORTHOGONAL` + `portConstraints=FIXED_SIDE`）。
  - `src/nl2board/elk.py`：按 `component.block` 分块建图（节点=元件、端口=引脚、边=同一信号网的相邻引脚链），逐块布局后纵向堆叠；两脚无源件默认旋转 90°；无信号边的块（电源入口/去耦）改为一字排开。
  - `experiments/elk_emit.py`：复用 `SchematicEmitter` 生成 KiCad 语法；块内网用 ELK 正交路径，跨块网交回通道路由器；居中平移在生成 `body` 之前完成（此前是框图错位 230mm 的根因）。
- 当前结果（555 / LED，`runs/_elk/`）：
  - 555：0 label / 47 段导线 / 3 功能框 / ERC **0 违规** / 网表自洽；元件与功能框对齐，无越框。
  - LED：0 label / 8 段导线 / 2 功能框 / ERC 0。
- 已知不足：U1 周围多网汇聚时仍有斜穿/贴体的导线（ELK 只保证端口侧，局部改线由端点重锚产生），下一步是「ELK 只给位置，线全部交给带本体障碍的 A*」并对失败网做 rip-up-reroute。

### 2026-12-01 ELK 迭代记录（第 2 轮）

- 修复 `tools/elk/layout.js`：elkjs 不读 `graph.layoutOptions`，必须作为 `elk.layout(graph, {layoutOptions})` 第二参传入，否则报 `Cannot read properties of null (reading 'a')`（加法器曾因此无法布局）。
- `elk.py`：纯电源单元（逻辑芯片的 VCC/GND 那一半、去耦电容）自动并入电源块，不再占据主信号块；无信号边的块一字排开；`main` 等块名映射为「主电路 / 电源单元 / 去耦电容」。
- `experiments/elk_emit.py`：布线全部改为「ELK 定位 + 带本体障碍的 A*」，逐段路由（2 脚直连、多脚星形），失败依次尝试通道路由、L 形、四段绕行（3/4 段 dogleg，并忽略端点自身所在符号的包围盒），最后才回退网络标签。
- 新增 `experiments/metrics.py`（折弯/交叉/线长/标签/悬挂端点/框数 + 加权评分）、`experiments/compare.py`（黄金集 A/B）、`experiments/tune_elk.py`（ELK 选项网格搜索）。
- 黄金集对比（0 label / ERC 0 / 网表 0 差异）：

| 用例 | 生产版 线长/交叉/评分 | ELK 版 线长/交叉/评分 | 结论 |
| --- | --- | --- | --- |
| LED | 135.9mm / 0 / 207.0 | 124.5mm / 0 / 198.0 | ELK 更优 |
| 555 | 923.3mm / 4 / 1117.0 | 1200.2mm / 5 / 1360.0 | 生产版更短 |
| 加法器 | 1369.1mm / 14 / 1488.0 | 1461.8mm / 5 / 1616.0 | 交叉显著更少，线略长 |

- 结论：ELK 在「少元件 + 多分支」图上已经更好；在多网汇聚图上交叉更少但线更长。下一步是「ELK 定位 + rip-up 重布线 + 局部对齐拉直」，并把两套结果都算分后取优（而不是二选一）。

### 2026-12-01 布局引擎「双跑取优」（第 3 轮）

- 两个引擎的失败方向相反：手写 placer 让 555 保持紧凑，ELK 把分支摊开使加法器交叉数从 14 降到 5。因此不再二选一，而是**两个都出图、用确定性指标评分取优**。
- 新增 `experiments/best.py`：`SchematicEmitter` 与 `emit_elk` 各出一份，按评分（折弯 + 线长/1.27 + **15×交叉** + 标签惩罚）选胜者，写到目标路径。
- 交叉权重从 5 提到 15：读者沿线看图的成本远高于几毫米线长；调整后选择结果与小尺寸人工观感一致。
- ELK 间距默认改为 `nodeNode=10 / nodeBetweenLayers=14`（`NL2BOARD_ELK_SPACING` 可覆盖）：555 线长 1200→1044mm，加法器 1462→1323mm，且保持 0 标签。
- 黄金集选择结果：

| 用例 | 生产版 | ELK 版 | 选中 |
| --- | --- | --- | --- |
| LED | 136mm / 0 交叉 / 107 | 104mm / 0 / 82 | **ELK** |
| 555 | 923mm / 4 / 787 | 1044mm / 5 / 897 | **生产版** |
| 加法器 | 2037mm / 11 交叉 / 12 标签 / 2249 | 1323mm / 5 / 0 标签 / 1117 | **ELK** |

- 验证：选中结果 ERC —— LED 0 违规、加法器 9 条全 warning（`lib_symbol_mismatch/missing_input_pin/missing_unit`），网表回读 0 差异。

### 2026-12-01 流水线接入「多候选布局」（第 4 轮）

- `pipeline.Options.layout`：`classic` / `elk` / `auto`（默认），CLI 新增 `--layout`。
- `auto` 在发射阶段同时尝试 **三个候选**：手写 placer、ELK 默认策略、ELK 关闭 `considerModelOrder`（扁平化，少绕路）。每个候选写独立文件（`schematic.classic.kicad_sch` / `.elk.` / `.elk-flat.`），用 `geom_metrics.score` 取最低分复制为 `schematic.kicad_sch`，再继续 ERC / 网表回读 / 审查 / HTML。
- 实测选择（`--backend mcp`）：

| 用例 | classic | elk | elk-flat | 选中 | ERC | 网表回读 |
| --- | --- | --- | --- | --- | --- | --- |
| LED | 107 | **82** | 82 | elk | 0 | 0 |
| 555 | **787** | 897 | 865 | classic | 0 | 0 |
| 加法器 | 1786 | 1420 | **1300** | elk-flat | 9 warn / 0 err | 0 |

- ELK 的 `considerModelOrder` 策略对拓扑敏感：555 关掉它线长从 1044 降到 1003mm，但加法器变差；放进候选集比全局调参更稳。
- HTML 报告头部显示「布局引擎 + 各候选分数」，`09_report.json` 增加 `layout` 字段。

### 2026-12-01 连接器停靠作为候选（第 5 轮）

- 新增 `_dock_connectors()`：把接口连接器（`J*`）停靠到所在功能块左边缘，纵向挑「与既有元件不冲突且最靠近其信号伙伴中位数」的位置；`emit_elk(dock_connectors=True)` 启用。
- 实测它是**双刃剑**：加法器视觉更自然（J1 在左侧、输入线不再横穿全图），但 5 条输入网要绕行，交叉从 5 涨到 14、评分 1117→1485；555 不受影响（897）。
- 因此不设为默认，而是作为第 4 个候选 `elk-dock` 参与 `--layout auto` 评分；加法器仍选 `elk-flat`（1300 < 1485）。
- 结论：几何决策同样不该靠直觉拍板——把「停靠/不停靠」也交给确定性评分。

### 2026-12-01 审查器与布线细化（第 6 轮）

- 视觉审查器不再裁决连通性：提示词明确「渲染前已做网表逐网回读，导线只是靠近电源符号/标签不算连接，只有共享端点或 junction 才算」。此前 555 被误报「C2 接到 +5V」，导致 status=fail，而 ERC 与网表回读都是 0 差异。
- 电源轨 stub 与电源符号进入障碍集合（`Rect ±4.45mm` + `router.mark`），后续信号线不再横穿电源引脚；代价是 555 ELK 线长 +5mm，但视觉上少一类「像短路」的线。
- 回归：LED `status=warning`（elk 82 分两轮 pass）、555 `status=warning`（classic 787 分两轮 pass、0 label）、加法器 `status=pass`（elk-flat 1300、ERC 9 warning、网表 0）。

### 2026-12-01 折弯代价调优（第 7 轮）

- A* 的 `TURN_COST` 从 8 提到 **24**（`NL2BOARD_TURN_COST` 可覆盖），`WIRE_COST` 保持 3：每个拐角对读者的代价远高于几毫米线长。
- 效果（ELK 候选）：555 交叉 6→3、评分 916→867；加法器 `elk-dock` 1485→1406；`classic` 与 `elk-flat` 分别仍是 555（787）与加法器（1300）的胜者。
- 说明布线参数与布局选择是两层独立的正交问题：参数调优让「候选内部更好」，候选选择保证「整体取最优」。

### 2026-12-01 电源符号直立与接口网优先（第 8 轮）

- 横向电源脚（如连接器 J1 的引脚、旋转过的 LED 阴极）先拉 5.08mm 水平引线，再竖直 7.62mm 放符号：`+5V` 永远朝上、`GND` 永远朝下，不再出现「躺在引脚旁边」的电源符号。
- 网络发射顺序改为 电源 → 含连接器的网 → 跨块网 → 块内网：连接器扇出最不灵活，先占通道可以少绕远路。
- 回归：LED 选 `elk`（98 分，ERC 0）、555 选 `classic`（787 分，ERC 0）、加法器选 `elk-flat`（1300 分，ERC 9 warning、网表 0）。

### 2026-12-01 折弯度量修正（第 9 轮）

- `_bends()` 之前恒返回 0（占位实现），评分里「折弯」这一项等于没算。改为按端点图统计：两条互相垂直的导线共享一个端点 = 一个折弯；T 型（3 条以上）与直线穿过不算。
- 修正后 LED 4 个折弯、555 23 个折弯，评分整体上移（LED 82→106、555 787→810），但三例的引擎选择不变：LED=elk、555=classic、加法器=elk-flat。
- 教训：评分项必须验证「非零且随图变化」，否则会悄悄退化成所有权重里最弱的一环。

### 2026-12-01 小设计走链式 placer（第 10 轮）

- `--layout auto` 对 **元件数 ≤ 4** 的设计直接使用 classic：手写 placer 会把「电阻 + LED + 连接器」这种串联链摆成一条线，而 ELK 分层会摆成回环（长度更短但在图上要多跟两个弯）。
- 其余设计仍走四候选评分；LED 用例恢复为一条主干（ERC 0、网表 0、两轮 pass）。

### 2026-12-01 端口约束与候选合法性校验（第 11 轮）

- `elk.py` 增加二次布局：先用 `FIXED_SIDE` 跑一遍，再按「每条边对端端口的 y 重心」写 `elk.port.index`，以 `elk.portConstraints=FIXED_ORDER` 重跑。ELK 只有 `FIXED_ORDER` 才会真正尊重端口序号（`FIXED_SIDE` 下 index 被忽略，实测两种写法的输出完全一样）。
- 效果：加法器 `1471.9mm / 6 交叉 / 1277`（原 `1795.8 / 2 / 1472`），成为新候选 `elk-ports`；555 不受影响（`940`），LED 仍是 classic。
- 新增候选合法性闸门：`_candidate_score()` 对每个候选导出网表并跑 `check_netlist`，不通过的分差 `+10000×(1+mismatch)` 排到最后。**几何分再低也不能让短路的图胜出。**
- 由此暴露一个真实缺陷：同一条加法器提示词再次生成时，五个引擎全部出现网表 mismatch（8~13 个），ERC 14 条。此前该用例能过，说明发射器对某些拓扑（多单元 + 多连接器的密集摆放）仍有短路路径；校验闸门现在会把它判成 `fail` 而不是假 `pass`。

### 里程碑与提交对照

| 日期 | 里程碑 | 验证方式 |
| --- | --- | --- |
| 11-20 | 发射器 spike | 手写 LED IR → ERC 0 |
| 11-20 | MVP 流水线 | LED 提示词端到端 pass |
| 11-20 | 布局/布线重写 | LED 0 折弯、555 pass、网表回读 0 mismatch |
| 11-20 | 网页应用 + `.env` | Chrome/HTTP 冒烟 + `/api/run`、`/api/modify` pass |
| 11-23 | 多单元 + 密集布局 + 电源区 | 加法器 18 元件 pass |
| 11-23 | 簇内聚（按芯片成簇排序） | 加法器两轮 pass、ERC 0、网表 0 |
| 11-23 | 四项布线优化（定向/排序/电源总线/文字避让） | 加法器 pass、555 ERC 0、单测 11 通过 |
| 11-24 | 一键启动脚本（start.bat/ps1/sh） | SmokeTest：`/api/runs` → 200 |
| 11-27 | plan 模式 + KiCAD-MCP-Server 后端 | 计划评审通过；LED / 555 走 MCP ERC+渲染 pass |
| 11-27 | 独立分析（kicad-happy）+ 证据门禁 + 三态判定 | 95/95 原理图可解析；分析摘要进 review2；`--strict-analyzer` 消融臂 |
| 11-27 | PCB 设计规则吸收（pcbcalc）+ 连接器/文字/去重修正 | `22 tests OK`；555/LED 走 MCP 双审 pass、ERC 0、网表 0 |
| 11-27 | 功能区方框 + 中文标签 + A3 自适应 | 555 三框、LED 两框图；ERC 0、网表 0、双审 pass |

## 参考资料

- KiCAD-MCP-Server：<https://github.com/mixelpixx/KiCAD-MCP-Server>
- 知乎《…KiCad MCP + plan 模式…》：<https://zhuanlan.zhihu.com/p/2068000857023583744>（正文需登录，本文仅作思路参考）
- KiCad CLI 文档：<https://docs.kicad.org/9.0/en/cli/cli.html>
- ELK layered：<https://eclipse.dev/elk/reference/algorithms/org-eclipse-elk-layered.html>
- netlistsvg：<https://github.com/nturley/netlistsvg>
- Weave（原理图生成流水线）：<https://arxiv.org/abs/2607.03835>
- Schemato（LLM 画原理图的评测）：<https://arxiv.org/abs/2411.13899>

## 致谢

符号库格式参考 KiCad 官方文档与 `kicad-cli` 行为；布局/布线思路参考 ELK layered、netlistsvg 的超边拆解与 SPAR 的 A* 迷宫布线；MCP 路线参考 KiCAD-MCP-Server 与上述知乎文章，详见设计报告。
