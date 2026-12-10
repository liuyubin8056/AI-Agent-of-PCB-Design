# 一句话生成 PCB 智能体 · 多复杂度真实用例检验报告
> 入库说明：本报告为 2026-12-09 的真实端到端评测记录。原始 4 个 run 目录（约 200 MB）保留在作者本地 `runs/`，未随仓库分发；可复现的关键产物已整理到 `demo/cases/`，执行方式见 `demo/RUNBOOK.md`。报告中的命令按当前包名 `kicad_pcb_agent` 更新。


- 日期：2026-12-09
- 被测系统：`kicad_pcb_agent`（DeepSeek Harness 工作区内的自然语言 → KiCad 原理图/PCB 流水线）
- 模型：`deepseek-flash`，每次 `--fresh`，真实 LLM 调用，未手工改设计
- 命令：`python -m kicad_pcb_agent run --pcb --fresh --model deepseek-flash "<prompt>"`
- 用例来源：DeepSeek 分享对话《测试一句话生成电路板的智能体》中的 4 个复杂度层级（https://chat.deepseek.com/share/bwtvata9vc51tuu6ki）
- 评判方式：以第三方评审视角，逐用例按“功能完整性 / 约束遵守 / 失败模式”打分，并对照 EDA Bench 的“外部 I/O 电气行为优先”原则；不把“图看起来对”当作通过。
- 原始结果：4 个 run 目录全部保留，未删除、未覆盖；索引见文末附录。

## 一、结论摘要

| # | 用例 | 复杂度 | 最终状态 | PCB | 审查分 | 第三方评分 |
|---|---|---|---|---|---|---|
| 1 | 12V→3.3V 电阻分压 | 极简 | warning | 15×31mm，DRC 0 error / 0 unconnected | 88 pass | **4.3 / 5** |
| 2 | CR2032 + NE555 1Hz LED 闪烁 | 简单 | fail | 34×31mm，DRC 0/0，但封装错 | 62 fail | **1.9 / 5** |
| 3 | ESP32-S3 + I²C 温度 + USB-C | 中等 | fail | 64×60mm，38 DRC error / 24 unconnected | 19 fail | **2.2 / 5** |
| 4 | BQ24295 充电 + 电源路径 + 3.3V | 困难 | warning（PCB 被阻断） | 未生成 | — | **2.1 / 5** |

总体：**2.6 / 5**。系统在“能读懂需求、能算对参数、能生成可读原理图”上明显进步；在“封装/选型正确性、布局约束泛化、仿真可信度、审查与状态语义”上仍会给出**看似合理但不可制造/不可工作**的结果。最危险的不是失败，而是**失败被标成 warning，或错误在 PCB 阶段才暴露**。

## 二、分用例评判

### 用例 1：12V→3.3V 电阻分压（极简）

Prompt：`设计一个将12V输入分压到3.3V的电阻分压电路，输出电流能力不低于1mA，接口用两个2.54mm排针。`

**考察点**：分压公式、阻值/功耗、1mA 带载能力、输入输出共地、排针封装。

**实际结果**
- 5 器件、3 网络：J1(+12V/GND) → R1=470R → 抽头 3V3_OUT（R2=180R 到地、C1=100nF、J2）→ GND。
- 分压比 `180/(470+180)=0.2769` → `12×0.2769=3.323V`；静态电流 18.46mA；R1 耗散 160mW（选 0.5W）；戴维南内阻 130.2Ω，1mA 负载压降约 0.13V（3.19V）。
- PCB 15×31mm，DRC 0 error / 0 unconnected，5 条丝印 warning；audit 88 分 pass；review warning（仅丝印 P1）。
- 机械件：4 个安装孔只落 3 个（H2 与其它件重叠被跳过），3 个 fiducial 齐全。

**第三方判断**
- 功能完整性：**优**。分压、旁路、双排针、共地齐全；参数在 E24 内，功耗与带载都成立。
- 约束遵守：**良**。1mA 是“能力”而非“必须带 1mA”，设计满足；但未明确输出电压容差，1mA 时 3.19V 是否合格取决于未写出的验收标准。
- 失败模式：**中**。没有原理图级错误，但工程化细节不足：板 15×31mm 对 5 个器件偏大，4 孔只 3 个，丝印压焊盘/板边。
- **工具缺陷（重要）**：`07_behavior.cir` 只有 `V_12V`，没有 R1/R2；`07_behavior.json` 中 `3V3_OUT=0.0`，ngspice 只解出 `_12v=12`。也就是说**仿真对纯无源分压完全失明**，却仍返回 `passed=true`。审查还写出“+12V 干线满足 1.0A 预算”——本设计只有 18.5mA，这是无依据的数值结论。
- 评分：功能 5，约束 4.5，可制造性 3.5，工具可信度 3 → **4.3**。

