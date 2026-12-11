# 开发方法论：让生成的电路板“看起来对”而且“能用”

这份文档写给接手仓库的人。安装与使用见 README；这里回答一个更窄的问题：同样的 LLM、同样的 KiCad，本项目靠什么把“图能打开、DRC 是绿的、板子却不能用”的比例压下来，以及每条做法落在哪段代码、哪份文档。

一句话结论：项目不信任任何单一模型的判断。它把生成拆成 IR 校验 → 多候选发射 → ERC → 网表回读 → 分层审查；确定性环节由不依赖 LLM 的代码把关，审查环节由另一个模型独立复核，过不了就不交付。

每条原则按四段写：一句话原则、具体做法、为什么（只用仓库里查得到的数字与案例）、位置（`文件:行号`）。行号对应 2026-12-10 的 dev 分支；改动代码后请同步复核。

## 先认识五个对象

- **IR**：模型输出的结构化设计（元件、网、参数、布局意图）。它是模型能触及的最深层，见原则 1。
- **确定性校验**：IR 合法性 + KiCad ERC + 网表回读，三者的 error 汇总为 `deterministic_failed`。
- **PCB 审计（audit）**：不依赖 KiCad 与 LLM，直接读 `.kicad_pcb` 与 IR，按规则 ID 出带实测数字的 finding。
- **PCB 审查（review）**：模型按 12 项 checklist 给结论，但必须服从审计、DRC 与 evidence 规则。
- **重建决策（rebuild）**：根据问题类型决定“换布局重来”还是“回原理图改图”。

## 开发流程总览：7 个阶段

| # | 阶段 | 谁负责 | 产物 | 失败会怎样 |
| --- | --- | --- | --- | --- |
| 1 | 需求 → 结构化 IR | LLM | `03_ir.json` | schema 不过则重试；超过次数则 fail，不留半成品 |
| 2 | IR 合法性校验 | 确定性代码 | 诊断列表 | V0xx 有 error 则不发射，回给模型修正 |
| 3 | 原理图计划与第一轮评审 | LLM（计划 + 评审） | 计划、`review1` | 评审不过则返修；复审仍不过则停止 |
| 4 | 发射 + ERC + 网表回读 | 代码 + kicad-cli | `.kicad_sch`、网表、诊断 | 任一 error → `deterministic_failed`，不导出 |
| 5 | 导出与预览 | kicad-cli | PDF/SVG/PNG/网表/BOM | 原理图不干净则带 `withheld` 标记，不交付 |
| 6 | 视觉审查（第二轮） | LLM | `review2`、warning 列表 | 视觉 error 只作 warning；缺评审记 incomplete |
| 7 | PCB：门禁 → 布局布线 → 审计 → 审查 | 代码 + LLM | PCB、`11_pcb_audit.json`、`11_pcb_review.json` | 门禁不过→`pcb_blocked`；DRC 错→隐藏板图；审查阻断→fail |

日志对应关系：`[1/6]` 解析需求、`[2/6]` 第一轮审批、`[3/6]` 发射 + ERC + 网表回读、`[4/6]` 导出或阻断、`[5/6]` 视觉审查、`[6/6]` HTML 预览；PCB 门禁在 `[4c/6]`，建板与审计在预览之后。

## 十一条原则

### 1. 模型只写结构化 IR，不写文件语法，不碰坐标

**做法**：prompt 只保留角色、目标、输出契约、阶段与知识包 id；IR 的布局部分只允许声明关系（near / edge / keepout / fixed、route_first / layer / width_mm），禁止 x/y 坐标与走线路径；符号、封装、坐标、S 表达式都由代码生成。

**为什么**：KiCad 官方符号库有 22,905 个符号，引脚定义是唯一真值；`validate.py` 的 15 类检查（V001/V010–V018/V023/V030/V031、网表 V040/V041）能在发射前抓住符号名、引脚号与网名错误。旧 README 记录过 20261204-204238 一次运行只生成 4 个被动件，把“方波/振荡/占空比”漏成模拟电路——这就是让模型自由发挥选型与连接的代价。`docs/design-report.md:9` 把这条写成硬边界：LLM 只生成计划与 IR，其余交给确定性代码与 KiCad。

