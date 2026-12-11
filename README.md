# KiCad-PCB-Agent

用一句中文描述电路需求，生成可用 KiCad 打开的原理图；加 `--pcb` 再生成 PCB。

项目是课程作业和研究原型，不是生产工具。2026-12-09 四个真实用例的第三方评分为 **2.6 / 5**，复杂板仍会失败。先用它做小规模电路、做教学演示、做设计检查，不要把输出直接投产。

## 1. 它能做什么，不能做什么

能做的事：

- 从自然语言生成 KiCad 8 格式的原理图，文件版本 `20231120`。
- 生成 PDF、SVG、PNG 预览、网表、BOM 和单文件 `preview.html`。
- 可选生成 PCB：选封装、布局、布线、DRC、审计和视觉评审。
- 对每次生成给出 `pass`、`warning`、`incomplete`、`fail` 四态结论，并保留完整中间产物；失败时留证据，不静默交付。

不能做的事：

- 不保证复杂板可制造。ESP32-S3 用例仍有 38 个 DRC error、24 个未连接网络。
- 不替代硬件工程师。封装、引脚、电源树、安规仍要人工复核。
- 不导出 Gerber 或钻孔文件。流程到 `.kicad_pcb` 和 DRC 为止。
- 不覆盖所有电路类型。当前适合几十个器件以内的电源、LED、分压、555、简单 MCU 扩展板。

## 2. 关键机制

**模型只写结构化 IR。** LLM 输出 JSON，描述元件、网络、参数和布局关系。它不写 S 表达式，不填坐标，不画走线。符号、封装、坐标和文件语法由确定性代码生成。

**先确认简报，再生成。** 交互式入口先给出设计简报（功能、接口、电源、验收），用户确认后才进入计划和生成；批处理入口把同一份简报写进 `runs/<id>/`，便于事后核对。

**网表回读是硬门禁。** 原理图发射后，用 `kicad-cli` 导出网表，再与 IR 声明的网表逐引脚比对（校验项 V040、V041）。不一致就判 `fail`，不导出交付物，也不进入 PCB。

**布局是多候选的。** `--layout auto` 同时跑 `classic` 和 `elk` 两套布局，按几何指标评分取优；布线用迷宫搜索。只有网表一致、ERC 通过的候选才参与比较。ELK 需要 Node 依赖（`cd tools/elk && npm install`）；没装时 `auto` 只用 `classic`。

**审查分两轮。** 第一轮只审网表字段，第二轮看渲染图。第二轮要求问题带稳定 code 和可复算 evidence。P0 问题必须给 `fail`，不能靠一句“看起来可以”放行。

**PCB 有独立审计。** `pcb_audit.py` 不调用 LLM，直接读 `.kicad_pcb` 和 IR，按规则 ID 输出带实测数字的 finding。规则覆盖 courtyard 重叠、焊盘映射、keepout、间距、未连接网络等。

**状态按 fail-closed 计算。** 确定性检查有 error、视觉审查有 blocker、pre-PCB gate 不通过、PCB 审查失败，都会落到 `fail`。视觉审查不可用时至少给 `warning`，不会当成通过。CLI 和网页共用同一套流程；网页默认连 PCB 一起生成。

**检查按成本排序。** 先跑 schema、引脚、ERC 和网表，再跑布局布线，最后跑 PCB 审计和视觉审查；前面失败，后面不跑，避免在昂贵阶段才发现小错。

**失败先分类再返工。** 缺件、错值、错拓扑回设计修复；unrouted、DFM、约束不满足只重建布局一次，且只在指标更优时替换；不把“重跑过”当成“修好了”。

**同一份契约、同一套 ID、固定栅格。** IR、schema 和 board contract 是唯一字段来源；文档、规则、代码共用 P1xx、FOOTPRINT-001 等编号；排序和栅格固定，同一 IR 的输出可复现。

## 3. 一次 `run` 的六个阶段

