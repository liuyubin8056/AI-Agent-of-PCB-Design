# PCB 规则目录（rule catalog）

每条规则一个稳定 ID，供 prompt、audit、评审报告共用。规则是**几何/关系**判定，
不绑定具体 refdes——换编号后规则必须仍然成立。严重度：`P0` 阻断（verdict=fail、
blocking=true），`P1` 警告（可修而不阻断），`P2` 建议。阶段取
`design | layout | dfm | mech | review`。

| ID | 类别 | 阶段 | 严重度 | 判定事实 | 修复动作 |
| --- | --- | --- | --- | --- | --- |
| PAD-MAP-01 | PAD-MAP | design | P0 | 符号引脚数与封装焊盘数不一致 | 换匹配封装或修正库映射 |
| PAD-MAP-02 | PAD-MAP | design | P0 | 网络中每个 `REF:PIN` 都能落到存在的焊盘 | 补焊盘、修正引脚名，不删网表迁就 |
| PAD-MAP-03 | PAD-MAP | design | P0 | 引脚名/编号以符号库为唯一事实源 | 按库改正，禁止臆造引脚 |
| PAD-MAP-04 | PAD-MAP | design | P0 | 电源/地/极性引脚未接对应网络或方向反 | 按数据手册重接，检查 unit 与极性 |
| CONN-01 | CONN | design | P0 | 每个外部信号/电源至少在连接器上有一个焊盘 | 增连接器引脚或改线，孤立信号需说明 |
| CONN-02 | CONN | design | P1 | 连接器每个焊盘有网络，或列入 `no_connect` | 补网络或显式 NC，禁止悬空 |
| CONN-03 | CONN | layout | P1 | 连接器靠板边且插拔方向朝外 | 旋转/平移连接器，让出插拔空间 |
| CONN-04 | CONN | dfm | P1 | 连接器 Pin1、极性、方向在丝印上可辨 | 补 Pin1 标记/极性丝印 |
| CONN-05 | CONN | layout | P0 | 每条走线 leg 要么布通，要么进入显式 `unrouted` | 重试/rip-up；仍失败则阻断并报告限制 |
| GEOM-01 | GEOM | design | P0 | 器件 courtyard 互不重叠（允许重叠须声明） | 移开器件或换小封装 |
| GEOM-02 | GEOM | design | P0 | 所有器件本体在板框内且不越界 | 扩板框或内移器件 |
| GEOM-03 | GEOM | dfm | P0 | 铜/焊盘到板边 ≥ 0.3 mm（V-cut 另计） | 内缩铜皮/挪器件，或改拼板工艺 |
| GEOM-04 | GEOM | mech | P1 | 安装孔/螺钉头 keepout 内无器件与走线 | 清空 keepout 或改孔位 |
| MECH-01 | MECH | mech | P0 | 板框闭合、尺寸与 `spec.constraints` 一致 | 闭合轮廓，修正长宽/圆角 |
| MECH-02 | MECH | mech | P0 | 安装孔孔径/孔位与螺钉、外壳匹配 | 按螺钉规格改孔径与孔距 |
| MECH-03 | MECH | mech | P1 | 板边为连接器本体与插拔留出空间 | 外扩板边或内移连接器 |
| MECH-04 | MECH | dfm | P2 | 贴片工艺需要 2–3 个非对称 fiducial | 加 Mark 点，避开 keepout |
| PWR-01 | PWR | design | P0 | 电源从输入到每个负载电气连续、压降可接受 | 补连接/加宽路径，禁止只连一部分 |
| PWR-02 | PWR | design | P0 | 线宽按电流与温升校核（1 oz 外层 1 A 约 0.5 mm 起） | 加宽或换层/加铜 |
| PWR-03 | PWR | design | P1 | 换层与大电流路径的过孔数量满足载流 | 增加过孔/并孔，减小单孔电流 |
| PWR-04 | PWR | design | P1 | 去耦电容靠近器件电源脚（≤2–3 mm，回路最短） | 移电容/改扇出，先过电容再进引脚 |
| PWR-05 | PWR | design | P1 | 每个电源脚有去耦，容值按数据手册 | 补 100 nF 等，删无意义并联 |
| PWR-06 | PWR | design | P1 | 电源/地平面完整，无被走线切裂的细颈 | 让开平面、补铜/缝合过孔 |
| DFM-01 | DFM | dfm | P0 | 最小线宽/间距 ≥ 板厂能力（默认 0.15/0.15 mm） | 加宽/拉开，或换更高阶板厂 |
| DFM-02 | DFM | dfm | P0 | 过孔环宽 ≥ 0.13 mm（按板厂能力） | 增大焊盘或减小孔径 |
| DFM-03 | DFM | dfm | P0 | IC 引脚间阻焊桥/开窗不连锡 | 改开窗/阻焊桥宽度，调整焊盘间距 |
| DFM-04 | DFM | dfm | P1 | 丝印不压焊盘/过孔，字符高 ≥ 0.8 mm | 移丝印、缩字号、删重叠标号 |
| DFM-05 | DFM | dfm | P1 | 孔径、孔数与板厚满足板厂纵横比 | 改孔/改板厚或换工艺 |
| DFM-06 | DFM | dfm | P1 | 拼板、工艺边、Mark 点按产线要求 | 补工艺边/Mark，调整拼板 |
| RF-01 | RF | design | P0 | 天线净空区无铜、无器件、无走线 | 清空 keepout，按模块厂商尺寸 |
| RF-02 | RF | design | P1 | 射频走线 50 Ω 且参考地连续 | 改线宽/叠层，补参考地 |
| RF-03 | RF | design | P1 | 天线离板边/金属/电池满足模块厂商距离 | 移天线或移金属件 |
| RF-04 | RF | design | P1 | 射频路径最短、少过孔、不跨分割 | 重排/少换层，跨分割处补缝合 |
| USB-01 | USB | design | P1 | USB2 差分阻抗 90 Ω ±10% | 按叠层调线宽/间距 |
| USB-02 | USB | design | P1 | 差分对内等长 ≤ 2 mm（高速更严） | 蛇形补偿，保持耦合间距 |
| USB-03 | USB | design | P1 | 差分参考地连续，不跨分割 | 改参考平面/跨分割处缝合 |
| USB-04 | USB | design | P1 | VBUS 去耦、ESD、限流按规范 | 补 TVS/电容/保险丝 |
| USB-05 | USB | design | P1 | CC/ID 检测与连接器外壳接地正确 | 补 5.1 kΩ 等，外壳接 GND |
| THERM-01 | THERM | design | P1 | 发热器件功耗与铜箔/散热面积匹配 | 加铜/散热过孔/降额 |
| THERM-02 | THERM | dfm | P2 | 热敏器件远离热源 | 拉开距离或加隔离槽 |
| THERM-03 | THERM | dfm | P2 | 大铜面热 relief 兼顾焊接与散热 | 调 relief 辐条/花焊盘 |

