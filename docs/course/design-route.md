# 总体设计路线与工作规划

> 历史存档：本稿写于项目启动前，当时项目名为 `nl2board`；现名 `KiCad-PCB-Agent`。正文中的旧名与目录结构仅作历史记录，不代表当前仓库。

> 课程：AI Agent 电路板设计 · 大作业（8 周项目制）
> 文档状态：v0.1 方案稿（待确认后进入 W1 实施）
> 约束：全程不读取、不参考 `old/` 与 `pcb-agent/`；本项目为独立实现。

---

## 0. 一句话结论

把「自然语言 → 电路板」做成一条**编译式 Agent 流水线**：

> 自然语言 ──LLM──> 结构化需求 Spec ──LLM+积木库──> 电路中间表示 IR ──确定性代码──> 校验/修复 ──发射器──> KiCad 原理图 ──官方 CLI──> ERC/网表/SVG/BOM ──进阶──> PCB 布局布线 ──> DRC 闭环

LLM 只出现在「理解需求」「生成设计意图」「按诊断改设计」三个节点，其余全部是可测试的确定性代码。
这样做的直接好处：**出错可定位、结果可回归、Token 可控、答辩讲得清**——正好对应评分表里的「架构讲得清、实验有数据、关键决策能解释」。

---

## 1. 需求解构与得分地图

| 评分项 | 分值 | 评分依据 | 我们的对应动作 |
| --- | --- | --- | --- |
| 基础功能 | 40 | 五步全通，一句话产出可打开的 KiCad 原理图 | 流水线 S0–S5，主用例 + 3 个回归用例 |
| 进阶挑战 | 20 | 任选挑战完成并验证 | 主选「多 Agent 协作」+「ERC/DRC 闭环」，自动布线作为加分尝试 |
| 设计报告 | 20 | 架构清晰、实验有数据、有失败案例 | 从第一天起埋点（trace/token/轮次），W7 出消融表 |
| 答辩演示 | 10 | 现场 5 分钟讲清「教会 AI 做了什么」 | 3–5 分钟真实录屏 + 5 分钟 PPT 脚本 |
| 过程表现 | 10 | 每周 check-in、commit 留痕 | 每周一个「可演示增量」+ 固定 commit 规范 |

基础五步（课件原文）与本方案的映射：

| 课件步骤 | 我们的实现 | 产出物 |
| --- | --- | --- |
| 01 环境搭建 | `doctor` 自检命令（Python/KiCad/LLM/路径） | `doctor.txt` |
| 02 自然语言 → BOM | S0 需求解析 + S1 选型 → BOM | `bom.csv` / `bom.json` |
| 03 电路连接关系生成 | S1 电路综合 → IR（引脚级网络表） | `design.json` |
| 04 导入 KiCad 生成原理图 | S4 发射器 → `.kicad_sch`（自包含） | `board.kicad_sch` |
| 05 简单交互修正 | NL → Patch → 重跑流水线 | 新 revision + diff |

---

## 2. 环境事实（已实测，不是假设）

| 项 | 结论 | 影响 |
| --- | --- | --- |
| KiCad | **已安装 10.0.7**，位置 `F:\KiCard`（不在 PATH） | 课程要求 KiCad 8；产物按 **KiCad 8 文件格式**输出，用 10 的 CLI 验证（向后兼容） |
| `kicad-cli` | 可用：`version` / `sch erc` / `sch export netlist|svg|bom` / `pcb drc` | **无需 GUI**即可自动校验，闭环可行 |
| ERC/DRC JSON | 支持 `--format json --exit-code-violations` | 机器可读诊断，可直接喂给修复节点 |
| `pcbnew` Python | `F:\KiCard\bin\python.exe`（3.11.5）`import pcbnew` → 10.0.7 | PCB 用官方 API 生成，比手写文件安全 |
| 符号/封装库 | 224 个 `.kicad_sym`、155 个 `.pretty` | 覆盖 Arduino/ATmega/555/常用阻容 |
| 系统 Python | 3.13.7 | 原理图/流水线主程序用它；PCB 阶段调 KiCad 自带 3.11.5 |
| LLM | `DEEPSEEK_API` 可用，`api.deepseek.com/models` 返回 200 | 有真实模型可跑，不需要等课程密钥 |
| ngspice | 未安装 | 仿真评测不作为首选进阶项 |
| 网络 | Python HTTPS 正常（curl 的 schannel 报错属本机 curl 问题） | 可下载依赖 |
| Git | 2.56 | 每周 commit 留痕 |