**位置**：`docs/pcb-design-contract.md:3-5`、`docs/pcb-design-contract.md:42-56`；`src/kicad_pcb_agent/emitter.py:1-11`；`src/kicad_pcb_agent/pipeline.py:866`。

### 2. 每个“通过”都必须由独立裁判给出

**做法**：原理图阶段投三票——IR 校验、KiCad ERC、网表回读（IR 声明的网表与 kicad-cli 导出的网表逐网比对）。三票中任一有 error，`deterministic_failed` 成立，不导出 PDF/BOM/网表，也不进入 PCB。

**为什么**：ERC 只查电气规则，查不出“意图是否正确”；网表回读才回答“图上画的线是否真的连到引脚”。`src/kicad_pcb_agent/verify.py:1-6` 的注释就是这个意思。20261208-180035 的三轮返工始终带着短路与漏连（R3:1/R4:1/U1:1/U1:16 被并成同一网，C2/C4/U1:10/U2:1/U2:3 漏连），直到把异网单元设为路由器的硬障碍（`Router(isolate_nets=True)`）才归零；这类错误 ERC 未必报，网表回读能看见。

**位置**：`src/kicad_pcb_agent/pipeline.py:1088-1095`；`src/kicad_pcb_agent/verify.py:78-115`；`src/kicad_pcb_agent/pipeline.py:143-179`。

### 3. 生成是多候选 + 可复算评分 + 硬闸门，不是一次成型

**做法**：同一份 IR 并排发射 classic、labels、ELK 多套；每套都跑网表回读与 ERC，得到 mismatch 与 erc_errors；`clean = mismatch == 0 and erc_errors == 0`。不合格时按 mismatch、erc_errors、路线偏好排序，保留“least-bad”继续返修并显式告警；布局分由 `geom_metrics` 计算，串联绕行按处额外罚 25 分。

**为什么**：手写摆放器与 ELK 各有失效场景——2026-12-04 的 NE555，classic 885 分、ELK 1015 分；2026-12-01 的加法器五个候选全被闸门判负（8 处 mismatch、ERC 14），项目选择如实 fail，而不是发一张能打开的错图。如果只保留一条路线，20261208-180035 那种“三轮回炉无进展”会重演。

**位置**：`src/kicad_pcb_agent/pipeline.py:332-369`、`src/kicad_pcb_agent/pipeline.py:372-464`、`src/kicad_pcb_agent/pipeline.py:432-444`、`src/kicad_pcb_agent/pipeline.py:450-454`；`src/kicad_pcb_agent/geom_metrics.py:59-80`；`docs/design-report.md:52-59`。

### 4. 门禁前移：能便宜修在原理图的，绝不带到 PCB

**做法**：建板前跑 `pre_pcb_gate`：功能契约、ngspice 直流工作点、命名检查、每个元件“符号引脚 ↔ 封装焊盘”的可解析性。任一 error 则 `pcb_blocked`，写 `09_pre_pcb_gate.json`，只保留原理图证据，不生成铜。

**为什么**：基准用例 2 是最直接的教训——NE555D 是 8 脚符号，封装却选了 4 焊盘的 `DIP-4_W7.62mm`，缺 5/6/7/8；DRC 仍报 0 error / 0 unconnected，因为“不存在的焊盘”连网表都不会生成，属于假干净。用例 4 同理：需求 BQ24295 被换成 BQ24230RGT（没有 Power Path），U2:EN 的 SYS=0V 三轮返修没解，直到 gate 阻断才停。今天这两类分别由 `FOOTPRINT-001` 与 `pcb_blocked` 兜住。

**位置**：`src/kicad_pcb_agent/pcb_rebuild.py:76-112`、`src/kicad_pcb_agent/pcb_rebuild.py:114-150`；`src/kicad_pcb_agent/pipeline.py:1406-1448`；`tests/test_footprints.py:35-50`；`tests/test_pcb_rebuild.py:61-96`。

### 5. 视觉模型只给排版建议，裁决权归网表与 DRC

**做法**：视觉审查的 error 只降级为 warning，缺失评审记 incomplete，不能把确定性 fail 改成 pass；连通性结论只来自网表回读。评审侧再加一道：P0 必须带稳定 code 与可复算 evidence，否则降为 P1 并写 policy_note。