1. 解析需求，生成 design brief 和电路 IR；默认先计划、再审查计划。字段和布局约束见 [docs/pcb-design-contract.md](docs/pcb-design-contract.md)。
2. 第一轮子智能体审批，检查网表字段、器件型号、引脚连接。
3. 发射 `.kicad_sch`，跑 ERC，回读网表，做几何审计；不合格就返修，默认最多 2 轮。
4. 导出 PDF、SVG、PNG、网表和 BOM。
5. 可选 PCB：选封装、布局、布线、DRC、审计、PCB 审查；pre-PCB gate 不过时直接阻断。
6. 第二轮视觉审查，生成 `preview.html`，汇总最终状态。

## 4. 快速开始

目标：从 clone 到看到第一张原理图，约 5 分钟。

### 4.1 前置条件

| 依赖 | 要求 | 验证环境 |
| --- | --- | --- |
| Python | 3.10 或更高 | 3.13.7 |
| KiCad | 8.0 或更高 | 10.0.7 |
| LLM API | OpenAI 兼容接口 | DeepSeek `deepseek-flash` |

KiCad 不是 pip 依赖。`emit` 需要 KiCad 符号库；`run`、`web`、`doctor` 还需要 `kicad-cli`；`--pcb` 还需要 KiCad 自带的 Python（`pcbnew`）。不装 KiCad 时，`pcbcalc` 和 `list` 可用，生成类命令会失败。

### 4.2 安装

```bash
git clone https://github.com/liuyubin8056/AI-Agent-of-PCB-Design.git KiCad-PCB-Agent
cd KiCad-PCB-Agent
python -m pip install -e .
```

macOS / Linux 若没有 `python` 命令，把上面的 `python` 换成 `python3`。Windows 用 `py -3` 也可以。

### 4.3 配置 `.env`

```bash
cp .env.example .env
```

Windows `cmd` 用：

```bat
copy .env.example .env
```

编辑 `.env`，至少填三项：

```dotenv
LLM_API_KEY=sk-your-key
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-flash
```

`.env` 已被 gitignore；程序依次读当前目录和项目根的 `.env`，同名键以 `.env` 为准。

### 4.4 自检

```bash
python -m kicad_pcb_agent doctor
```

正常输出类似：

```text
[ok]   python 3.13.7
[ok]   kicad-cli: C:\Program Files\KiCad\10.0\bin\kicad-cli.exe version 10.0.7
[ok]   symbols: C:\Program Files\KiCad\10.0\share\kicad\symbols (22905 symbols)
[ok]   pymupdf (PDF -> PNG for visual review)
[ok]   llm: https://api.deepseek.com model=deepseek-flash key=sk-e...97ec
[ok]   runs dir writable
doctor: all good
```

失败项的处理：

| 输出 | 处理 |
| --- | --- |
| `kicad-cli not found` | 安装 KiCad，或在 `.env` 设置 `KICAD_CLI` |
| `symbols missing` | 设置 `KICAD_SYMBOL_DIR` 指向 `share/kicad/symbols` |
| `pymupdf` | `python -m pip install pymupdf` |
| `LLM key` | 检查 `.env` 的 `LLM_API_KEY` |
| `runs dir` | 确认项目目录可写 |

### 4.5 先跑离线示例

这一步不调用 LLM，只验证 KiCad 符号库和发射器：

```bash
python -m kicad_pcb_agent emit examples/led_5v.json --out runs/_emit_demo
```

预期输出：

```text
wrote runs\_emit_demo\schematic.kicad_sch
```

用 KiCad 打开这个文件，应看到 5V 电源、330Ω 限流电阻、红色 LED 和 GND。

### 4.6 跑一次完整生成

```bash
python -m kicad_pcb_agent run "5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯"
```

命令会打印运行目录和最终状态。典型耗时 1 到 3 分钟。`python -m kicad_pcb_agent list` 可列出历史运行。

要连 PCB 一起生成：

```bash
python -m kicad_pcb_agent run "5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯" --pcb
```

### 4.7 启动网页

```bash
python -m kicad_pcb_agent web --port 8765
```

浏览器会自动打开 `http://127.0.0.1:8765`。不想自动打开就加 `--no-browser`。端口被占用时换一个：

```bash
python -m kicad_pcb_agent web --port 8877
```

网页默认同时生成 PCB；提交任务时可以取消 PCB 选项。

