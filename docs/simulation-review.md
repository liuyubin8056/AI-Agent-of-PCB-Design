# 仿真软件评测：从“看起来像”到“外部 I/O 行为正确”

课程进阶项要求“用仿真软件测数据，验证 AI 的设计靠不靠谱”。本项目的做法不是让 LLM 再读一遍文本，而是把设计变成可执行的电气契约：

```
自然语言 → 设计 IR → 网表 → 功能契约（FunctionalContract）
                              ├─ DC 工作点求解（内置，numpy/scipy）
                              ├─ 外部 I/O 真值表（每个连接器引脚 → 器件 → MCU）
                              └─ SPICE deck（.cir，可选 ngspice/LTspice 复跑）
```

## 1. 判定对象

| 层 | 问题 | 输出 | 是否阻断 |
| --- | --- | --- | --- |
| 结构 | 封装/焊盘/网络是否对得上 | facts + PAD-MAP-* | 是 |
| 几何 | DRC/keepout/边缘/阻焊 | KiCad DRC + CONN/KEEP/A111 | 是 |
| 功能 | 电源轨、分压、使能、上拉、CC、去耦、I/O 通路 | FunctionalContract | 是（fail） |
| 行为 | 给定输入时外部 I/O 的电压/电流 | BehaviorReport + `.cir` | 是（SIM-* fail） |

“文本相似度”只用于报告叙述；门禁只看可复算的事实。

## 2. 内置 DC 求解器

`kicad_pcb_agent/src/kicad_pcb_agent/behavior.py`：

- 把网络视为节点，电阻/电源视为支路，GND 为 0V；
- 固定电源节点用 Dirichlet 条件，其余节点解 `G·v = i`（高斯消元）；
- 不支持非线性器件，因此只验证**直流工作点**：分压比、上拉/下拉、使能电平、CC 电阻、LED 限流；
- `spice_netlist()` 导出 `07_behavior.cir`，可用 ngspice 复跑：

```bash
ngspice -b 07_behavior.cir   # 可选：外部复跑；主流程用 KiCad 自带 ngspice
```

- 环境无 ngspice 时内置求解器仍可跑，不把外部工具设为硬依赖。

### KiCad 自带 ngspice（优先）

KiCad 10 的 Simulator 使用安装目录下的 `ngspice.dll`（Linux 为 `libngspice.so`）。KiCad 本身
没有 `kicad-cli sim` 子命令，但该库可以被 headless 调用：

- `kicad_pcb_agent/src/kicad_pcb_agent/ngspice_kicad.py` 通过 ctypes 加载 `ngSpice_Init` / `ngSpice_Circ`，
  跑一次 `.op`，返回节点电压；
- `behavior.simulate()` 在导出 `.cir` 后自动调用它，`BehaviorReport.engine` 为
  `kicad-ngspice`，并与内置求解器逐节点比对（偏差 >5% 记 warning）；
- 找不到库时 `engine=builtin`，流程不中断。

因此“用仿真软件评测”默认走 KiCad 自带 ngspice，`.cir` 仍保留给 LTspice/外部 ngspice 复跑。

## 3. 外部 I/O 真值表（EDA Bench 式）

对每个连接器信号脚输出：

```json
{"connector":"J1","pin":"A6","net":"USB_DP_CON","path":["R3","U2:20"],
 "idle_v":0.0,"driven_v":3.3,"load":"USB host","status":"pass"}
```

判定规则：

1. 连接器信号必须到达 MCU/传感器/接口，或经一个串联电阻到达（`IO-PATH-001`）；
2. 电源脚电压必须在目标 ±5% 内（`PWR-FB-001` + `SIM-FB-001`）；
3. 使能/关断脚不得处于固定无效电平（`PWR-EN-001` + `SIM-EN-001`）；
4. I2C 空闲高电平由上拉电源决定，不得用最高电源代替（避免 5V 上拉误判）；
5. 每个外部输入都要有明确的默认电平（上拉/下拉），不能悬空。

## 4. 与课程报告的对应

报告“实验结果与失败案例分析”可直接引用：

- `07_behavior.json`：节点电压、每项检查的 measured/limit/evidence；
- `07_behavior.cir`：可复现的 SPICE deck；
- 失败案例：20261209 设计 `U1:~{SD}` 接 +5V（永久关断）、`R5/R6=120k/100k` 使 +3V3=2.592V，DRC 全绿但功能错误——这是“文本像、行为错”的典型。

## 5. 边界

- 只覆盖 DC/低频；不验证 USB 眼图、EMC、热、纹波、时序；
- 非线性器件（二极管、MOSFET 开关）按理想开关/固定压降近似；
- 复杂模拟环路仍需 ngspice/LTspice 或人工复核；
- 仿真通过不等于布局通过，DRC/keepout/DFM 仍是独立门禁。