已实测跑通（用 KiCad 自带 demo 工程验证）：ERC 0 违规、网表导出、SVG 导出、BOM CSV、PCB DRC 0 违规，全部退出码 0。
注：在 DSH 沙箱内跑 `kicad-cli` 会刷 `HKCU\Software\kicad-cli` 注册表告警（沙箱禁写注册表），不影响功能；项目在自己的 shell 里跑无此噪音。

---

## 3. 总体架构

```
                    ┌──────────── 知识层（确定性资产）────────────┐
                    │ 积木库 blocks/*.yaml   板型库 boards/*.yaml │
                    │ 符号引脚索引（从 .kicad_sym 解析）          │
                    └───────────────────┬────────────────────────┘
                                        │ 检索/约束
自然语言 ──► S0 需求解析 ──► S1 电路综合 ──► S2 静态校验 ──► S4 KiCad 发射 ──► S5 官方验证
             (LLM)          (LLM)          (纯代码)          (纯代码)          (kicad-cli)
                                ▲              │ 诊断                │                │
                                └──── S3 修复 ◄┘                    │                │ ERC 违规
                                     (LLM patch，≤3 轮)             ▼                ▼
                                                            原理图/SVG/BOM    S6 PCB 布局布线
                                                                              (pcbnew + A*)
                                                                                   │
                                                                              S7 DRC 闭环
                                                                              (kicad-cli drc)
```

七段职责：

| 段 | 输入 → 输出 | 实现 | 为什么放这里 |
| --- | --- | --- | --- |
| S0 需求解析 | 一句话 → `spec.json` | LLM + JSON Schema | 只做「把话说清楚」，不碰电路细节 |
| S1 电路综合 | `spec` + 积木库 → `design.json`(IR) | LLM 选块/连线/赋值 | 引脚级连接是幻觉重灾区，用积木库收敛自由度 |
| S2 静态校验 | IR → `diagnostics[]` | 纯 Python 规则引擎 | 确定性、可单测、0 Token |
| S3 修复 | 诊断 → `patch[]` → 新 IR | LLM 只输出最小补丁 | 补丁小、可审计、收敛可观测 |
| S4 发射 | IR → `.kicad_sch` / `.kicad_pro` / `sym-lib-table` | 纯 Python S 表达式写入 | 嵌入 `lib_symbols`，文件自包含，换机器也能打开 |
| S5 验证 | 工程 → ERC/网表/SVG/BOM | `kicad-cli` 子进程 | 用官方实现当「裁判」，不自己造标准 |
| S6/S7 进阶 | IR → `.kicad_pcb` → DRC | `pcbnew` + 自研布局/布线 + `kicad-cli pcb drc` | 官方 API 保证文件合法，DRC JSON 驱动修复 |

### 3.1 关键设计决策（含备选与否决理由）