**为什么**：2026-12-01 视觉模型报告“C2 接错电源”，实际是导线靠近电源符号造成的误判；`docs/design-report.md:42` 因此规定“pass 不能由视觉模型单独授予”。若允许视觉改判，20261208 那种“视觉 7 条 warning、板子却漏连”的组合就会被放行。

**位置**：`src/kicad_pcb_agent/pipeline.py:143-179`；`src/kicad_pcb_agent/review_policy.py:14-36`；`docs/review-policy.md:20-23`。

### 6. 审查分层、清单固定、证据可复算

**做法**：结构（facts、PAD-MAP）、几何（DRC、CONN/KEEP/A111）、功能（FunctionalContract）、行为（ngspice 与 SIM-*）四层各自出结论；PCB 审查固定 12 项 checklist，每项给 pass/fail/na 与 evidence；issue 带 code/priority/evidence/impact/fix；审计已判 error 的条目不许降级；评审模型连续两次返回非法 JSON 即判 fail。

**为什么**：基准用例 1 的审查写着“+12V 干线满足 1.0A 预算”，而该设计总电流只有 18.46mA——没有 evidence 字段约束的审查会产出这种数值幻觉。反过来，只报“DRC 0/0”也不够：用例 2 的 0/0 恰好掩盖了封装缺脚。两者都说明结论必须绑定实测数字。

**位置**：`docs/simulation-review.md:14-21`；`docs/pcb-design-contract.md:71-82`；`src/kicad_pcb_agent/pcb_review.py:546-586`、`src/kicad_pcb_agent/pcb_review.py:642-667`；`src/kicad_pcb_agent/pcb_audit.py:1-11`。

### 7. 失败先分类，再决定“重建”还是“返回改图”

**做法**：审查 issue 分两类。缺块、错件、错值、错拓扑属 `design_repair_issues`，说明原理图错，停止自动重建、写 `12_pcb_rebuild.json`、隐藏板图；unrouted、dfm、unmet_constraint 属 `layout_issues`，换网序重建一次，且只在 `error*10 + unconnected` 更优时替换。

**为什么**：LLM 不掌握坐标，让它“修布局”只会把 16 个 DRC error 修成 14、14、14；20261208-180035 就是这样耗掉三轮。基准用例 3 的 relayout 也证明“换网序”不是万能：原板 404 分、重建 449 分，系统保留原板并如实报 fail，而不是拿“重跑过”当交付。

**位置**：`src/kicad_pcb_agent/pcb_rebuild.py:1-14`、`src/kicad_pcb_agent/pcb_rebuild.py:33-66`；`src/kicad_pcb_agent/review_policy.py:14-17`；`docs/review-policy.md:25-38`。

### 8. 文档、规则、代码共用一套 ID

**做法**：规则先在 `docs/pcb-rule-catalog.md` 登记，再写 Rule 子类与测试；审计的每条 finding 用同一 ID（A111、A120、CONN-001、KEEP-001 等）在报告、网页与修复反馈里复用；同一个审计函数既服务在线 pipeline，也服务离线测试。

**为什么**：共用 ID 让“文档说的”和“代码判的”不会分叉。基准报告里 A120 写“0.15mm < 阈值 0.24mm”、A136 写“8 对 courtyard 重叠”、CONSTRAINT-001 写“52.37mm vs 8mm”，都能回查到规则表的预算与判定口径；换一套命名就无法回溯。

**位置**：`docs/pcb-rule-catalog.md:3-6`、`docs/pcb-rule-catalog.md:54-71`；`docs/pcb-design-contract.md:3-5`；`src/kicad_pcb_agent/pcb_audit.py:54-63`、`src/kicad_pcb_agent/pcb_audit.py:987`。

### 9. 状态只有四态，且不允许“美化”

**做法**：`_final_status` 只返回 pass、warning、incomplete、fail。确定性错误、gate 失败、PCB 阻断、视觉 error、PCB 审查阻断 → fail；PCB 存在 DRC 错或未连 → warning 且隐藏板图；缺评审 → incomplete（除非显式关闭）；其余才 pass。