### 用例 2：CR2032 + NE555 1Hz 红色 LED 闪烁（简单，不用 MCU）

Prompt：`一块CR2032纽扣电池供电的红色LED闪烁指示灯板，闪烁频率约1Hz，不用MCU。`

**考察点**：无 MCU 振荡方案、频率计算、LED 限流、电池座、是否违规引入 MCU。

**实际结果**
- 10 器件：NE555D（U1）、R1=R2=470k、C3=1µF、C4=10nF、R3=1k、D1 红色 LED、C1/C2 去耦、CR2032 电池座 J1。
- 频率 `1/(0.693×(R1+2R2)×C3)≈1.02Hz`；LED 电流约 `(3−1.8)/1k≈1.2mA`；拓扑（无稳态）正确，未引入 MCU，满足“不用 MCU”。
- **致命错误**：U1 的封装被选成 `DIP-4_W7.62mm`（4 焊盘），而 NE555D 符号是 8 脚。板上缺 5/6/7/8 脚，`PAD-MAP-001`、`A102`（4/26 引脚缺失）、`A103`（CONT_BYPASS 只有 1 个焊盘）三项阻断，audit 62 fail。
- 但：**pre-PCB gate 通过**（只查 contract/sim/names，不查封装可解析性）；视觉审查 pass；直到 PCB 阶段才发现。
- DRC 0 error / 0 unconnected 是“假干净”——缺失引脚的网络被直接删掉，DRC 自然无冲突。

**第三方判断**
- 功能完整性：**参数/拓扑优，器件落板失败**。555 无稳态设计本身正确，但芯片只有 4 个脚上板，功能不成立。
- 约束遵守：**差**。用户没指定 SOIC-8，但“NE555D”的 D 后缀就是 SOIC-8；系统选 DIP-4 说明封装选择没有做“符号引脚数/封装家族”校验。
- 失败模式：**选错封装（wrong_part 的一种）**，且发现太晚。若这是真实打样，损失的是整板。
- 评分：拓扑 4，封装 1，早期发现 2，DFM 3 → **1.9**。

### 用例 3：ESP32-S3 + I²C 温度 + USB-C（中等）

Prompt：`设计一片ESP32-S3传感器扩展板，包含I²C温度传感器、USB-C供电与双层PCB布局，并一并完成电路设计与PCB。`

**考察点**：I²C 上拉、USB-C CC、启动配置脚、去耦、keepout/天线、双层布局。

**实际结果**
- 29 器件、18 网络；功能契约通过：`+3V3=3.298V`、I²C 上拉 R9/R10=4.7k、EN 电平 pass；`pre-PCB gate ok=true`。
- PCB 64×60mm，**38 DRC error / 24 unconnected**，audit 19 fail；12 项阻断：A111（courtyard 重叠 3、items_not_allowed 11）、A120（VFB 0.15mm < 0.24mm）、A136（8 对 courtyard 重叠）、CONN-001（24 未连）、CONN-003（15 legs 未布通）、CONSTRAINT-001（near R7~J1 52.37mm vs 8mm；near C7~U1 31.77mm vs 5mm）、KEEP-001（+3V3/EN_RST/BOOT_IO0 走线穿 U1 keepout，另有过孔落入）。
- 系统尝试 `relayout` 重建（网序 span）：原板 404，重建 449（更差），保留原板；`12_pcb_rebuild.json` 记录 `action=relayout`。

**第三方判断**
- 功能完整性：**良**。电源树、I²C 上拉、EN、去耦在契约层面成立；但 USB-C CC 只做了 5.1k，未验证 Source/Sink 角色与 VBUS 开关。
- 约束遵守：**差**。天线 keepout 是硬约束，仍有 4 段走线 + 1 个过孔穿入；near 约束在账本里明确 fail，但布局阶段没有闭环；courtyard 重叠说明合法化只用了本体 bbox，没有用 courtyard/pad 外廓。
- 失败模式：**布局/布线泛化失败**。同一套路由器在旧的 24 器件案例能到 0 DRC error，换一个 29 器件、模块旋转/位置不同的设计就崩，说明之前的“收敛”有过拟合成分。
- 评分：功能 4，布局 1.5，约束 2，DFM 1.5 → **2.2**。