| # | 决策 | 备选方案 | 选择理由 |
| --- | --- | --- | --- |
| D1 | **不驱动 GUI**，直接生成文本格式 + `kicad-cli` 验证 | pyautogui / Actiona 点 KiCad 界面 | GUI 自动化不可回归、不可并行、录屏易翻车；CLI 可进 CI、可做实验数据 |
| D2 | LLM 输出 **IR（JSON）**，不输出 S 表达式 | 让模型直接写 `.kicad_sch` | 语法/坐标/UUID 一处错就整文件打不开；JSON 可校验、可修复、可 diff |
| D3 | 引脚用**符号名**引用（`U1:XTAL1`），发射时查库转编号 | LLM 直接给 pin number | 模型记不住 TQFP-32 的引脚号，但记得住 XTAL1/VCC；查库是确定性的 |
| D4 | 引入**参数化积木库**（复位/晶振/去耦/稳压/LED/排针…） | 纯自由生成网表 | 把「电路常识」沉淀成资产，成功率与可解释性都高；同时保留 free 模式做消融 |
| D5 | 修复只允许**最小 Patch**，最多 3 轮 | 让模型整份重写 | 省 Token、避免「改好一个坏三个」、轮次可统计 |
| D6 | 所有 LLM 调用 `temperature=0` + 响应缓存 + 用量日志 | 默认参数 | 实验可复现，报告能给出成本/时延数据 |
| D7 | 双模式：`free`（纯 LLM）与 `block`（积木引导） | 只做一种 | 天然形成对照实验，报告「实验有数据」 |
| D8 | 产物按 `runs/<id>/` 版本化，含 trace | 覆盖式输出 | 交互修正可对比、失败案例可复盘、答辩可回放 |
| D9 | 不引入 SKiDL / kicad-skip / FreeRouting | 直接用现成库 | SKiDL 只出网表仍要画图；kicad-skip 绑定文件格式且黑盒；FreeRouting 需 Java 且与 DRC 口径不一致。自研发射器是本题的核心工作量，也最能讲清楚 |

### 3.2 数据契约（核心，先定死再写代码）

`spec.json`

```json
{
  "board_type": "arduino_minimal",
  "title": "Arduino 最小系统板",
  "supply": {"vin": "7-12V", "rails": ["5V", "3V3"]},
  "functions": ["mcu_core", "reset", "crystal_16mhz", "power_ldo_5v", "status_led", "io_header"],
  "constraints": {"max_components": 40, "layer_count": 2, "board_mm": [60, 45]},
  "notes": "带 ISP 下载口，LED 串联 1k 限流"
}
```

`design.json`（IR）

```json
{
  "meta": {"design_id": "arduino_minimal", "revision": 2, "supply": "5V"},
  "components": [
    {"ref": "U1", "lib_id": "MCU_Microchip_ATmega:ATmega328P-AU", "value": "ATmega328P-AU",
     "footprint": "Package_QFP:TQFP-32_7x7mm_P0.8mm", "block": "mcu_core"}
  ],
  "nets": [
    {"name": "VCC", "class": "power", "pins": ["U1:VCC", "C1:1", "R1:1"]},
    {"name": "XTAL1", "class": "signal", "pins": ["U1:XTAL1", "Y1:1", "C2:1"]}
  ],
  "no_connect": ["U1:PB0"]
}
```

`diagnostic.json`

```json
{"code": "V020", "severity": "error", "target": "U1",
 "message": "U1 的 VCC 引脚缺少 100nF 去耦电容",
 "hint": {"op": "add_component", "block": "decoupling_cap", "args": {"near": "U1", "value": "100nF"}}}
```

`patch.json`（修复/交互共用同一套操作）

```json
[{"op": "set_value", "ref": "C1", "value": "100nF"},
 {"op": "add_net", "name": "LED_A", "pins": ["D1:A", "R2:2"]}]
```

---

## 4. 校验规则清单（S2，确定性）

| 码 | 规则 | 目的 |
| --- | --- | --- |
| V001 | JSON Schema / 引用完整性 | 结构不崩 |
| V010 | 单引脚网络（除 `no_connect`） | 抓悬空 |
| V011 | refdes 重复 / 非法 | 抓命名冲突 |
| V012 | 电源短路（VCC 与 GND 同网） | 抓致命错 |
| V013 | 必需引脚未连接（MCU 电源/复位/晶振） | 抓漏连 |
| V020 | 每个电源引脚必须有去耦电容 | 电路常识 |
| V021 | 复位上拉 + 按键 | 电路常识 |
| V022 | 晶振负载电容成对出现 | 电路常识 |
| V023 | LED 必须串限流电阻 | 电路常识 |
| V024 | 稳压器输入/输出电容 | 电路常识 |
| V030 | 引脚名在符号库中不存在 | 抓幻觉 |
| V031 | `lib_id` / `footprint` 在库中不存在 | 抓幻觉 |
| V032 | 封装焊盘数与符号引脚数不匹配 | 抓选型错 |