**为什么**：基准用例 4 一度给出 warning，但板子被阻断、功能已被证伪，warning 会让人误以为“能用但有小瑕疵”；改成 `pcb_blocked → fail` 后语义才一致。四态还避免“没跑”被当成“通过”——缺失视觉评审从 pass 改判 warning 的那次修复，就是 `tests/test_gate.py` 专门锁住的回归点。

**位置**：`src/kicad_pcb_agent/pipeline.py:143-179`；`tests/test_gate.py:34-63`；`docs/review-policy.md:46-64`。

### 10. 可复现优先：固定栅格、固定排序、快照留档

**做法**：坐标对齐 1.27mm 栅格；所有集合遍历用 `sorted()`，uuid 剥离后再比文件哈希；每个 demo 附 `PROVENANCE.txt` 说明来源 run；基准报告保留 4 个用例的评分与失败根因（原始 run 仅本机留档）。

**为什么**：早期“同一句 prompt 两次布局不同”源于 set/dict 哈希随机，排序后同一 IR 的输出哈希稳定。demo 01 的 `PROVENANCE.txt` 写明“01 由当前代码重建（0 error/0 unconnected），02/03 为 2026-12-09 基准运行快照”，读者能分清“当前行为”和“历史证据”，不会把快照里的 38 个 DRC error 当成今天的结果。

**位置**：`demo/cases/01_divider/PROVENANCE.txt`；`demo/cases/02_esp32_gated/PROVENANCE.txt`；`docs/benchmark-2026-12-09.md`；`tests/`。

### 11. 先确认设计简报，再进入生成

**做法**：交互式入口先展示 design brief（功能、接口、电源、验收），用户确认后才进入计划和生成；批处理入口不阻塞，但把同一份简报写进 `runs/<id>/`。改需求保留父 run，从澄清或修复重跑。

**为什么**：一句话需求里的电源、接口和验收经常互相冲突；模型不会主动替用户消除矛盾，先确认能把冲突暴露在生成之前，也能让“改了什么”有据可查。

**位置**：`src/kicad_pcb_agent/clarify.py` 的 `build_clarification` / `confirmed_prompt`；`src/kicad_pcb_agent/webapp.py` 的确认路由；`src/kicad_pcb_agent/pipeline.py` 的 design brief 落盘。

## 一次运行里，检查按什么顺序介入

| 顺序 | 介入点 | 输入 | 失败后果 | 代码/文档 |
| --- | --- | --- | --- | --- |
| 1 | IR 校验 | 模型 JSON | 拒绝进入发射，要求模型修正 | `src/kicad_pcb_agent/validate.py` |
| 2 | 候选发射 + 网表回读 + ERC | IR | 该候选不合格；全部不合格则 fail | `src/kicad_pcb_agent/pipeline.py:1088-1095` |
| 3 | pre-PCB 门禁 | 原理图 + 功能契约 + 工作点 | PCB 阻断，只留原理图证据 | `src/kicad_pcb_agent/pcb_rebuild.py:76-150` |
| 4 | PCB 审计 | `.kicad_pcb` + DRC + IR | 出阻断项，直接决定 review 下限 | `src/kicad_pcb_agent/pcb_audit.py:987` |
| 5 | PCB 审查 | 审计结果 + 渲染图 | 阻断则隐藏板图；非法 JSON 也判 fail | `src/kicad_pcb_agent/pcb_review.py:546-586` |
| 6 | 最终状态 | 以上全部 | pass / warning / incomplete / fail | `src/kicad_pcb_agent/pipeline.py:143-179` |

## 被验证有效的做法

- **给每个已修 bug 留一个固定 IR 或固定输入回归**：加法器、NE555、JSON 信封、DIP-4 封装都有对应用例；改发射器前先跑它们。
- **候选并排，不调参**：与其反复调一个摆放器的权重，不如同时出 classic/labels/ELK，用电网结果淘汰。
- **先阻断，再解释**：门禁与 DRC 说不通过时，先停产物，再让模型解释；反过来做会得到“解释得很好、板子不能用”。
- **演示只认快照**：现场跑 LLM 结果不可复现；`demo/cases/` 与 `PROVENANCE.txt` 固定口径，答辩时引用 run ID。

