# KiCad-PCB-Agent 设计报告

| 项目 | 内容 |
| --- | --- |
| 课程 | AI Agent 电路板设计大作业 |
| 项目 | KiCad-PCB-Agent：自然语言 → KiCad 原理图 / 双层 PCB |
| 代码版本 | 2026-12-10 最终版（提交号见仓库 `git log`） |
| 运行环境 | Python 3.13、KiCad 10.0.7、DeepSeek `deepseek-flash` |
| 仓库 | <https://github.com/liuyubin8056/AI-Agent-of-PCB-Design> |

## 摘要

本项目把一句中文电路需求编译成 KiCad 8 原理图，并可选继续生成双层 PCB。它没有让模型直接画图，而是把“生成”拆成可以分别检查的几步：模型只输出结构化的电路描述（IR）；代码负责选符号、定坐标、布线和写文件；KiCad 的 ERC、网表回读和 DRC 负责判断结果能不能用。任何一步出现 error，本次运行就判 `fail`，不用一张看起来正确的图交付。

这样做的原因来自实测。2026-12-09 的四个真实用例中，系统能把简单分压做到 DRC 0 error、审计 88 分；但也会把 NE555 的 8 脚芯片装进 4 焊盘封装，DRC 仍然是 0/0；还会把 BQ24295 换成没有电源路径的 BQ24230。四个用例的第三方总评是 **2.6 / 5**。项目后续的改进，几乎都在回答同一个问题：怎样让“看起来对”变成“可以被证明对”，以及怎样让失败尽早暴露。

本文记录最终设计、Prompt 与知识包的分工、模型/用户/代码的协作边界、从 11 月到 12 月的开发过程、实验结果和失败案例。开发流水账见 [DEVELOPMENT_LOG.md](DEVELOPMENT_LOG.md)，方法论见 [DEVELOPMENT.md](DEVELOPMENT.md)。

## 1. 需求与交付范围

### 1.1 课程要求与本项目的对应

| 课程要求 | 本项目的实现 | 可核对的位置 |
| --- | --- | --- |
| 环境搭建 | `doctor` 检查 Python、`kicad-cli`、符号库、PDF 渲染、LLM、运行目录 | README 4.4 |
| 自然语言 → BOM | `run` 输出 `bom.csv`，器件含型号、参数、封装 | `runs/<id>/bom.csv` |
| 引脚级连接 JSON | IR 的 `components` / `nets` / `no_connect`，引脚写成 `REF:PIN` | [pcb-design-contract.md](pcb-design-contract.md) |
| 生成 KiCad 原理图 | 确定性发射 `.kicad_sch`，KiCad 8 格式 `20231120` | `emitter.py` |
| 简单交互修正 | 网页会话、修改指令、子 run 保留父 run | `webapp.py`、`/api/modify` |
| 进阶：自动布局布线 | classic / labels / ELK 多候选，迷宫布线 | `layout.py`、`pcb.py` |
| 进阶：DRC 闭环 | 建板 → DRC 回读 → 审计 → 审查 → 重建或阻断 | `pipeline.py`、`pcb_audit.py` |
| 进阶：多 Agent 协作 | 需求澄清、计划、计划评审、设计、原理图评审、修复、PCB 评审、视觉审查分工 | `clarify.py`、`planner.py`、`prompts.py`、`pcb_review.py` |
| 进阶：仿真评测 | ngspice 直流工作点 + `SIM-*` 规则 + 四用例基准 | `behavior.py`、[benchmark-2026-12-09.md](benchmark-2026-12-09.md) |

### 1.2 范围

适用：几十个器件以内的电源、LED、分压、555、简单 MCU 扩展板；教学演示；生成后的设计检查。

不适用：复杂高速板、射频板、需要阻抗/叠层控制的板、直接投产。项目不导出 Gerber 和钻孔文件，流程到 `.kicad_pcb`、DRC 和审计为止。

## 2. 问题定义

“让模型写出一段 KiCad 文件”不是最难的部分。实测暴露的是另外三类问题：

1. **假干净**：NE555 用例的 DRC 是 0 error / 0 unconnected。因为封装只有 4 个焊盘，5/6/7/8 脚的网络根本不存在，DRC 没有东西可报。文件能打开，板子不能用。
2. **晚发现**：同一颗 NE555，错误要到 PCB 审计才暴露；BQ24295 被换成 BQ24230，也要到行为仿真和门禁才停。越晚发现，返修越贵。
3. **数值幻觉**：分压用例只有 18.46mA，审查报告却写“+12V 干线满足 1.0A 预算”。结论读起来专业，但和设计无关。

因此项目把问题改写成：**怎样把“这块板对不对”变成一组可执行、可复算的检查，并让检查结果决定交付状态。**

三条设计边界由此确定：

- 模型只表达“要什么电路”，不表达“画在哪里、线怎么走”。
- 连通性只认 KiCad 导出的网表，不认图片观感，也不认模型自己的声明。
- 检查没过就不交付；失败要留下证据，不能降级成一句“基本可用”。