S5 再把 `kicad-cli` 的 ERC 违规按类型映射回 IR 目标（如 `pin_not_connected`、`power_pin_not_driven`、`label_dangling`），进入同一套修复流程。

---

## 5. 仓库结构

```
nl2board/
├─ README.md                 # 5 分钟跑通：环境、安装、命令、示例
├─ pyproject.toml
├─ configs/default.yaml      # 模型、路径、轮次上限、板型
├─ src/nl2board/
│  ├─ cli.py                 # generate / chat / eval / doctor / open
│  ├─ llm.py                 # 客户端、重试、缓存、usage 日志
│  ├─ schema.py              # pydantic：Spec / IR / Patch / Diagnostic
│  ├─ prompts/               # spec.md / design.md / repair.md / patch.md（版本化）
│  ├─ knowledge/
│  │  ├─ blocks/*.yaml       # 参数化子电路（含端口契约）
│  │  ├─ boards/*.yaml       # 板型 archetype
│  │  └─ pin_index.json      # 符号引脚索引（构建期生成，可缓存）
│  ├─ stages/                # analyze / synthesize / validate / repair / emit_sch / emit_pcb / verify / report
│  ├─ kicad/
│  │  ├─ sexpr.py            # S 表达式读写（保留格式、稳定输出）
│  │  ├─ symbols.py          # .kicad_sym 解析 + 引脚名→编号
│  │  ├─ sch_writer.py       # IR → .kicad_sch（嵌入 lib_symbols、确定性 UUID、自动布局）
│  │  ├─ pcb_builder.py      # IR → .kicad_pcb（经 KiCad 自带 python 的 pcbnew）
│  │  └─ cli.py              # kicad-cli 封装（erc/netlist/svg/bom/drc，JSON 优先）
│  ├─ routing/               # 网格 A*、拆线重布、DRC 修复
│  └─ agents/                # 多 Agent：analyst / designer / critic / repairer
├─ tests/{unit,integration,golden}/
├─ eval/prompts.yaml         # 12 条测试需求 + 期望要点
├─ runs/                     # 生成物（gitignore，保留 2 个样例）
└─ docs/                     # 架构图、报告素材、答辩脚本
```

命名说明：新项目叫 **nl2board**，与 `pcb-agent/` 无任何代码/文档关系；README 会写明「独立实现 + AI 使用声明」。

---

## 6. 进阶挑战选择

| 挑战 | 难度 | 是否选 | 方案要点 | 验收 |
| --- | --- | --- | --- | --- |
| DRC 检查闭环 | ★★★ | ✅ 主选 | `kicad-cli pcb drc --format json --exit-code-violations` → 分类（间距/未连/丝印/板边）→ 修复动作（移件/重布/调间距）→ 重跑，≤5 轮 | 目标板 DRC 0 error、0 unconnected，记录轮次 |
| 多 Agent 协作 | ★★★★ | ✅ 主选 | Analyst / Designer / Critic / Repairer 四角色，固定契约 + 有界轮次 + `trace.jsonl`；对比单 Agent 指标 | 同一批 prompt 下成功率/轮次/Token 对照表 |
| 自动布局布线 | ★★★★ | ⚪ 尝试 | 布局：积木分区 + 力导向/退火；布线：双层网格 A* + 拆线重布 | 小板可全布通；失败则如实写失败案例 |
| 仿真软件评测 | ★★★★★ | ❌ 不选 | 本机无 ngspice，且与主线耦合弱 | — |

选择理由：DRC 闭环和多 Agent 都**只依赖已装好的工具链**、可量化、可写进报告，且两者共享同一套「诊断 → 修复」骨架，边际成本低。自动布线放在 W6 后半段作为弹性任务，做不成不伤主线。

### 6.1 多 Agent 契约（防「聊天式空转」）