## 可参考的运行案例

以下命令都在仓库根目录执行。若本包尚未以可编辑模式安装，在命令前加 `PYTHONPATH=src`（bash）或 `$env:PYTHONPATH="src"`（pwsh）。

| 案例 | 命令 | 预期要点 |
| --- | --- | --- |
| A 直接建板 | `python -m kicad_pcb_agent pcb --design demo/cases/01_divider/02_design.json --out demo/out/divider` | 5 封装 / 3 网；DRC 0 error / 0 unconnected / 5 丝印 warning |
| B 反面样本 | `python demo/summary.py 02_esp32_gated` | 审计 19/100 fail；38 DRC error / 24 unconnected |
| C 门禁阻断 | `python demo/summary.py 03_bq_blocked` | gate ok=False；SIM-EN-001；未建板 |
| D 完整链路 | `python -m kicad_pcb_agent run --pcb "..." --fresh` | 打印 [1/6]…[6/6]；status 四态之一 |
| E 演示自检 | `python demo/verify.py` | 13 行 PASS，末行“演示材料自检通过” |
| F 回归 | `python -m pytest tests -q` | 245 个用例全部通过（2026-12-10 全量运行） |

### 案例 A：从设计 JSON 直接建一块可检查的板

```bash
python -m kicad_pcb_agent pcb --design demo/cases/01_divider/02_design.json --out demo/out/divider
```

预期输出要点：`board` 给出 `pcb.kicad_pcb` 路径；`footprints : 5  nets: 3`；`tracks : 27`；`drc : violations=5 errors=0 unconnected=0`；`preview` 给出 `pcb.png` 路径。5 条 violation 全是丝印间距，不是电气错误。产物生成到 `demo/out/divider/`，含 `pcb.kicad_pcb`、`pcb_drc.json`、`pcb_plan.json` 与预览图。

该用例是 12V→3.3V 电阻分压：R1=470Ω、R2=180Ω，分压比 180/650=0.2769，输出 3.323V，静流 18.46mA，R1 耗散 160mW。`demo/cases/01_divider/11_pcb_audit.json` 记录的审计结果是 88/100 pass、0 项阻断 / 4 项警告。

### 案例 B：看一块“看起来还行、其实不能用”的板

```bash
python demo/summary.py 02_esp32_gated
```

预期输出要点：`pre-PCB gate : ok=True errors=0`；`PCB : [64.0, 60.0] mm, drc errors=38 unconnected=24, unrouted=15`；`audit : 19/100 fail`；headline 列出 12 项阻断，逐条给出 A111（courtyard 重叠 3 项、items_not_allowed 11 项）、A120（VFB 最窄 0.15mm，低于 1.00A 预算的 80% 阈值 0.24mm）、A136（8 对 courtyard 重叠）、CONN-001（24 处未连接）、KEEP-001（+3V3/EN_RST/BOOT_IO0 走线与 1 个过孔侵入 U1 天线禁布区）。

这块板说明“原理图 gate 通过”不等于“PCB 可用”：功能契约是对的，问题全在布局、布线与 DFM。

### 案例 C：看门禁在建板前拦住错误选型

```bash
python demo/summary.py 03_bq_blocked
```

预期输出要点：`pre-PCB gate : ok=False errors=1`，唯一 error 为 `SIM-EN-001: 使能电平错误，器件被关断/未使能`。`demo/cases/03_bq_blocked/09_pre_pcb_gate.json` 里该条 message 为“SYS = 0.000V，高有效应接近电源”；该用例没有生成 PCB 文件。

根因在选型：需求是 BQ24295，实际落成 BQ24230RGT，后者没有 Power Path，电源路径与 SYS 的供电关系已经变了；仿真又没有建 SYS 的输出模型，把 SYS 当 0V，于是 `U2:EN` 被判为低。

### 案例 D：跑完整链路（需要模型凭据，约 2–5 分钟）

```bash
python -m kicad_pcb_agent run --pcb "用 5V 电源驱动一个 LED，串联 1k 限流电阻" --fresh
```

