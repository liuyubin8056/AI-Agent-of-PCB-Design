# 审查变严后的两层缓解

审查规则变严会提高“模型输出被判不合格”的概率。缓解不是放宽规则，而是把要求前移，并让反馈可执行。

## A. 任务开始前（design brief）

`kicad_pcb_agent/src/kicad_pcb_agent/design_brief.py` 从用户 prompt 中抽取：

- 必需电源轨（3.3V/5V/VBUS…）；
- 必需总线/接口（I2C/SPI/UART/USB/CAN/RS485/Ethernet）；
- 支撑功能（去耦、上拉、ESD、保护、指示灯、复位/BOOT）；
- 层数/机械约束与显式“必须/需要/不得”句子。

产物 `00_design_brief.json` 注入设计 prompt（作为 `plan_brief` 的一部分），让模型在第一次生成时就看到验收面；它只复述用户已经写下的词，不凭空发明器件。

## B. 审查反馈（evidence policy）

`kicad_pcb_agent/src/kicad_pcb_agent/review_policy.py`：

- P0 必须同时有稳定 `code` 与可复算 `evidence`，否则降为 P1，并写 `policy_note`；
- 模型显式 `blocking=true` 不能单独成立，必须伴随受支持的 P0；
- `design_repair_issues()` 只把 `missing_block/wrong_part/wrong_value/wrong_topology` 送设计返修；`unrouted/dfm/unmet_constraint` 走布局/布线修复；
- 每轮 repair prompt 带 `failure_mode` 与“最小改动”要求，避免模型大改导致新错误。

## C. PCB 后重建：先分流，不静默改图

`kicad_pcb_agent/src/kicad_pcb_agent/pcb_rebuild.py::decide_rebuild()` 把 PCB 审查/audit/DRC 的
`failure_mode` 分成两类：

- **schematic_change**（缺件/选错/参数错/拓扑错）：说明问题在原理图，自动改图会破坏
  “原理图=PCB”的一致性，因此**停止自动重建**，写 `12_pcb_rebuild.json` 并向用户/日志
  明确说明“需要修改原理图”；最终状态 fail、板图隐藏，等确认后重跑。
- **relayout**（未布通/DFM/约束未满足/未知几何）：不涉及原理图，自动换一种通用网序
  重建一次 PCB，只有 `error*10+unconnected` 更优才替换；候选板留档 `12_pcb_retry.json`。

更根本的缓解是 **pre-PCB gate**：`pipeline` 在 `build_pcb` 之前跑
`pre_pcb_gate()`（功能契约 + KiCad ngspice 工作点 + 命名检查），不通过就不进入 PCB，
把“必须改原理图”的问题尽量留在原理图阶段。

## D. 命名规范化

`names.py` 在原理图阶段检查电源网写法（`3V3/3.3V/+3V3` 只能有一种）、位号格式、
重复位号、空/重复引脚号、引脚名冲突；错误进入 `NAME-*` 诊断并参与返修，避免同名
不同写法导致网表/PCB 分裂。

## E. 非线性/复杂拓扑的降级开关

内部 DC 模型是线性电阻网络，对开关电源、二极管钳位、晶体管、运放/比较器等拓扑只能近似。
默认仍严格阻断；确有必要时用环境变量显式降级：

```bash
KICAD_PCB_AGENT_FUNCTIONAL_ADVISORY=1   # 或 KICAD_PCB_AGENT_FUNCTIONAL_MODE=advisory
```

打开后：

- `functional.is_complex_topology()` 检测到 `Regulator_Switching`、`Diode`、`Q_NPN/Q_PMOS`、
  `Opamp`、`Comparator` 等类时，把功能契约的 `fail` 改为 `warning`，evidence 追加
  `[advisory: non-linear/complex topology]`；
- `behavior.simulate()` 对 `SIM-*` 做同样降级，`BehaviorReport.downgraded=true`；
- `pre_pcb_gate()` 与 `decide_rebuild()` 只看 `severity=error`，降级项不再阻断 PCB；
- **DRC、keepout、短路、阻焊桥、未布通仍严格阻断**，不受该开关影响。

报告里会保留 `downgraded` 标记与原始证据，答辩时可说明“这是近似模型的 advisory，不是规则失效”。

## F. 结果

- 误报不会阻断（P0 需要证据）；
- 真错误仍然阻断（确定性 error / DRC / 功能契约 / 仿真）；
- 报告里能区分“事实”“规则”“判断”，答辩时可逐条复算。