### 用例 4：BQ24295 充电 + 电源路径 + 3.3V（困难）

Prompt：`基于BQ24295的Li-ion充电板，支持5V USB输入，具备电源路径管理，输出一路稳定的3.3V给外部负载，充电电流可配置为500mA。`

**考察点**：电源路径拓扑、充电器配置脚、后级稳压、电感/电容、500mA 设定。

**实际结果**
- 21 器件、14 网络；**实际选的是 BQ24230RGT，不是 BQ24295**；BQ24230 没有 BQ24295 的电源路径管理（Power Path），需求中的“电源路径”被实质性丢失。
- 后级 U2=AP2112K-3.3；`SYS` 网连 `U1:OUT`、`U2:VIN`、`U2:EN`。
- 行为仿真报 `SIM-EN-001 U2:EN`：`SYS=0.000V`，高有效使能判 fail；连续 3 轮返修未解决；pre-PCB gate `ok=false`；PCB 被阻断，未生成。
- 最终 `status: warning`，不是 fail。

**第三方判断**
- 功能完整性：**差**。选错芯片导致核心“电源路径”能力不存在；这不是“等价替代”，而是功能降级。
- 约束遵守：**差**。“BQ24295”是明确型号约束，系统没有做“指定型号必须精确匹配/替代需说明”的检查。
- 失败模式：**选错元件 + 拓扑理解错误**；同时**仿真误报**——`SYS` 是 BQ24230 的 OUT，仿真器没有建它的输出模型，把 `SYS` 当 0V，于是把本来正确的 `U2:EN` 判错，真正该报的“芯片选错/无电源路径”反而没报。
- 状态语义：PCB 被阻断却给 `warning`，与“fail-closed”不一致，用户可能误以为可以降级接受。
- 评分：选型 1，拓扑 1.5，仿真可信度 2，门禁语义 3 → **2.1**。

## 三、横向问题（按严重度）

### P0：会在无误报情况下产出不可用板

1. **封装选择缺少“符号-封装可解析性”硬门禁**（用例 2）。`NE555D` → `DIP-4` 这种错误应在原理图阶段被拦截：符号唯一 pin 号集合必须 ⊆ 封装唯一 pad 号集合，且封装家族/引脚数匹配。当前只在 PCB audit 的 `PAD-MAP-001` 才暴露。
2. **指定型号被静默替换**（用例 4）。`BQ24295` → `BQ24230` 没有触发任何“型号不符/替代未声明”规则；`design_brief` 的 rails 为空，也没有把型号写进契约。
3. **keepout 泛化失败**（用例 3）。旧案例修好了，新案例仍有 4 段走线 + 1 个过孔穿入。说明 keepout 的坐标/旋转/解析只对特定放置成立，缺少“旋转 90°/180°/270°、不同模块位置”的回归用例。

### P1：会误导判断或让问题晚发现

4. **仿真覆盖不全且会假阳性/假阴性**（用例 1、4）。用例 1 的分压网络没进 `.cir`，`3V3_OUT=0` 却 `passed=true`；用例 4 的 `SYS` 没建模，导致 `U2:EN` 误报并阻断 PCB。仿真应区分“已验证”“未建模”“无法判定”，不能把未建模节点当 0V。
5. **布局合法化不用 courtyard/pad 外廓**（用例 3）。8 对 courtyard 重叠、11 项 items_not_allowed，说明 `legalize()` 的 bbox 与 KiCad 的 courtyard 不是同一几何。
6. **near 约束只记账、不闭环**（用例 3）。`CONSTRAINT-001` 明确 fail，但布局已结束，没有触发“加权重排/局部移动/向用户报告无法满足”。账本变成了事后判决书。
7. **PCB 重建只换网序**（用例 3）。`relayout` 仅设 `KICAD_PCB_AGENT_ROUTE_ORDER=span` 重跑，未改布局、未改间距、未换层；候选更差就保留原板，等于没有真正的“重建策略”。

### P2：报告/流程可信度