### 4.8 KiCad 路径

Windows 推荐在 `.env` 里用正斜杠，路径按实际安装位置改：

```dotenv
KICAD_CLI=C:/Program Files/KiCad/10.0/bin/kicad-cli.exe
KICAD_SYMBOL_DIR=C:/Program Files/KiCad/10.0/share/kicad/symbols
KICAD_PYTHON=C:/Program Files/KiCad/10.0/bin/python.exe
```

原生反斜杠 `C:\Program Files\KiCad\10.0\...` 也能读；在 Git Bash 里改用 `/c/Program Files/...` 并加引号，或直接给反斜杠路径加引号。macOS 把 `KICAD_CLI` 指向 `/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli`，符号库指向 `Contents/SharedSupport/symbols`。Linux 用 `/usr/bin/kicad-cli` 和 `/usr/share/kicad/symbols`。`KICAD_PYTHON` 指向带 `pcbnew` 的 Python，系统 Python 通常没有这个模块。

### 4.9 跑测试

```bash
python -m pytest tests -q -p no:cacheprovider --basetemp=.pytest-tmp
```

当前结果：`245 passed`，约 150 秒，不调用 LLM。

## 5. 三个演示案例

`demo/cases/` 下有三个只读快照：

| 目录 | 电路 | 结果 |
| --- | --- | --- |
| `demo/cases/01_divider` | 12V 到 3.3V 电阻分压，带去耦 | PCB 15×31mm，DRC 0 error / 0 unconnected，audit 88/100 pass，5 条丝印 warning |
| `demo/cases/02_esp32_gated` | ESP32-S3、I2C 传感器、USB-C 供电 | pre-PCB gate 通过，但 PCB 64×60mm，38 DRC error / 24 unconnected，audit 19/100 fail |
| `demo/cases/03_bq_blocked` | BQ24295 充电、电源路径、3.3V | pre-PCB gate 拦截，`SIM-EN-001`，未生成 PCB |

案例 01、02、03 分别对应基准报告里的分压、ESP32-S3、BQ24295 三个用例。基准报告和完整评分见 [docs/benchmark-2026-12-09.md](docs/benchmark-2026-12-09.md)。

自检快照：

```bash
python demo/verify.py
```

最后一行是 `✅ 演示材料自检通过（快照口径，不代表所有板均可用）`。看单个案例摘要：

```bash
python demo/summary.py 01_divider
python demo/summary.py 02_esp32_gated
python demo/summary.py 03_bq_blocked
```

重新生成案例 01 的 PCB：

```bash
python -m kicad_pcb_agent pcb --design demo/cases/01_divider/02_design.json --out runs/_demo_divider
```

演示步骤和讲解口径见 [demo/RUNBOOK.md](demo/RUNBOOK.md)。

## 6. 状态、退出码和产物

### 6.1 四种状态

| 状态 | 含义 | CLI 退出码 |
| --- | --- | --- |
| `pass` | 确定性检查无 error，两轮审查通过且无 warning | 0 |
| `warning` | 确定性检查通过，但视觉审查不可用、审查有 warning，或 PCB 有 DRC error / 未连接 | 1 |
| `incomplete` | 审查开启，但缺少必需的审查产物 | 2 |
| `fail` | schema、ERC、网表、几何、视觉 blocker、pre-PCB gate 或 PCB 审查失败 | 3 |

`incomplete` 和 `fail` 都不算成功。`warning` 表示文件可用，但需要人工确认。

### 6.2 `runs/<run_id>/` 里有什么

| 文件 | 内容 |
| --- | --- |
| `manifest.json` | 运行元数据、状态、统计、产物列表 |
| `preview.html` | 单文件预览，内联 SVG |
| `schematic.kicad_sch` | 原理图源文件 |
| `schematic.pdf` / `.png` | 打印和预览 |
| `erc.json` | KiCad ERC 结果 |
| `netlist.net` | 从原理图导出的网表 |
| `bom.csv` | 物料清单 |
| `02_design.json` | 最终设计 IR |
| `09_pre_pcb_gate.json` | 进入 PCB 前的闸门 |
| `pcb/pcb.kicad_pcb` | PCB 源文件，生成 PCB 时存在 |
| `pcb/pcb.png` | PCB 预览，DRC 失败时会被隐藏 |
| `11_pcb_audit.json` | PCB 规则审计 |
| `11_pcb_review.json` | PCB 审查结论 |
| `llm_calls.jsonl` | 每次模型调用的记录 |