| 角色 | 输入 | 输出 | 工具 | 轮次 |
| --- | --- | --- | --- | --- |
| Analyst | 一句话 | `spec.json` + 澄清问题（最多 2 个） | 无 | 1 |
| Designer | spec + 积木库摘要 | `design.json` | 积木检索 | 1 |
| Critic | IR + 诊断 + ERC | 评审意见（结构化） | 校验器、kicad-cli | 1/轮 |
| Repairer | 评审意见 + 诊断 | `patch.json` | 无 | ≤3 |

关键：Agent 之间传的是**结构化对象**，不是自然语言长文；每个角色的输出都要过 Schema 校验，失败即重试一次，再失败降级到单 Agent 路径。

### 6.2 DRC 闭环流程

```
IR ─► 布局（分区+力导向+退让）─► 布线（电源优先，A*，拆线重布）
   ─► pcbnew 写 .kicad_pcb ─► kicad-cli pcb drc --format json
   ─► 分类：clearance / unconnected / silk / edge / courtyard
   ─► 修复：移件 / 旋转 / 重布该网 / 调整板框余量
   └─► 直到 0 error 或 5 轮（超限则输出「最佳一轮 + 失败归因」）
```

---

## 7. 8 周工作规划

| 周 | 主题 | 具体任务 | 里程碑（可演示） |
| --- | --- | --- | --- |
| W1 | 环境 + 可行性门禁 | `doctor` 自检；仓库骨架；**发射器 spike**：手写 3 元件原理图（电阻+LED+电源），`kicad-cli` ERC=0 且 SVG 正常 | 脚手架跑通 + 格式可行性结论 |
| W2 | LLM 与数据契约 | LLM 客户端（重试/缓存/日志）；Spec/IR/Patch Schema；free 模式跑通「一句话 → BOM」 | 会写工具调用（真实 API） |
| W3 | 连接表 + 校验修复 | 引脚名解析；积木库 v1（4 个块）；校验规则 V001–V032；修复闭环 ≤3 轮 | MVP：一句话 → BOM + 网表 JSON |
| W4 | 原理图发射器 | `sch_writer`：嵌入 lib_symbols、确定性 UUID、积木分区自动布局、电源全局标签；主用例出图 | **提前交付**：KiCad 可打开的原理图 |
| W5 | 交互修正 + 稳健性 | REPL/`chat`：NL→Patch、diff 预览、revision 管理；3 个板型回归；README 5 分钟跑通 | 原理图生成 + 改需求演示 |
| W6 | PCB + DRC 闭环 | 布局算法；双层 A*；`pcb_builder`；DRC JSON → 修复环；3D/2D 预览 | 一块板的 DRC 0 error |
| W7 | 多 Agent + 实验 | 四角色编排；12 条 prompt × 2 模式 × 2 消融跑批；失败归因；报告数据表 | 闭环通过 + 实验数据齐 |
| W8 | 交付 | 报告定稿、3–5 分钟录屏、5 分钟 PPT、答辩演练、仓库整理 | 正式交付 |

> 若时间被压缩，按「W1→W2→W3→W4→W5→W7→W8」顺序砍 W6（自动布线），保留 DRC 闭环的最小演示（布局级 + 小板）。

每周固定节奏：周一列 3 个可验收目标 → 周中 commit ≥3 次 → 周日录 60 秒进展片段（同时是答辩素材）。

---

## 8. 实验设计（报告 20 分的关键）

| 实验 | 变量 | 指标 | 产出 |
| --- | --- | --- | --- |
| E1 主实验 | 12 条需求 × {free, block} | JSON 合法率、校验通过率、ERC=0 率、修复轮次、Token、时延 | `eval/results.csv` + 主表 |
| E2 消融 | 校验器 {开, 关}；修复 {开, 关}；积木库 {有, 无} | ERC=0 率、平均轮次、平均 Token | 消融表（证明每个模块有用） |
| E3 失败分析 | 全部失败样本 | 归类：引脚幻觉/漏去耦/电源短/ERC 未连/布线失败 | 失败案例表 + 典型 trace |
| E4 进阶对比 | 单 Agent vs 多 Agent；DRC 修复 {开, 关} | 成功率、轮次、时延、DRC 违规数 | 进阶对比表 |