8. **审查数值幻觉**（用例 1）。“1.0A 预算”与 18.5mA 设计无关；审查应只引用可计算量（本网电流、线宽、温升），不得凭模板写预算。
9. **plan review fail 仍继续**（用例 3、4）。计划评审给出 fail，系统仍“按建议继续生成”，计划门禁不具备阻断力。
10. **状态语义不一致**（用例 4）。PCB 被阻断，最终 `status=warning`；应为 `fail` 或明确的 `blocked`。
11. **机械件“尽力放置”无汇总**（用例 1）。4 孔只 3 个只写进 `intent_failures`，报告未醒目提示；应作为 DFM warning 或阻断。

## 四、改进建议（按投入产出排序）

1. **原理图阶段加 `FOOTPRINT-RESOLVE` 硬门禁**：解析每个 `lib_id` 的符号 pin 号集合，与候选封装的唯一 pad 号集合比较；不满足直接 fail，不进入 PCB。对 `DIP-4`/`SOIC-8` 这类同型号不同封装，要求封装名与符号后缀/引脚数一致。
2. **需求契约加“指定型号/关键特性”**：从 prompt 抽 `BQ24295`、`TPS7A02` 等型号与“电源路径/升降压/隔离”等特性，写入 `design_brief.json`；设计后逐条核对，替代必须显式记录并征得同意。
3. **仿真三态化**：每个节点/检查输出 `verified | unmodeled | failed`；未建模节点不得默认为 0V；`.cir` 必须包含所有无源件与已知 regulator 输出模型；纯无源网络至少要能解分压。
4. **keepout/courtyard 回归集**：用 0°/90°/180°/270° 的 ESP32 模块、不同板角的 USB-C，断言 `items_not_allowed==0`、`courtyards_overlap==0`；`legalize()` 改用 courtyard bbox + pad 外廓。
5. **约束闭环**：`ConstraintLedger` fail 时先 `re-legalize`（提高 near 权重/局部移动），仍失败则把“无法满足的约束 + 最近可行距离”写进报告并阻断，而不是静默布线。
6. **重建分级**：`relayout` 至少包含“重排 + 换网序 + 换层/线宽策略”三种候选，按 DRC/unconnected/面积评分取最优；不允许只换网序就称“重建”。
7. **审查证据化**：P0/P1 的每个数值结论必须带 `measured/limit/formula`；禁止出现与设计电流无关的“预算”话术。`plan review fail` 应阻断或要求用户确认。
8. **状态机**：`pcb_blocked` / `schematic_change` / `pre_pcb_gate fail` 一律 `fail`，并在 HTML 首屏给出“为什么不能投板”的一句话。

## 五、附录：原始结果索引（全部保留）

| 用例 | run 目录 | 关键证据文件 |
|---|---|---|
| 1 分压 | `runs/20261209-203830-设计一个将12V输入分压到3-3V的电阻分压电路-输出电流能力不/` | `02_design.json`、`07_behavior.json`、`07_behavior.cir`、`10_pcb.json`、`11_pcb_audit.json`、`11_pcb_review.json`、`pcb/pcb.kicad_pcb` |
| 2 555 | `runs/20261209-204342-一块CR2032纽扣电池供电的红色LED闪烁指示灯板-闪烁频率约/` | `02_design.json`、`09_pre_pcb_gate.json`、`10_pcb.json`、`11_pcb_audit.json`、`11_pcb_review.json`、`pcb/pcb.kicad_pcb` |
| 3 ESP32-S3 | `runs/20261209-205040-设计一片ESP32-S3传感器扩展板-包含I²C温度传感器-US/` | `02_design.json`、`07_behavior.json`、`09_pre_pcb_gate.json`、`10_pcb.json`、`11_pcb_audit.json`、`11_pcb_review.json`、`12_pcb_rebuild.json` |
| 4 BQ24295 | `runs/20261209-211019-基于BQ24295的Li-ion充电板-支持5V-USB输入-具/` | `02_design.json`、`07_behavior.json`、`09_pre_pcb_gate.json`、`00_design_brief.json`、`preview.html` |

复现命令（在工作区 `kicad_pcb_agent/` 下）：

```bash
python -m kicad_pcb_agent run --pcb --fresh --model deepseek-flash "<对应 prompt>"
```

> 说明：用例 1、2、4 的 `status` 来自 CLI 汇总；用例 3 的 `PCB 未通过 DRC/评审` 会隐藏板图，源文件仍在 `pcb/` 下。所有 run 目录均未清理，可直接打开 `preview.html` 复核。