PCB 未过 DRC 或评审时，`pcb.png`、`pcb3d.png` 会被删除，`preview.html` 不显示板图，但源文件和审查报告保留。

## 7. 目录结构

```text
KiCad-PCB-Agent/
├── src/kicad_pcb_agent/
│   ├── cli.py              # 命令入口：doctor / run / emit / pcb / list / web
│   ├── webapp.py           # 网页会话、运行列表、修改指令
│   ├── pipeline.py         # 七阶段编排、重试、候选比较、状态汇总
│   ├── design_brief.py     # 需求澄清与可确认的设计简报
│   ├── clarify.py          # 缺参数时追问用户
│   ├── planner.py          # 先计划、再独立评审计划
│   ├── prompts.py          # 设计 / 初审 / 视觉审查 / 修复 / 修改 Prompt
│   ├── schema.py           # IR 结构与字段校验
│   ├── validate.py         # 网表逐引脚比对（V040/V041）
│   ├── emitter.py          # .kicad_sch 发射
│   ├── layout.py           # classic 布局与 ELK 入口
│   ├── elk_emit.py         # ELK 结果转回 IR
│   ├── pcb.py              # 封装选择、布局、布线
│   ├── pcb_audit.py        # 不调用 LLM 的 PCB 审计
│   ├── board_contract.py   # 板框、层数契约
│   ├── footprints.py       # KiCad 封装库探测
│   ├── knowledge/          # blocks.json 与 loader.py
│   └── web/index.html      # 单页前端
├── tests/                  # 245 个离线测试
├── examples/               # 可离线发射的 IR JSON
├── demo/                   # 三个案例、RUNBOOK、verify.py
├── tools/
│   ├── kicad_pcb/          # build_board.py、via_repair.py
│   └── elk/                # 可选 ELK 布局（Node，需 npm install）
├── docs/
│   ├── design-report.md    # 最终设计报告
│   ├── DEVELOPMENT.md      # 开发方法与原则
│   ├── DEVELOPMENT_LOG.md  # 开发日志与踩坑记录
│   ├── pcb-design-contract.md
│   ├── pcb-rule-catalog.md
│   ├── review-policy.md
│   ├── simulation-review.md
│   ├── benchmark-2026-12-09.md
│   ├── external-reference-evaluation.md
│   ├── course/             # 答辩大纲、幻灯片、课程要求
│   └── archive/            # 历史留档
├── pyproject.toml
├── .env.example
├── start.sh / start.bat    # 一键启动网页
└── runs/                   # 运行产物，git 忽略
```

关键内容的位置：

| 想知道什么 | 先看哪里 |
| --- | --- |
| 一次 run 怎么编排、状态怎么判 | `src/kicad_pcb_agent/pipeline.py` |
| Prompt 有哪些角色、硬规则是什么 | `src/kicad_pcb_agent/prompts.py`、`planner.py` |
| IR 有哪些字段、板框怎么约定 | `docs/pcb-design-contract.md`、`src/kicad_pcb_agent/schema.py` |
| 网表怎么比对 | `src/kicad_pcb_agent/validate.py` |
| 原理图怎么发射 | `src/kicad_pcb_agent/emitter.py` |
| 布局、布线、建板 | `src/kicad_pcb_agent/layout.py`、`pcb.py`、`tools/kicad_pcb/build_board.py` |
| PCB 审计和规则 ID | `src/kicad_pcb_agent/pcb_audit.py`、`docs/pcb-rule-catalog.md` |
| 知识包和积木定义 | `src/kicad_pcb_agent/knowledge/` |
| 网页交互 | `src/kicad_pcb_agent/webapp.py`、`web/index.html` |
| 演示怎么跑 | `demo/RUNBOOK.md`、`demo/verify.py` |
| 开发过程和决策 | `docs/DEVELOPMENT_LOG.md` |
| 完整设计与取舍 | `docs/design-report.md` |