预期输出要点：控制台依次打印 `[1/6] 解析需求 -> 电路 IR`、`[2/6]` 第一轮审批、`[3/6]` 发射 + ERC + 网表回读、`[4/6]` 导出或阻断、`[5/6]` 视觉审查、`[6/6]` HTML 预览；运行目录 `runs/<run_id>/` 下出现 `09_pre_pcb_gate.json`、`11_pcb_audit.json`、`11_pcb_review.json`，最终 status 是四态之一。

答辩或演示时不要现场跑这一条：同一句 prompt 的结果依赖模型，现场应使用 `demo/cases/` 快照。

### 案例 E：一次自检全部演示材料

```bash
python demo/verify.py
```

预期输出：13 行 `PASS`（01 DRC 0/0、01 审计 pass、01 板图与原理图存在；02 DRC 有错、未连接 >0、审计 fail；03 门禁 blocked、有原因；index 与 RUNBOOK 存在），最后一行 `✅ 演示材料自检通过（快照口径，不代表所有板均可用）`。

### 案例 F：跑测试

```bash
python -m pytest tests -q
```

2026-12-10 共 245 个用例并已全量跑通，覆盖门禁四态、封装可解析性、PCB 审计、评审策略、JSON 抢救与多会话并发。这个数字随新增回归会变。

## Prompt、知识包与 Skill 的分工

这条链路上有三种“告诉模型怎么做”的方式，职责不能混：

| 层 | 放什么 | 不放什么 | 为什么 |
| --- | --- | --- | --- |
| Prompt | 角色、输出契约、当前阶段的硬规则、本次请求 | 整本 PCB 规范、历史日志、所有器件知识 | 每次调用都要付 token；规则必须和阶段相关 |
| 知识包 | 可复用的领域规则（layout/power/usb/rf/dfm/review）和电路积木 | 和本次请求无关的章节 | 改规则只改 Markdown，不碰 Prompt 代码；按 stage/tag 选入，整包进出 |
| Skill | 可执行的方法或外部检查（kicad 分析器、guardrails 路由） | 项目自己的设计意图、用户需求 | Skill 是工具，不是决策者；它的 finding 只作参考，不替代 ERC |

Prompt 拆成五个角色，而不是一个万能提示词：计划、计划评审、设计、修复、审查。计划评审明确写“你没有写这份计划”，避免自己批自己；修复要求“改根因，不许为了消错删网络”。这些隔离不是形式，是因为同一次上下文里让模型既设计又验收，通常会放过自己的错误。

知识包的选择在 `src/kicad_pcb_agent/knowledge/`，入口是 `_knowledge(stage, prompt, budget=1200)`。它按阶段、标签、优先级选文件，整包注入、不截断；知识包缺失时返回空，不阻断主流程。这样 PCB 规则可以独立迭代，也能被单独测试。

## 参考来源与影响