## 3. 总体设计

### 3.1 分层

| 层 | 负责 | 不负责 |
| --- | --- | --- |
| 交互层 | 网页会话、需求简报、运行列表、修改指令、报告展示 | 不判断电路对错 |
| 编排层 | 阶段顺序、重试、候选比较、状态汇总、产物落盘 | 不发明电路 |
| 模型层 | 需求理解、选型、计划、IR、修复、审查建议 | 不写 S 表达式、不填坐标 |
| 确定性层 | schema/引脚校验、布局、布线、发射、网表比对、审计 | 不猜用户意图 |
| KiCad 工具层 | 符号库、ERC、网表导出、DRC、PDF/SVG | 不替项目做取舍 |

### 3.2 一次 `run` 的顺序

| # | 阶段 | 谁执行 | 产物 | 失败后果 |
| --- | --- | --- | --- | --- |
| 1 | 需求澄清 → 设计简报 | 模型 + 用户确认 | 设计简报 | 范围不清则追问；用户不确认不进入 |
| 2 | 计划与独立评审 | 模型 ×2 | 计划、计划评审 | 评审不过则返修 |
| 3 | 设计 IR 与原理图评审 | 模型 ×2 | IR、`review1` | 评审不过则返修 |
| 4 | 多候选发射 + ERC + 网表回读 | 代码 + `kicad-cli` | `.kicad_sch`、网表 | 不合格候选淘汰；全不合格 fail |
| 5 | 导出 | `kicad-cli` | PDF/SVG/PNG/网表/BOM | 不干净则标记 withheld |
| 6 | 视觉审查（原理图渲染后） | 模型 | `review2` | 只降级为 warning，不改判 |
| 7 | PCB 门禁 → 建板 → DRC → 独立审计 → PCB 评审 | 代码 + 模型 | `.kicad_pcb`、审计、评审 | 门禁不过 `pcb_blocked`；评审阻断 fail |
| 8 | 汇总 | 代码 | `manifest.json`、`preview.html` | 四态之一 |

顺序的原则是“便宜的检查放前面”：schema 和引脚检查在毫秒级，ERC 和网表在秒级，布局布线在几十秒，PCB 审计和视觉审查最贵。前面失败，后面不跑。

### 3.3 数据契约

IR 只描述四件事：元件（`ref`、`lib_id`、`value`、`footprint`、`block`）、网络（`name`、`pins`、`class`）、不连接引脚、板级意图（尺寸、层数、布局关系）。

布局意图只允许关系，不允许坐标：`near`、`edge`、`keepout`、`fixed`，以及 `route_first`、`layer`、`width_mm`。模型写“R7 要靠近 J1”，代码决定具体放在哪一格。这样模型的选择可以被审查，几何错误也不会被误认为“模型画错了”。

最终状态只有四种：

| 状态 | 含义 |
| --- | --- |
| `pass` | 确定性检查无 error，两轮审查无 warning |
| `warning` | 文件可用，但有需要人工确认的项 |
| `incomplete` | 审查开启但缺少必需产物 |
| `fail` | 任一硬检查失败，或 PCB 被阻断 |

`pcb_blocked` 现在映射为 `fail`。这条改动来自基准里 BQ 用例“板子被阻断、最终却是 warning”的误导。

### 3.4 项目结构：关键内容在哪里

目录按“谁负责什么”划分，不按文件类型堆放。报告里提到的每个机制，都能在下面这些位置找到对应实现：

```text
KiCad-PCB-Agent/
├── src/kicad_pcb_agent/
│   ├── cli.py              # 命令入口：doctor / run / emit / pcb / list / web
│   ├── pipeline.py         # 七阶段编排、重试、候选比较、状态汇总
│   ├── design_brief.py     # 需求澄清与可确认的设计简报
│   ├── clarify.py          # 缺参数时追问用户
│   ├── planner.py          # 先计划；PLAN_SYSTEM / PLAN_CRITIC_SYSTEM
│   ├── prompts.py          # 设计、初审、视觉审查、修复、修改 Prompt
│   ├── schema.py           # IR 结构与字段校验
│   ├── validate.py         # 网表逐引脚比对（V040 / V041）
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
│   └── elk/                # 可选 ELK 布局（Node）
├── docs/                   # 契约、规则、报告、课程材料
├── pyproject.toml
├── .env.example
├── start.sh / start.bat
└── runs/                   # 运行产物，git 忽略
```