## 8. 文档地图

| 文档 | 读它解决什么问题 |
| --- | --- |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | 开发方法论：为什么这样拆流程、每条原则落在哪段代码 |
| [docs/DEVELOPMENT_LOG.md](docs/DEVELOPMENT_LOG.md) | 开发日志、踩坑记录、历史决策 |
| [docs/pcb-design-contract.md](docs/pcb-design-contract.md) | IR 和 PCB 的唯一字段契约，改代码前先看 |
| [docs/pcb-rule-catalog.md](docs/pcb-rule-catalog.md) | 稳定的 PCB 规则 ID、优先级、所属阶段 |
| [docs/review-policy.md](docs/review-policy.md) | 审查证据要求、P0 判定、返修分流 |
| [docs/simulation-review.md](docs/simulation-review.md) | 行为契约、仿真覆盖和 `SIM-*` 规则 |
| [docs/benchmark-2026-12-09.md](docs/benchmark-2026-12-09.md) | 四个真实用例的评分、失败原因和改进项 |
| [docs/design-report.md](docs/design-report.md) | 最终设计报告：需求、架构、Prompt/Skill、开发历程、实验与参考 |
| [docs/course/defense-outline-3to5min.md](docs/course/defense-outline-3to5min.md) | 3–5 分钟答辩大纲、逐字稿和 Q&A |
| [docs/course/defense-slides.pptx](docs/course/defense-slides.pptx) | 8 页答辩幻灯片（6 页正文 + 1 页作业要求对照备用 + 1 页结论；含可编辑全流程图） |
| [docs/course/](docs/course/) | 答辩脚本、幻灯片和课程要求 |
| [docs/archive/](docs/archive/) | 历史阶段报告，只作留档 |

新手顺序：README → `docs/DEVELOPMENT.md` → `docs/pcb-design-contract.md` → 基准报告。

## 9. 已知边界

1. **整体评分 2.6 / 5。** 四个用例分别为 4.3、1.9、2.2、2.1。简单分压可用，ESP32 和充电板仍失败。
2. **封装错误在建板前阻断。** pre-PCB gate 的 `FOOTPRINT-001` 比对符号引脚集合与封装焊盘集合；`NE555D` 被选成 `DIP-4`（缺 5/6/7/8 脚）这类错误会在进入 PCB 前报 error。
3. **PCB 封装库自动探测。** `config.find_kicad_footprints()` 优先读 `KICAD_FOOTPRINT_DIR`，否则从 `kicad-cli` 或符号库路径推导。未安装 KiCad 时 PCB 阶段不可用。
4. **不生成制造文件。** 没有 Gerber、钻孔、坐标文件。要投产需自己在 KiCad 里补全并复核。
5. **仿真覆盖不全。** 未建模的节点可能被当成 0V。BQ 用例实际选的是 BQ24230（无电源路径），`SYS` 未建模被当 0V，导致 `U2:EN` 判错；gate 阻断结论正确，但阻断理由错位。
6. **PCB 重建能力有限。** 某些失败只会重排布线顺序，不改布局和间距；候选更差时保留原板。
7. **状态语义有过不一致。** 基准报告记录 BQ 用例“PCB 被阻断但最终 `warning`”。当前判定表已把 `pcb_blocked` 映射为 `fail`，但历史 `runs/` 里的 `manifest.json` 仍是当时的状态。
8. **依赖外部 LLM。** prompt 会发送到你配置的 API。运行记录和产物只写本地 `runs/`。
9. **不用于生产。** 本项目适合教学、演示和设计辅助。任何要打样的板子都要经过人工原理图复核、DRC 复核和 DFM 检查。

## 10. 参考与致谢