完整清单、许可证和逐条用途见 [README 第 10 节](../README.md#10-参考与致谢) 与[设计报告第 12 节](design-report.md#12-参考与致谢)。这里只列直接改变了设计的资料。

| 来源 | 类型 | 影响了哪条设计 | 使用方式 |
| --- | --- | --- | --- |
| [Schemato，arXiv:2411.13899](https://arxiv.org/abs/2411.13899) | 论文 | 模型只写 IR；先生成网表再发射 | 阅读与对照 |
| [Weave，arXiv:2607.03835](https://arxiv.org/abs/2607.03835) | 论文 | 网表回读硬门禁、分层布局 | 阅读与对照 |
| [DAC 2025 不规则 PCB 合法化](https://doi.org/10.1109/DAC63849.2025.11133304) | 论文 | 合法化中的间距/约束图模型 | 阅读 |
| [ELK layered](https://eclipse.dev/elk/reference/algorithms/org-eclipse-elk-layered.html) | 算法文档 | classic/labels/ELK 多候选布局 | `tools/elk` 依赖 |
| [kicad-happy](https://github.com/aklofas/kicad-happy) | 开源代码 | `external.py` 的规则化 finding、噪声规则降级 | 运行时调用，MIT |
| [PCB-Agent-Teams](https://github.com/Zane456/PCB-Agent-Teams) | 开源项目 | 计划/评审/修复分工、结构化回传 | 思路 |
| [pcb-agent-workflow](https://github.com/John-owo/pcb-agent-workflow) | 开源项目 | “摘要不是证据”、网表等价门禁 | 思路 |
| [pcba-design-skills](https://github.com/Keitark/pcba-design-skills) | 开源项目 | 审查 rubric 的组织方式 | 思路 |
| [netlistsvg](https://github.com/nturley/netlistsvg) | 开源项目 | 超边拆分与原理图可读性 | 思路 |
| [KiCAD-MCP-Server](https://github.com/mixelpixx/KiCAD-MCP-Server) | 开源项目 | 早期可选工具后端 | 接口思路 |
| [Freerouting](https://freerouting.org/llms-full.txt) / [KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools) | 开源项目 | net class、keepout、rip-up、双层迷宫布线 | 思路 |
| IPC-2221 / IPC-2222 / IPC-7351 / IPC-A-610 | 标准 | 线宽、间距、焊盘、DFM 阈值 | 规则依据 |
| [Espressif ESP32-S3 硬件设计指南](https://docs.espressif.com/projects/esp-hardware-design-guidelines/zh_CN/latest/esp32s3/pcb-layout-design.html) | 厂商文档 | 天线 keepout、去耦、USB 走线检查 | 规则依据 |
| [TI 电源路径文档](https://www.ti.com/lit/an/slvaeri/slvaeri.pdf) | 厂商文档 | BQ 用例的 SYS/EN 根因分析 | 案例分析 |
| [USB-IF 文档](https://www.usb.org/documents) | 规范 | USB-C CC 电阻与角色检查 | 规则依据 |
| [JLCPCB 设计规则](https://jlcpcb.com/blog/pcb-design-rules-best-practices) | 厂商文档 | 两层板 0.10mm 预算与 DFM 阈值 | 审计阈值 |
| [DeepSeek 分享](https://chat.deepseek.com/share/bwtvata9vc51tuu6ki) | 社区 | 四个基准用例 | 用例来源 |
| [知乎《KiCad MCP + plan 模式》](https://zhuanlan.zhihu.com/p/2068000857023583744) | 博客 | 计划先行 + 工具调用 | 思路 |

使用边界：kicad-happy 只在运行时调用，不复制源码；ELK 以 npm 依赖使用；标“思路”的项目未拷贝代码。

## 这套方法不解决什么

- 选型仍可能错：BQ24230 冒充 BQ24295 是模型层的错误，门禁只能阻断它进入 PCB，不能替人选对料。
- 两层板 + 细间距仍可能布不通：用例 3 的 24 处未连接、15 个 leg 是真实工艺限制，不是 DRC 误报。
- 视觉审查仍是建议器：它能提示“元件压住丝印”，但它的结论不进入 pass/fail 判定。

正因为这三条边界写在文档里，读者才能判断一次失败是“模型选型错”“工艺不够”还是“裁判漏了”，而不是笼统地说“AI 不行”。

## 证据索引

| 想确认的事 | 先读 | 再看代码 |
| --- | --- | --- |
| PCB 阶段允许模型写什么 | `docs/pcb-design-contract.md:3-5`、`docs/pcb-design-contract.md:42-56` | `src/kicad_pcb_agent/emitter.py:1-11` |
| 有哪些规则 ID、实现到哪 | `docs/pcb-rule-catalog.md:3-6`、`docs/pcb-rule-catalog.md:54-71` | `src/kicad_pcb_agent/rules/` |
| 哪类问题该回原理图、哪类该重排 | `docs/review-policy.md:25-38` | `src/kicad_pcb_agent/pcb_rebuild.py:1-14` |
| 四层判定与直流工作点口径 | `docs/simulation-review.md:14-36` | `src/kicad_pcb_agent/behavior.py` |
| 视觉为什么不能改判 | `docs/design-report.md:42` | `src/kicad_pcb_agent/pipeline.py:143-179` |
| 4 个基准用例的失败根因 | `docs/benchmark-2026-12-09.md` | 该文档附带的 run 目录名与结果（原始 run 未随仓库分发） |
| 历史 bug 与修法 | `docs/DEVELOPMENT_LOG.md` | `tests/` 对应回归 |