| 报告里的内容 | 代码 / 文档位置 |
| --- | --- |
| 七阶段、重试、四态汇总 | `src/kicad_pcb_agent/pipeline.py`（`run`、`_final_status`） |
| 多角色 Prompt 与硬规则 | `src/kicad_pcb_agent/prompts.py`、`planner.py` |
| IR 与板框契约 | `docs/pcb-design-contract.md`、`src/kicad_pcb_agent/schema.py`、`board_contract.py` |
| 网表硬门禁 | `src/kicad_pcb_agent/validate.py`、`emitter.py` |
| 布局、布线、建板 | `src/kicad_pcb_agent/layout.py`、`pcb.py`、`tools/kicad_pcb/build_board.py` |
| 独立 PCB 审计与规则 ID | `src/kicad_pcb_agent/pcb_audit.py`、`docs/pcb-rule-catalog.md` |
| 知识包与积木库 | `src/kicad_pcb_agent/knowledge/`、`docs/DEVELOPMENT.md` 的“Prompt、知识包与 Skill 的分工” |
| 网页交互与会话 | `src/kicad_pcb_agent/webapp.py`、`web/index.html`、`session_store.py` |
| 四个案例与演示 | `docs/benchmark-2026-12-09.md`、`demo/cases/`、`demo/RUNBOOK.md` |
| 开发过程与失败复盘 | `docs/DEVELOPMENT_LOG.md`、本报告第 7、9 节 |

报告正文只写文件路径，不写容易过期的行号；需要逐行定位时，用函数名或规则 ID 在对应文件里搜索即可。

## 4. Prompt 设计

### 4.1 多个角色，不是一个万能提示词

| Prompt | 角色 | 输入 | 输出 |
| --- | --- | --- | --- |
| `clarify._SYSTEM` | 需求澄清助手 | 用户原话、已确认字段 | 追问 + 设计简报 |
| `PLAN_SYSTEM` | 计划工程师 | 用户需求、符号目录、可复用积木 | 功能块、选型、电源轨、接口、验收点、风险 |
| `PLAN_CRITIC_SYSTEM` | 独立计划评审 | 需求 + 计划 | `pass/fail` + `P1xx` 问题 |
| `DESIGN_SYSTEM` | 设计工程师 | 需求、计划、目录、知识包 | 完整 IR JSON |
| `REVIEWER1_SYSTEM` | 独立原理图评审 | IR、网表 | `review1` 结论 + evidence |
| `REPAIR_SYSTEM` | 修复工程师 | 原 IR + 问题列表 | 完整修正后的 IR |
| `REVIEWER2_SYSTEM` | 视觉审查 | 原理图渲染图 | 极性、标注、遮挡建议 |
| `pcb_review.REVIEW_SYSTEM` | PCB 评审 | DRC、审计 finding、预览图 | 带 evidence 的结论 |

拆开的原因不是“多 Agent 听起来高级”，而是这几种判断互相冲突：设计者倾向于把图画完，评审者才愿意说“这里不对”。同一个上下文里让模型既设计又验收，通常会放过自己的错误。

### 4.2 设计 Prompt 的硬规则

`DESIGN_SYSTEM` 有 17 条规则，按作用分四组：

**选型与引脚**

- 只能用目录里存在的 `lib_id`，不能发明符号。
- 引脚写成 `REF:PIN`；符号有引脚名时用名字，没有时用编号。
- 位号唯一，按 `R/C/D/U/J...` 前缀从 1 开始。
- 多单元芯片（74HC86、74HC00 等）每个使用到的门单独一条，共用同一 `ref`，用 `unit` 区分；逻辑芯片还要补电源单元。

**电气**

- 每个信号网至少两个引脚；电源网用标准名和 `power` 类。
- 每个 IC 的 VCC/VDD 配 100nF 去耦。
- LED 必须串限流电阻。
- 除 `no_connect` 外不许有悬空引脚；对外输入输出必须经过连接器。

**需求忠实**

- 一个功能只实现一次，不额外加“指示灯”“测试点”分支。
- 用户点名的型号（ESP32-S3、BQ24295、OLED）必须保留，不能用连接器或“待定”替代。
- 不编造性能数字，不声称拓扑不支持的“独立控制”。
- 每个器件带一个中文功能块名，供原理图分区和布局使用。

**输出格式**

- 只输出 JSON，不要 markdown，不要解释；字段和类型固定。

这些规则的共同点是：每一条都能在生成后被代码检查，或者能在失败案例里找到对应物。写不进检查的“风格要求”不放进硬规则。

### 4.3 先计划，再独立评审

计划阶段不让模型直接写网表，只让它回答人类工程师开工前会问的问题：分成哪几个功能块、每块用什么器件、电源从哪来、对外接口在哪、验收看什么、有哪些假设和风险。

评审 Prompt 是独立的，开头明确写“你没有写这份计划”。检查顺序固定：功能覆盖、选型合理性、连通性、可绘制性、指定型号、是否重复实现、是否编造指标。两个稳定错误码：

- `P105`：同一功能被实现两次（两条 LED 指示链、两个相同的 RC 定时器）。
- `P106`：用户点名的芯片/模式缺失，或被替换成连接器。

计划评审不是装饰。它把“选错料”和“多画一条支路”挡在 IR 之前，比生成完再返修便宜。

### 4.4 修复 Prompt：改根因，不许删证据