完整清单（含许可证、用途和对应设计）见[设计报告第 12 节](docs/design-report.md#12-参考与致谢)。这里只列对实现影响最大的资料。

### 论文与方法

- [Schemato，arXiv:2411.13899](https://arxiv.org/abs/2411.13899)：LLM 生成原理图的可编译性研究，说明“先生成网表、再发射文件”的必要性。
- [Weave，arXiv:2607.03835](https://arxiv.org/abs/2607.03835)：分层布局与往返连通性校验，启发了本项目的网表回读硬门禁。
- [Constraint Graph-based Irregular PCB Legalization，DAC 2025](https://doi.org/10.1109/DAC63849.2025.11133304)：合法化中的间距与约束图模型。
- [ELK layered 算法](https://eclipse.dev/elk/reference/algorithms/org-eclipse-elk-layered.html)：ELK 布局候选的层分配依据。

### 开源项目

| 项目 | 用途 | 使用方式 |
| --- | --- | --- |
| [kicad-happy](https://github.com/aklofas/kicad-happy) | 原理图规则分析器，补 ERC 不覆盖的电源树、去耦、ESD、几何近连 | 运行时调用，不复制源码；MIT |
| [ELK / elkjs](https://github.com/kieler/elkjs) | 可选布局后端 | `tools/elk` 的 npm 依赖；EPL-2.0 |
| [KiCAD-MCP-Server](https://github.com/mixelpixx/KiCAD-MCP-Server) | 早期可选 KiCad 工具后端 | 接口思路 |
| [PCB-Agent-Teams](https://github.com/Zane456/PCB-Agent-Teams) | 多 Agent 分工、结构化回传、门禁回退 | 思路 |
| [pcb-agent-workflow](https://github.com/John-owo/pcb-agent-workflow) | 网表等价门禁、release checks、“摘要不是证据” | 思路 |
| [pcba-design-skills](https://github.com/Keitark/pcba-design-skills) | 审查 rubric 的组织方式 | 思路 |
| [netlistsvg](https://github.com/nturley/netlistsvg) | 超边拆分与原理图可读性 | 思路 |
| [Freerouting](https://freerouting.org/llms-full.txt) | net class、keepout、rip-up 布线策略 | 思路 |
| [tscircuit](https://github.com/tscircuit/circuit-json-to-kicad) | 电路 JSON → KiCad 的数据模型对照 | 思路 |

### 规范与文档

- [KiCad CLI](https://docs.kicad.org/9.0/en/cli/cli.html) 与 [PCB 编辑器](https://docs.kicad.org/9.0/en/pcbnew/pcbnew.html)：ERC、网表导出、DRC 的命令与返回格式。
- [IPC-2221](https://www.ipc.org/TOC/IPC-2221.pdf)、IPC-2222、IPC-7351、IPC-A-610：线宽、间距、焊盘和验收阈值。
- [Espressif ESP32-S3 硬件设计指南](https://docs.espressif.com/projects/esp-hardware-design-guidelines/zh_CN/latest/esp32s3/pcb-layout-design.html)：天线 keepout、电源去耦、USB 走线。
- [TI 电源路径管理文档](https://www.ti.com/lit/an/slvaeri/slvaeri.pdf)：BQ24295/BQ24230 的 Power Path 与使能逻辑。
- [USB-IF 文档](https://www.usb.org/documents)：USB Type-C 的 CC 电阻与 Source/Sink 角色。
- [JLCPCB 设计规则](https://jlcpcb.com/blog/pcb-design-rules-best-practices)：两层板线宽/间距预算与 DFM 阈值。

### 博客与社区

- [知乎《KiCad MCP + plan 模式》](https://zhuanlan.zhihu.com/p/2068000857023583744)：计划先行 + 工具调用的思路参考。
- [DeepSeek 分享《测试一句话生成电路板的智能体》](https://chat.deepseek.com/share/bwtvata9vc51tuu6ki)：四个基准用例的来源。
- [awesome-pcb-workflow](https://github.com/salitronic/awesome-pcb-workflow)：PCB 工具与工作流索引。

引用边界：kicad-happy 通过 `external.py` 在运行时调用，仓库不复制其源码；ELK 以 npm 依赖使用；表中标“思路”的项目未拷贝代码。AI 使用声明见[设计报告附录 B](docs/design-report.md#附录-bai-使用声明)。

## 11. 许可

MIT License，见 [LICENSE](LICENSE)。