指标定义写死，脚本一键复跑（`nl2board eval --suite eval/prompts.yaml --out eval/results.csv`），报告里贴命令与版本号。

---

## 9. 风险登记

| # | 风险 | 概率/影响 | 对策 |
| --- | --- | --- | --- |
| R1 | 本机 KiCad 10，课程要求 8，格式不兼容 | 中/高 | 产物固定 `(version 20231120)`（KiCad 8 格式）；用 10 的 CLI 验证向后兼容；README 注明 8/9/10 均可开；有条件再装 8 复验 |
| R2 | 手写 `.kicad_sch` 打不开 / 符号显示问号 | 中/高 | W1 设**门禁 spike**；`lib_symbols` 全量内嵌（自包含）；ERC + SVG 双验证；失败则退回 kicad-skip 作为兜底 |
| R3 | LLM 引脚/器件幻觉 | 高/中 | 引脚名解析 + V030/V031 校验 + 修复；积木库收敛自由度 |
| R4 | 自动布线布不通 | 高/中 | 限定 2 层、小板、0.25/0.2mm 规则；拆线重布；允许「部分布线 + 如实报告」 |
| R5 | 周进度掉队 | 中/高 | 每周一个可演示增量；W4 提前出原理图，把风险前移 |
| R6 | 学术诚信 | 低/高 | 报告附 AI 使用声明；保留 prompt/trace；不读禁用目录；引用注明出处 |
| R7 | 评测机环境差异 | 中/中 | README 5 分钟 + `doctor`；路径全部可配置；不硬编码 `F:\KiCard` |
| R8 | Token 成本 | 中/低 | 缓存 + 只传诊断摘要 + 轮次上限 |

---

## 10. 交付物与验收

| 交付物 | 完成标准 |
| --- | --- |
| 代码仓库 + README | 助教按 README 5 分钟内跑出原理图；含环境要求、安装、命令、示例输出 |
| 设计报告 | 需求分析 / 架构 / Prompt 设计 / IR 与校验 / KiCad 生成 / 进阶 / 实验数据 / 失败案例 / AI 使用声明 |
| 演示视频 3–5 min | 真实录屏：一句话 → 日志 → KiCad 打开 → 改需求 → ERC/DRC → 数据 |
| 答辩 PPT | 6–8 页：痛点 / 架构 / 关键决策 / Demo / 数据 / 失败与反思 |
| 过程留痕 | 每周 commit + check-in 记录 |

演示视频分镜（3–5 分钟）：0:00 问题与目标 → 0:20 一句话输入 → 0:40 流水线实时日志（Spec/IR/校验/修复）→ 1:30 KiCad 打开原理图并 ERC → 2:20 追问「把电容换成 100nF」看 diff → 3:10 PCB/DRC（若有）→ 3:40 实验数据与结论。

---

## 11. 立即可执行（D0–D3）

1. **D0**：建 `nl2board` 骨架 + `doctor`（检测 Python / KiCad / kicad-cli / LLM / 库路径），输出环境报告。
2. **D1**：发射器 spike——3 元件原理图（VCC、R、LED、GND），要求 `kicad-cli sch erc` 0 违规、SVG 可渲染、KiCad 能打开。**这是 go/no-go 门禁**。
3. **D2**：搭 LLM 客户端 + Spec/IR Schema，跑通「一句话 → BOM JSON」。
4. **D3**：引脚索引 + 校验器 v0 + 主用例 IR 初稿，打通「IR → 原理图」。

---

## 12. 待确认的 3 个选择

1. **主演示板型**：建议 `ATmega328P-AU 最小系统`（芯片级，最能体现能力）+ `555 呼吸灯`（小板，回归测试用）；也可先用 Arduino 模块级快速出效果。
2. **进阶组合**：建议「多 Agent 协作 + ERC/DRC 闭环」；自动布线作为弹性项。
3. **是否补装 KiCad 8**：建议不装（不影响交付），产物按 8 格式输出并在 README 声明兼容 8/9/10；若课程明确要求现场用 8 打开，再补装复验。