## 实现状态（代码与目录的对应关系）

目录是**规则规格**，不等于全部已实现。截至本次改造，`src/kicad_pcb_agent/rules/` 中已落地并可被 audit 执行的规则是：

| 代码 ID | 含义 | 对应目录条目 |
| --- | --- | --- |
| `PAD-MAP-001` | 符号引脚在封装中没有对应焊盘 | PAD-MAP-01/02 |
| `PAD-MAP-002` | 封装焊盘在符号中没有对应引脚（机械焊盘降级为 info） | PAD-MAP-03 |
| `PAD-MAP-003` | 同号焊盘网络冲突（热焊盘全空为 info） | PAD-MAP-03 |
| `KEEP-001` | 走线/过孔穿过 footprint 内 keepout（天线净空等） | RF-01/GEOM-04 |
| `BOARD-001` | 板框面积超过契约预算 | MECH-01 |
| `CONN-001` | DRC `unconnected_items` 映射的未连接网络 | PWR-01 |
| `CONN-002` | DRC `track_dangling` 映射的悬空走线 | CONN-02 |
| `CONN-003` | 布线器显式报告的未布通 leg（含 net/from/reason） | CONN-05 |
| `PWR-*` / `BUS-*` / `USB-*` / `IO-*` | 功能契约失败（`FUNC-001` 规则族）：分压/使能/上拉/CC/去耦/I/O 通路 | PWR-02/03、BUS-01、USB-02 |
| `CONSTRAINT-001` | 显式布局/板级约束未满足（near/edge/keepout/fixed/面积/层数） | MECH-01/GEOM-04 |
| `P100` | 审查清单缺项、无证据或 fail 无对应 issue（review invalid） | REVIEW-01 |
| `NAME-001..009` | 电源网写法不统一、位号/引脚号非法、引脚名冲突等命名问题 | REVIEW-02 |

其余条目是下一阶段的规格；新增规则时先在此表登记，再写 `Rule` 子类和测试，禁止在 audit 里写一次性判断。

## 参考规范

- KiCad 9/10 PCB Editor / DRC / Custom Rules：<https://docs.kicad.org/9.0/en/pcbnew/pcbnew.html>
- KiCad CLI（`pcb drc --format json`）：<https://docs.kicad.org/9.0/en/cli/cli.html>
- Freerouting（net class / keepout / rip-up 流程）：<https://freerouting.org/llms-full.txt>
- tscircuit 自定义 autorouter 契约：<https://docs.tscircuit.com/advanced/create-or-use-custom-autorouter>
- awesome-pcb-workflow（Horizon EDA / KiBot / KiKit 等）：<https://github.com/salitronic/awesome-pcb-workflow>
- Constraint graph PCB legalization（DAC 2025）：<https://doi.org/10.1109/DAC63849.2025.11133304>
- Espressif ESP32-S3 PCB 布局指南：<https://docs.espressif.com/projects/esp-hardware-design-guidelines/zh_CN/latest/esp32s3/pcb-layout-design.html>
- JLCPCB 设计规则：<https://jlcpcb.com/blog/pcb-design-rules-best-practices>
- IPC-2221 / IPC-2222 / IPC-7351 / IPC-A-610（标准文本，需购买或查馆藏）

## 使用约定

- 报告里的 `issues[].code` 直接引用上表 ID；无对应 ID 的新问题先加规则再加判定。
- `P0` 一律 `verdict=fail`、`blocking=true`；不得把 audit/DRC 错误降级。
- 数值阈值是默认能力，实际以板厂工艺能力和叠层计算为准，并在证据里写明来源。
- 规则正文不得出现具体 refdes；示例用 `REF:PIN` 或关系描述。