`REPAIR_SYSTEM` 接收完整问题列表，要求逐条处理，并遵守：

- 返回完整 JSON，不返回 diff，不返回散文。
- 保持原有位号和用户意图；不改与问题无关的网络。
- 缺引脚就把引脚接回正确的网；并网就把两个网分开，而不是删掉一个。
- 不许为了消错删元件或删网；确实要换件，用目录里的等价件并在 `notes` 说明。
- 修完必须能再次通过同一套检查。

这条约束直接来自一次失败：早期为了让 ERC 变绿，曾出现“删掉网络让错误消失”的倾向。删证据比留错误更危险，因为下一次运行看不出板子少了什么。

### 4.5 知识注入：按阶段取，不整本塞

Prompt 不携带全部规则。`_knowledge(stage, prompt, budget=1200)` 按阶段、标签、优先级从 `knowledge/` 选 Markdown 知识包，整包进出，不截断；知识包缺失或损坏时返回空，不阻断主流程。

这样做的原因有两个：一是上下文预算，二是可维护性。PCB 布局规则改了，改 Markdown 并补一条测试即可，不用在几百行 Prompt 里找位置。

### 4.6 Prompt 的几次修正

| 现象 | 根因 | 修正 |
| --- | --- | --- |
| 中文“方波/振荡/占空比”只生成 4 个被动件 | 中文功能词没有映射到 555 定时器积木 | 补中文关键词到符号/积木的映射，并在计划阶段要求功能块覆盖 |
| 模型输出被截断，JSON 不完整 | `max_tokens` 不足 | 识别 `finish_reason=length`，递增上限重试 |
| 返回 `{"type":"json_object"}` 包了一层 | 模型套了信封 | `_balanced_objects()` 提取完整对象，`_unwrap_design()` 剥信封 |
| 74 系列多单元芯片只画了一个门 | 模型不知道一个封装里有多个 unit | Prompt 增加 unit 规则、目录引脚表标 `u1/u2`，并补电源 unit |

这些修正都不是“换个更聪明的模型”能解决的。它们说明 Prompt 的职责是**把领域约束说清楚**，而不是指望模型自己补齐 KiCad 的符号语义。

## 5. Skill 与知识包

### 5.1 三层知识

| 层 | 内容 | 存放 | 何时进入 |
| --- | --- | --- | --- |
| 仓库知识 | PCB 布局、电源、USB、RF、DFM、评审规则、可复用积木 | `src/kicad_pcb_agent/knowledge/` | 生成/审查时按阶段选入 Prompt |
| 工作区 Skill | `kicad`（kicad-happy 分析器）、`kicad-pcb-design`、`pcb-guardrails` | DSH 工作区 `.agents/skills/` | Agent 需要方法或外部检查时调用 |
| 运行时工具 | `kicad-cli`、`pcbnew`、ngspice、ELK | 本机安装 / `tools/` | 发射、ERC、DRC、仿真、布局 |

### 5.2 仓库知识包

`knowledge/principles.md` 写通用原则，`knowledge/pcb/` 按主题拆：`layout.md`、`power.md`、`usb.md`、`rf.md`、`routing.md`、`dfm.md`、`review.md`。每个文件只回答一类问题，例如 `power.md` 讲去耦、电源路径、使能；`dfm.md` 讲线宽、间距、焊盘、丝印。

`blocks.json` 存可复用电路积木（LED 指示、555 定时、LDO、分压、I2C 上拉等）。积木只给拓扑和参数范围，位号在生成时重排，避免和用户已有位号冲突。

### 5.3 kicad-happy 的接入方式

`external.py` 调用工作区安装的 kicad-happy 分析器，读取 `.kicad_sch`，输出带 `rule_id`、`confidence`、`evidence_source` 的 finding。它补的是 ERC 不覆盖的层：电源树、去耦、ESD、器件来源、测试点、几何上的“差一点连上”。

接入时有两条纪律：

- 分析器不替代 ERC；它的结果和项目自己的诊断并列展示。
- 教学项目没有 BOM 锁定，`DS-001`、`DS-002`、`DS-003`、`SS-001`、`sourcing_gate`、`LC-007` 属于正常噪声，默认不把运行判红；只有 `--strict-analyzer` 才把 `SP-001`、`NT-001`、`RS-001` 提升为 error。

第三方代码的边界写在 [README 的参考与致谢](../README.md#10-参考与致谢)：分析器不复制进本仓库，运行时调用；许可证和原作者保留。

### 5.4 Skill 的设计原则

1. **一个 Skill 只做一类判断**。`kicad` 负责“读原理图并出规则化 finding”，不负责布局；`pcb-guardrails` 只做规则路由，不内联全部规范。
2. **输入输出固定**。脚本读文件、写 JSON；失败返回非零退出码和可读原因，不靠自然语言“大概失败了”。
3. **能确定性执行的事不写成自然语言**。网表比对、DRC 解析、封装焊盘映射都是代码；Skill 只提供方法和规则。
4. **第三方依赖显式声明**。ELK 需要 Node；kicad-happy 需要工作区 Skill；ngspice 需要本机安装。缺依赖时降级或明确报错，不静默跳过。

## 6. 模型、用户与代码的协作

### 6.1 分工

| 角色 | 决定什么 | 不能决定什么 |
| --- | --- | --- |
| 用户 | 目标、功能、接口、验收标准；是否接受结果 | 不要求用户读 IR 或 S 表达式 |
| 模型 | 需求理解、功能块划分、选型、参数、修复方案、审查建议 | 不写文件语法、不填坐标、不单独授予 pass |
| 代码 | schema、符号/引脚、布局、布线、网表比对、审计、状态 | 不发明用户没说的功能 |
| KiCad | 符号真值、ERC、网表、DRC、渲染 | 不替项目决定“是否交付” |

### 6.2 一次交互的完整链路

1. 用户输入一句需求，可附参考文本。
2. 系统生成设计简报：理解的电源、接口、功能、约束、假设和待确认问题。含糊时先问，不猜。
3. 计划与独立评审先跑；用户能看到假设和风险，必要时补充需求。
4. 设计、发射、检查、审查依次执行；网页实时显示阶段和失败原因。
5. 用户看报告：状态、分数、阻断项、证据、产物。接受，或提交修改指令。
6. 修改指令生成子 run，保留父 run；不原地覆盖历史，方便对比“改前/改后”。

### 6.3 三条契约

- **模型 ↔ 代码**：模型只提交 IR；代码只接受契约里的字段。模型越界（写坐标、写 S 表达式）会被 schema 拒绝。
- **代码 ↔ 用户**：代码不把“检查通过”翻译成“板子可用”。报告必须同时给状态、分数、阻断项和证据；用户保留最终接受权。
- **用户 ↔ 模型**：用户负责目标和验收；模型负责提出方案。需求不清时，系统提问，而不是用默认值填满。

### 6.4 失败应该怪谁

| 失败 | 责任层 | 处理 |
| --- | --- | --- |
| 选错芯片、漏功能、参数算错 | 模型 | 计划评审/IR 校验拦截；修复或 fail |
| 封装与符号不匹配 | 模型选型 + 代码门禁 | `FOOTPRINT-001` 在建板前阻断 |
| 布局重叠、走线穿 keepout | 代码 | 审计出 finding；重建或 fail |
| 仿真把未建模节点当 0V | 仿真实现 | 标“未建模”，不当作已证明 |
| 需求本身矛盾 | 用户 | 澄清问题；不自动替用户决定 |
| 状态语义错误 | 编排代码 | 回归测试锁死映射 |

这张表的作用是让讨论停在具体层，而不是笼统地说“AI 不行”或“代码有 bug”。

## 7. 开发历程

### 7.1 时间线

| 日期 | 阶段 | 触发 | 主要改动 | 结果 |
| --- | --- | --- | --- | --- |
| 11-20 | MVP | 需要一条能跑通的链路 | 确定三条约束：不驱动 GUI、固定 KiCad 8 格式、模型只出 IR | 原理图可生成、可打开 |
| 11-23 | 符号覆盖 | 74 系列、多针连接器画不出 | 多 unit、电源 unit、连接器同义词 | 加法器、NE555 能发射 |
| 11-27 | 计划与检查 | 选型和拓扑错误频繁 | 计划模式、MCP 后端、kicad-happy、三态、pcbcalc | 错误更早暴露 |
| 12-01 | 多候选 | 单一路线在某些板上必然失败 | classic/labels/ELK 并排、几何评分、网表闸门 | 不合格候选被淘汰 |
| 12-04 | 原理图加固 | 四次真实生成连续失败 | JSON 截断重试、电源总线、中文映射、稳定排序 | 39 → 50 tests |
| 12-05 | PCB MVP | 只有原理图不够 | 封装、布局、双层 A*、DRC 回读 | 简单板 0 error |
| 12-08 | 审计与重建 | “假干净”run 暴露 | 独立审计、PCB 评审、重建分流、布局意图 | 错误不再靠视觉放行 |
| 12-09 | 基准 | 需要知道真实水平 | 四个复杂度用例端到端评测 | 2.6 / 5，问题清单 |
| 12-10 | 回归 | 基准里的 P0 还会复发 | `FOOTPRINT-001` 前移、`pcb_blocked → fail`、测试补齐 | 245 tests，文档定稿 |

### 7.2 五个转折点

**从“让模型画”到“模型只写 IR”**

第一版就放弃让模型操作 KiCad GUI。GUI 操作不可复现，失败也没有稳定的错误码；同一句需求两次运行，结果可能不同。改成“模型输出 JSON、代码生成文件”后，错误可以被定位到 schema、引脚、网表或几何中的某一层。

**从“单路线”到“多候选 + 网表闸门”**

2026-12-01 的加法器用例，五个候选全部被闸门判负：8 处网表 mismatch、ERC 14 个 error。项目没有挑一个“看起来最好”的交差，而是如实 fail。这次失败确定了候选规则：先过网表，再比几何；网表不过，分数再高也不参与选优。

**从“DRC 绿”到“独立审计”**

2026-12-08 的 run `20261208-201822` 是典型：原理图 ERC 0，PCB 只有 18 个封装、3 个未连接，审计 80 分、审查 68 分 fail。系统最终判 fail，并删除 `pcb.png`，避免网页上出现一张“看起来完成了”的板图。从这天起，DRC 不再是唯一裁判，`pcb_audit.py` 用规则 ID 和实测数字补上 DRC 看不见的层。

**从“事后发现”到“建板前阻断”**

NE555 的 DIP-4 封装错误在 PCB 审计才暴露；BQ24295 被替换成 BQ24230 也要到仿真才停。2026-12-10 把“符号引脚集合 ⊆ 封装焊盘集合”做成 `FOOTPRINT-001`，放进 pre-PCB gate；`pcb_blocked` 同时改为 `fail`。这两类错误现在进不了建板阶段。

**从“评分”到“回归”**

基准报告里的 P0 问题没有停在文档里：封装可解析性、`pcb_blocked` 语义、JSON 信封、DIP-4 都补了固定输入或单元测试。测试从 39 增加到 245。基准的作用不是证明“做得好”，而是告诉下一轮该修什么。

### 7.3 教训

- **局部补丁会互相抵消**：路由器三轮 16 → 14 → 14 → 14，真正的问题是异网被并到一起；只调权重不会收敛。
- **指标要先自证**：`_bends()` 一度恒为 0，布局评分里的“折弯惩罚”是假的。指标本身也要有测试。
- **视觉模型只能建议**：它曾把“导线靠近电源符号”判成“C2 接错电源”。视觉结论不能改判确定性失败。
- **失败要分类**：设计错（错件、错值、错拓扑）回原理图；布局错（未布通、间距、keepout）才重建。两类混在一起，重建会白跑。
- **演示只认快照**：现场 LLM 结果不可复现；答辩用 `demo/cases/` 和 run ID，现场只做一次极简板重建。

## 8. 实验与结果

### 8.1 四个真实用例

2026-12-09，`deepseek-flash`，每次 `--fresh`，真实调用，不手工改 IR。

| 用例 | 复杂度 | 当时状态 | PCB / 关键结果 | 审查分 | 第三方评分 |
| --- | --- | --- | --- | --- | --- |
| 12V→3.3V 分压 | 极简 | warning | 15×31mm，DRC 0 error / 0 unconnected | 88 pass | 4.3 / 5 |
| CR2032 + NE555 1Hz | 简单 | fail | 34×31mm，DRC 0/0，但封装只有 4 焊盘 | 62 fail | 1.9 / 5 |
| ESP32-S3 + I²C + USB-C | 中等 | fail | 64×60mm，38 DRC error / 24 unconnected | 19 fail | 2.2 / 5 |
| BQ24295 充电 + 电源路径 | 困难 | warning（PCB 被阻断） | 未生成 PCB；实际选成 BQ24230 | — | 2.1 / 5 |

总体 **2.6 / 5**。这个分数不高，但它对应的是真实失败，而不是“跑不通就不算”。四个用例分别暴露了：仿真对无源网络失明、封装缺脚、布局约束不泛化、指定型号被替换。

### 8.2 当前回归

| 检查 | 结果 |
| --- | --- |
| `pytest tests -q` | 245 passed，约 150 秒，不调用 LLM |
| `demo/verify.py` | 13 项 PASS |
| 案例 01 重建 | 5 封装 / 3 网 / 27 走线；DRC 0 error / 0 unconnected；审计 88 pass |
| 案例 02 快照 | 审计 19 fail，38 DRC error / 24 unconnected |
| 案例 03 快照 | pre-PCB gate `ok=false`，`SIM-EN-001`，未建板 |

### 8.3 复现

```bash
python -m kicad_pcb_agent pcb --design demo/cases/01_divider/02_design.json --out demo/out/divider
python demo/summary.py 02_esp32_gated
python demo/summary.py 03_bq_blocked
python demo/verify.py
python -m pytest tests -q
```

完整链路需要模型凭据：

```bash
python -m kicad_pcb_agent run --pcb "用 5V 电源驱动一个 LED，串联 1k 限流电阻" --fresh
```

现场答辩不建议跑这一条：同一句 prompt 的结果依赖模型，无法保证时间与结果。用快照讲结论，用极简板重建讲流程。

## 9. 失败案例复盘

| 案例 | 现象 | 根因 | 修复 | 现在如何拦截 |
| --- | --- | --- | --- | --- |
| NE555 封装 | 8 脚 NE555D 装进 `DIP-4`，DRC 仍 0/0 | 封装选择只按名称匹配，没比较引脚集合 | `FOOTPRINT-001` 比较符号引脚与焊盘 | pre-PCB gate 阻断 |
| BQ24295 替换 | 需求 BQ24295，落成 BQ24230，电源路径丢失 | 模型选型错，无型号强制检查；仿真把 SYS 当 0V | 指定型号规则 + `SIM-EN-001` + `pcb_blocked → fail` | 门禁阻断，状态 fail |
| ESP32 布局 | 64×60mm，38 DRC error / 24 unconnected | 合法化用 bbox 不用 courtyard；near 只记账；重建只换网序 | 审计出 A111/A120/A136/CONN/KEEP；重建分流 | 审计 fail，不隐藏证据 |
| 分压仿真 | `.cir` 只有电源，`3V3_OUT=0` 却 passed | 无源网络没进仿真 | 基准记录为 P1；仿真需区分“未建模” | 报告标注，不当作已验证 |
| 视觉误判 | “C2 接错电源”，实际是导线靠近符号 | 视觉模型把几何邻近当连接 | error 降 warning，不覆盖确定性失败 | 网表说了算 |
| JSON 信封 | 返回 `{"type":"json_object"}` 包裹或多余 `}` | 模型输出格式漂移 | `_balanced_objects()` + `_unwrap_design()` | 解析失败重试，连续失败 fail |

这些案例的共同点：错误都不是“模型不会写代码”，而是**某一层缺少裁判**，或者裁判的权限放错了位置。

## 10. 取舍、局限与下一步

### 10.1 取舍

- **严格门禁 vs 通过率**：门禁越严，fail 越多。项目选择“宁可 fail，不可假 pass”。代价是简单板也可能因为丝印 warning 停在 warning。
- **确定性 vs 灵活性**：坐标和布线由代码决定，稳定、可复现，但复杂板的布局泛化仍不够。把坐标交还给模型会换来短期灵活性，失去可诊断性。
- **多候选 vs 时间**：并排跑 classic/labels/ELK 更稳，但耗时增加；没有 Node 时只能退回 classic。
- **单模型多角色 vs 多 Agent 框架**：当前用不同 Prompt 隔离“设计/评审/修复”，没有引入独立进程或消息总线。对这门课的范围，隔离职责比增加基础设施更重要。

### 10.2 局限

1. 复杂板仍会失败：ESP32 用例 38 DRC error、24 未连接。
2. 封装库自动探测依赖本机 KiCad；未安装时 PCB 阶段不可用。
3. 仿真覆盖不全，未建模节点可能被当 0V。
4. 不导出 Gerber/钻孔，不能直接投产。
5. 布局合法化还没完全按 courtyard 外廓；near 约束没有闭环重排。
6. PCB 重建主要是换网序，不改布局和间距；候选更差时保留原板。
7. 视觉审查仍是建议器，不能发现所有电气问题。
8. 依赖外部 LLM，prompt 和运行记录会写到本地 `runs/`。

### 10.3 下一步

- 用 courtyard/pad 外廓做合法化，给 near 约束加“不满足则重排/报告”的闭环。
- 仿真区分“已验证 / 未建模 / 无法判定”，不再把未知当 0V。
- 扩充封装家族校验（不只比引脚数，还比脚距、体宽、极性）。
- 增加旋转 90°/180°/270° 的 keepout 回归用例。
- 在简单板上试 Gerber 导出与 DFM 检查，仍然保持“检查不过不交付”。

## 11. 结论

这个项目真正做的不是“一句话画板”，而是给生成过程装上一套能说“不”的检查：模型只写意图，代码负责几何，KiCad 负责电气真值，用户负责目标与验收。它现在只能稳定处理小规模电路，复杂板仍会失败；但失败有原因、有证据、有状态，不会伪装成成功。

如果只留一句话：**先把“对不对”变成可执行的检查，再谈生成得有多快。**

## 12. 参考与致谢

本项目参考的资料分三类：直接影响实现的论文/代码、提供规则和方法的项目、以及只用于对照思路的资料。代码引用保留原许可证；仅借鉴思路的，在表中注明“思路”。

### 12.1 论文与方法

1. Schemato：LLM 生成原理图的可编译性研究，arXiv:2411.13899。用于确认“纯 LLM 画图”在符号/引脚层面的失败率，以及“先生成网表再发射”的必要性。<https://arxiv.org/abs/2411.13899>
2. Weave：分层布局与往返连通性校验，arXiv:2607.03835。直接启发本项目的“网表回读硬门禁”和“布局分层”。<https://arxiv.org/abs/2607.03835>
3. Constraint Graph-based Irregular PCB Legalization，DAC 2025。用于理解合法化中的间距/约束图模型。<https://doi.org/10.1109/DAC63849.2025.11133304>
4. ELK layered 算法文档。用于 `elk` 布局候选的层分配与交叉最小化。<https://eclipse.dev/elk/reference/algorithms/org-eclipse-elk-layered.html>

### 12.2 开源项目

| 项目 | 使用方式 | 许可证/说明 |
| --- | --- | --- |
| [kicad-happy](https://github.com/aklofas/kicad-happy) | 运行时调用其原理图分析器，经 `external.py` 接入；不复制源码进仓库 | MIT |
| [ELK / elkjs](https://github.com/kieler/elkjs) | `tools/elk` 的可选布局后端，`layout.js` 调用 | EPL-2.0 |
| [KiCAD-MCP-Server](https://github.com/mixelpixx/KiCAD-MCP-Server) | 早期可选后端（`--backend mcp`），现非默认 | 思路与接口 |
| [PCB-Agent-Teams](https://github.com/Zane456/PCB-Agent-Teams) | 多 Agent 分工、结构化回传、门禁回退 | 思路 |
| [pcb-agent-workflow](https://github.com/John-owo/pcb-agent-workflow) | 网表等价门禁、release checks、“摘要不是证据” | 思路 |
| [pcba-design-skills](https://github.com/Keitark/pcba-design-skills) | 审查 rubric 的组织方式 | 思路 |
| [netlistsvg](https://github.com/nturley/netlistsvg) | 超边拆分与原理图可读性 | 思路 |
| [tscircuit](https://github.com/tscircuit/circuit-json-to-kicad) | 电路 JSON → KiCad 的数据模型对照 | 思路 |
| [Freerouting](https://freerouting.org/llms-full.txt) | net class、keepout、rip-up 的布线策略 | 思路 |
| [KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools) | 双层迷宫布线与过孔策略 | 思路 |
| [awesome-pcb-workflow](https://github.com/salitronic/awesome-pcb-workflow) | PCB 工作流资料索引 | 资料 |

### 12.3 规范与厂商文档

1. KiCad CLI 文档：<https://docs.kicad.org/9.0/en/cli/cli.html>；PCB 编辑器文档：<https://docs.kicad.org/9.0/en/pcbnew/pcbnew.html>。用于 `kicad-cli sch export netlist`、ERC、DRC 的命令与返回格式。
2. IPC-2221（印制板设计通用标准）、IPC-2222（刚性板分标准）、IPC-7351（焊盘图形）、IPC-A-610（验收条件）。用于线宽、间距、焊盘和 DFM 规则的阈值来源。<https://www.ipc.org/TOC/IPC-2221.pdf>
3. Espressif ESP32-S3 硬件设计指南。用于天线 keepout、电源去耦、USB 走线等检查项。<https://docs.espressif.com/projects/esp-hardware-design-guidelines/zh_CN/latest/esp32s3/pcb-layout-design.html>
4. TI 电源路径管理文档（BQ24295/BQ24230 系列）。用于理解 Power Path、SYS 输出和使能逻辑；BQ 用例的根因分析依据。<https://www.ti.com/lit/an/slvaeri/slvaeri.pdf>
5. USB-IF 文档与 USB Type-C 规范。用于 CC 电阻、Source/Sink 角色和 VBUS 检查。<https://www.usb.org/documents>
6. JLCPCB 工艺能力与设计规则。用于两层板 0.10mm 线宽/间距预算和 DFM 阈值。<https://jlcpcb.com/blog/pcb-design-rules-best-practices>

### 12.4 博客与社区资料

1. 知乎《KiCad MCP + plan 模式》——早期“计划先行 + 工具调用”的思路参考（正文需登录）。<https://zhuanlan.zhihu.com/p/2068000857023583744>
2. DeepSeek 分享《测试一句话生成电路板的智能体》——四个基准用例的来源。<https://chat.deepseek.com/share/bwtvata9vc51tuu6ki>
3. [awesome-pcb-workflow](https://github.com/salitronic/awesome-pcb-workflow) —— PCB 工具与工作流索引。

### 12.5 致谢

感谢课程提供的题目、算力与评审框架；感谢上述开源项目的作者。项目中的错误由作者负责，不代表这些资料或工具的质量。

## 附录 A：提交物与复现入口

- 安装与运行：[README](../README.md)
- 开发方法与原则：[DEVELOPMENT.md](DEVELOPMENT.md)
- 开发日志：[DEVELOPMENT_LOG.md](DEVELOPMENT_LOG.md)
- 基准报告：[benchmark-2026-12-09.md](benchmark-2026-12-09.md)
- 答辩大纲：[course/defense-outline-3to5min.md](course/defense-outline-3to5min.md)
- 演示手册：[demo/RUNBOOK.md](../demo/RUNBOOK.md)

## 附录 B：AI 使用声明

开发过程中使用 AI 编程助手完成代码、文档和本报告的起草与修改；需求判断、方案取舍、运行验证和最终提交由作者负责。报告中的每个“通过”都对应仓库里的测试或 `demo/` 快照；历史基准的原始 run 保留在作者本机，未随仓库分发。引用的第三方代码、规则和思路已在第 12 节注明。
