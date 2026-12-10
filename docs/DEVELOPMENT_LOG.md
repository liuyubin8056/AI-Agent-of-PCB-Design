# 开发日志（2026-11-20 → 2026-12-10）

这份日志记录项目从“环境与发射器”走到“门禁、审计、评审、基准”的过程。写法偏档案：日期、现象、数字、根因、修法、证据位置，能查到就写，查不到就不写。

口径说明：

- 日期来自 git 提交时间与 `runs/` 目录名（`YYYYMMDD-HHMMSS`）。
- “通过/失败”沿用当时的判定口径；早期没有四态，日志里会注明。
- 测试数量按当时记录：2026-12-09 基线 136 passed；2026-12-10 白天为 239 个用例，晚间加入需求澄清与板框契约后为 245 个，均已全量跑通。
- 更细的方法论（为什么这样设计）见 `docs/DEVELOPMENT.md`；本文件只讲发生过什么。

## 一、总览

| 日期 | 里程碑 | 可核对证据 |
| --- | --- | --- |
| 2026-11-20 | 环境与路线定稿：不驱动 GUI，文本发射 + kicad-cli 当裁判 | `299c598`（首个 MVP） |
| 2026-11-23 | 多单元 74 系列、密集布局、电源分区、簇内聚布线 | `ba417d5`、`6d47ef0` |
| 2026-11-27 | 计划模式 + MCP + kicad-happy 三态；pcbcalc 12 项检查单；功能框与 A3 自适应 | `934e351`、`b5909c0` |
| 2026-12-01 | ELK 候选与度量、连接器停靠、候选闸门、折弯代价 | `b2c80ca`…`f5f7d8f` |
| 2026-12-04 | 原理图阶段稳定：固定 IR 回归、视觉降级、planner JSON 抢救 | 44→50 tests；`50e2953` |
| 2026-12-05 | PCB MVP：封装、布局、双层 A*、DRC | 56 tests；`9ab2c7b` |
| 2026-12-08 | 门禁前移、PCB 审计与评审、布局意图、路由短路修复、JSON 信封修复 | `runs/20261208-*` |
| 2026-12-09 | 多会话并行；4 用例基准 | `runs/_evaluation/2026-12-09-benchmark/` |
| 2026-12-10 | 基准回归修复：`FOOTPRINT-001` 门禁、`pcb_blocked → fail`、文档定稿 | `tests/test_footprints.py`、`tests/test_gate.py` |

## 二、2026-11-20 ~ 11-27：先把“谁说了算”定下来

第一周没有急着写提示词，先定三条约束：

1. 不驱动 pcbnew/eeschema GUI。原理图没有稳定的进程内 API，靠点击无法回归；改为自写 KiCad 文本发射器，kicad-cli 只做裁判。这是后续能跑 100+ 次可回溯运行的前提。
2. 固定输出 KiCad 8 格式（`version 20231120`）。本机装的是 KiCad 10.0.7（`F:\KiCard`），装 KiCad 8 会破坏环境；10 能打开 8 格式，反过来不行。
3. LLM 只输出 JSON（IR），不写 S 表达式、不碰坐标。所有坐标由确定性布局器给出。

11-20 的 MVP（`299c598`）已经能“一句话 → IR → 原理图 → ERC”，但布局是单一手写摆放器：元件挤在一起、线穿器件体。11-23 加入多单元 74 系列解析（`ba417d5`）与电源分区，11-27 加计划模式（`934e351`）——先让模型写计划、再由独立评审挑错，最后才生成 IR。这一步后来救了“555 多画一条 LED 支路”那类错误：计划评审的 P105 直接把它拦下，元件从 13 个降到 10 个。

## 三、2026-12-01：单一路线不够，开始做候选

手写摆放器“太挤”、ELK“太散”，两者都不稳定，于是改成同一份 IR 并排出图，再用确定性指标挑。当天引入的度量包括元件包围盒、重叠、折弯、交叉与串联绕行；`_layout_score` 用几何分加上每处 25 分的串联罚。

同日修掉两个“假指标”：

- **折弯恒为 0**：`_bends()` 当时是占位实现，恒返回 0。改成在端点图上统计“两段共享一个端点且方向垂直”的次数后，5V LED 得 4、NE555 得 23。指标先自证，再拿来比较——这条后来写进 `docs/DEVELOPMENT.md` 原则 3（可复算评分）。
- **短路的图拿最低几何分**：评分只看线长与交叉，不看电气。修法是给候选加闸门：网表 mismatch 直接 `+10000` 淘汰；2026-12-01 的加法器五个候选因此全被判负（8 处 mismatch、ERC 14），项目选择 `fail` 而不是发图。

也是这一天，连接器从“被当成电源件旋转 90°”改为“停靠在信号伙伴附近、强制 0°”，解决竖排文字压引脚。

## 四、2026-12-04：原理图阶段的四次失败与 20 个修复

当天 9 次 LLM 请求、约 457 秒一次完整运行，暴露的问题集中在四类。下面按“现象 → 根因 → 修法”记录。

### 4.1 计划 JSON 被截断

- 现象：`20261204-191844`、`-200327`、`-201334` 三次 planner 解码失败，报“model kept returning empty/invalid JSON”。
- 根因：`finish_reason=length`，输出在 JSON 中间被切断。
- 修法：按递增 `max_tokens` 重试（上限 64,000）；planner 失败后再纠错一次；被截断的响应不写缓存。

### 4.2 电源轨被短路

- 现象：`20261204-202006` 原理图出现 3 处电源短路。
- 根因：发射器把固定的电源支线横跨到异网区域。
- 修法：电源符号与 `PWR_FLAG` 直接锚在 `pin-stub` 端点，不再单独画跨区支线；A* 的障碍覆盖页边距；只有同电源网才允许汇入电源总线。

### 4.3 中文需求只生成 4 个被动件

- 现象：`20261204-204238` 输入“方波/振荡/频率/占空比/幅值”，输出只有 4 个电阻电容。
- 根因：检索词表没有把“方波/振荡”映射到 `Timer:NE555P`，也没有把“幅值可调”映射到 `Device:R_Potentiometer`。
- 修法：补中文→符号映射，测试固定这两个断言；计划或评审失败时停止绘图，不再“先画一张再说”。

### 4.4 两次运行布局漂移

- 现象：同一句 prompt 两次生成的原理图布局不同，diff 无法比较。
- 根因：遍历 `set`/`dict` 的顺序受哈希随机化影响。
- 修法：所有影响输出的遍历改 `sorted()`；比较前剥离 uuid。之后同一 IR 的输出文件哈希一致。

### 4.5 其余修复（按类别）

| 类别 | 现象 | 根因 | 修法 |
| --- | --- | --- | --- |
| 语法 | 14 条 `endpoint_off_grid` | 坐标不是 1.27mm 倍数 | 发射前统一对齐栅格 |
| 语法 | KiCad 打不开含 `no_connect` 的原理图 | 写成了 `(at x y 0)` | 改为两坐标 `(at x y)` |
| 语法 | 555 图上文字乱码 `DISH`/`MNR655P` | 旋转角叠加到文字 | 文字角取 `-rotation`，180° 归 0 |
| 多单元 | 74LS08 解析出 22 个脚 | 每个 unit 重复公共电源脚 | 按 `(unit, number)` 去重，IR 带 unit；74LS08 得 14 脚 |
| 多单元 | 74HC86 加载失败 | `extends` 继承后仍用父名 | 按 `_<unit>_<style>` 尾段重命名 |
| 网表 | 图能打开、网表却断 | 线端没落到 pin stub | 加网表回读，V040 报缺网、V041 报多网 |
| 布局 | 跨块网络只剩标签 | A* 失败后没有兜底 | 通道路由 → L 形 → dogleg；只避符号体 |
| 布局 | 元件压住功能框标题 | 框图先画、元件后放 | 先算内容包围盒再选纸，居中平移在生成 body 之前 |
| 布局 | 多列功能块叠在同一坐标 | 首版只更新 `col_width` 没推进 `cursor_x` | 修 cursor 推进；`pin_net` 增加引脚名→号别名 |
| 评审 | 视觉把 C2 判成接错电源 | 导线靠近电源符号，视觉越权裁决连通性 | 连通性只认网表；视觉 error 只作 warning；error 必须带 evidence |
| 评审 | 计划评审失败仍继续绘图 | 失败分支没抛错 | 严格 schema；修正复审一次仍不过则 `PipelineError` |
| 流程 | 可修的 stub 端点交叠被当硬冲突 | 冲突检查早于分离 | 先分离不同网 stub，再查硬冲突 |
| 流程 | 候选进入修复轮后丢掉原选项 | 重发射按默认参数 | `_ENGINE_OPTIONS` 按引擎名取回参数 |

当天的验证结果（`2026-12-04`）：

| 用例 | 候选 | 几何分 | ERC | 网表 mismatch | 状态 |
| --- | --- | --- | --- | --- | --- |
| 5V LED | classic | — | 0 | 0 | pass |
| NE555 | classic | 885 | 0 | 0 | pass |
| NE555 | elk | 1015 | 0 | 0 | pass（ELK 更松，选 classic） |
| 1 位全加器 | 五候选 | — | 14 | 8 | fail（闸门判负） |
| 可调方波 | classic | 1018 | 0 | 0 | warning（视觉 4 条排版建议） |

## 五、2026-12-05：PCB 阶段第一次落地

PCB 侧先做四件事：封装选择、布局、双层 A* 布线、DRC 回读。首版基线（`runs/20261205-*`）：

| 用例 | 封装 | 网 | 线段 | DRC error | DRC warning | unconnected |
| --- | --- | --- | --- | --- | --- | --- |
| 5V LED | 3 | 3 | 13 | 0 | 0 | 0 |
| NE555 | 10 | 7 | 117 | 3 | 2 | 2 |
| 1 位全加器 | 10 | 10 | 189 | 14 | 10 | 6 |

已知限制：焊盘边距 0.4mm、净空 0.45mm；密集板会残留 `clearance` 与 `track_dangling`。这两条在后面的审计里变成可复算的规则，而不是“看运气”。

## 六、2026-12-08：门禁前移与 PCB 审计/评审

这一天是项目形态变化最大的一天。

### 6.1 视觉审查降级

12-01 的 C2 误判之后，规则改为：

- 视觉 `error` 不再阻断，只作 warning；
- 视觉调用失败或缺失，记 `incomplete`，不能算 pass；
- 确定性错误没清零时，不导出 PDF/SVG/网表/BOM，`artifacts.withheld = "schematic-not-clean"`；
- `REPAIR_SYSTEM` 要求逐条修根因，禁止“删网遮掩”。

### 6.2 PCB 审计与评审落地

新增 `pcb_audit.py`：不依赖 KiCad 与 LLM，直接解析 `.kicad_pcb` 的 s-expression，合并 DRC 与 IR，按规则 ID 给 finding，每条带实测数字。预算取 JLCPCB 两层 4/4mil 工艺（0.10mm）：线宽 0.10、间距 0.10、钻孔 0.20、环宽 0.10、板边 0.30、电源最小线宽 0.40。

`pcb_review.py` 的约束同时定死：有 P0 必判 fail；12 项 checklist 每项要有 evidence；审计已判 error 的不得降级；模型连续两次返回非法 JSON 即 fail。

### 6.3 一次“假干净”的运行

`20261208-201822`（seed=163842）：

- 原理图 classic：0 mismatch、ERC 0；
- 视觉：7 条 warning，无 error；
- PCB：18 个封装、153 段线、DRC 3 个 unconnected（VBUS 与 +3V3 细间距逃逸）；
- 审计 80 分、评审 68 分 fail、12 条 issue、blocking；
- 最终 `status=fail`，`pcb_hidden=true`，`pcb.png` 删除，只留证据文件。

这次运行确立了“PCB 有 DRC error 或 unconnected，就不能把板图给用户”的硬规则。

### 6.4 路由短路：三轮返修没有进展

`20261208-180035` 连续返工三轮，DRC error 依次 16 → 14 → 14 → 14。根因不是模型不努力，而是发射器/路由器本身画错：

- R3:1、R4:1、U1:1、U1:16 被并成同一个网；
- C2、C4、U1:10、U2:1、U2:3 漏连；
- LLM 看不到坐标，无法通过“再想一次”修好。

修法两层：

1. 保留 `labels` 候选：每引脚一个标签，不依赖走线交叉；
2. `Router(isolate_nets=True)`：把异网 cell 当硬障碍，`_path_clear` 同时检查异网 pin 与铜线。

修后 classic 30 段线、0 mismatch、0 ERC。

### 6.5 JSON 信封 bug

用户修改设计时报 `PipelineError: model kept returning empty/invalid JSON`。两个根因：

- 复制 design 时多了一个 `}`，把 `blocks_used` 挤出根对象；
- 模型把 `response_format` 的信封 `{"type": "json_object", ...}` 当成业务对象返回。

旧解析用“首个 `{` 到末个 `}`”切片，两个都救不了。修法：

- `_balanced_objects()` 用花括号栈取完整顶层对象，优先选同时含 `spec` 与 `ir` 的；
- `_unwrap_design()` 剥 `{"design": {...}}` 与 `type=json_object` 信封；
- REPAIR/MODIFY prompt 明确要求设计对象在顶层。

回放 `20261208-222734`：29 元件、18 网、validate 0 error。`tests/test_json_repair.py` 固定 4 个用例。

### 6.6 布局意图（路线 B）

模型不再给坐标，只写意图：`blocks` 的顺序与边、`near`/`edge`/`keepout`/`fixed`、`route_first`、`layer`、`width_mm`。代码把意图编译成硬约束或软代价，非法 hint 只 warning。PCB 上 `edge` 默认跳过——移动已布线的连接器会改变焊盘逃逸方向，实测会短路；需要时用 `NL2BOARD_ALLOW_PCB_EDGE=1` 打开。

`test_layout_intent.py` 9 个用例；LED 固定 R1=(60,60) + near D1≤12mm 构建成功、0 unrouted；BQ24295 用例 18 封装 / 19 段 / 0 unrouted，仍有 2 处细间距未通，属两层工艺限制。

## 七、2026-12-09：多会话与第一次横评

### 7.1 多会话并行

原来用全局 `_RUN_LOCK`，网页只能排队。改动：

- 删锁，`ThreadingHTTPServer` 直接并行；
- pipeline 的 `LOGGER`/`EVENT_SINK` 改为 `ContextVar`，`Options` 增加 `logger`/`event_sink`；
- 会话返回 `running_job`，完成写 `runs/<id>/web_job.json`；
- `runstore.new_run_id` 用 `mkdir` 原子占位，避免同秒重名。

`tests/test_webapp_concurrency.py` 用 `Barrier(2)` 证明两个任务真并行且日志不交叉；`test_runstore.py` 证明同一秒 8 个 id 不重复。当时 136 passed。

### 7.2 基准：4 个用例，总分 2.6/5

评分方式是第三方按 EDA Bench 的外部 I/O 电气行为打分，模型 `deepseek-flash`，每次 `--fresh`，命令为 `python -m nl2board run --pcb --fresh --model deepseek-flash "<prompt>"`（当时包名 `nl2board`，现为 `kicad_pcb_agent`）。

| # | 用例 | 状态 | 板框 | DRC | 审计/评审 | 得分 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 12V→3.3V 电阻分压 | warning | 15×31mm | 0 error / 0 unconnected | 88 pass | 4.3 |
| 2 | CR2032 + NE555 闪灯 | fail | 34×31mm | 0 / 0 | 62 fail（封装错） | 1.9 |
| 3 | ESP32-S3 + I2C 传感器 | fail | 64×60mm | 38 error / 24 unconnected | 19 fail | 2.2 |
| 4 | BQ24295 充电 + 3.3V | warning（PCB 阻断） | — | — | gate fail | 2.1 |

逐个用例的关键事实：

**用例 1（分压）**：5 器件 3 网；分压比 180/(470+180)=0.2769，输出 3.323V，静流 18.46mA，R1 耗散 160mW，戴维南 130.2Ω；带 1mA 负载后 3.19V。板 15×31mm，5 条丝印 warning。工具缺陷：`07_behavior.cir` 只导出了 `V_12V`，没有 R1/R2，`07_behavior.json` 里 `3V3_OUT=0.0`，ngspice 只解出 `_12v=12`，纯无源分压“仿真失明”却 `passed=true`。审查还写了“+12V 干线满足 1.0A 预算”，而设计总电流只有 18.5mA——数值幻觉。

**用例 2（NE555）**：NE555D 是 8 脚符号，封装选了 `DIP-4_W7.62mm`（4 焊盘），缺 5/6/7/8。PAD-MAP-001 直接判错；A102 报 4/26 引脚缺失；A103 报 `CONT_BYPASS` 只有 1 个焊盘。审计 62 fail。但 pre-PCB gate 当时只查 contract/sim/names，不看封装可解析性，视觉也 pass，直到 PCB 阶段才发现。DRC 0/0 是“假干净”：缺失引脚的网络根本没有生成。频率按 1/(0.693×(470k+2×470k)×1µF)≈1.02Hz，LED 电流 (3−1.8)/1k≈1.2mA。

**用例 3（ESP32）**：功能正确（+3V3=3.298V、I2C 上拉 4.7k、EN pass、gate ok），PCB 却有 38 个 DRC error、24 处未连接。12 项阻断为 A111（courtyard 3 项 + items_not_allowed 11 项）、A120（VFB 最窄 0.15mm，低于 1.00A 预算的 80% 阈值 0.24mm）、A136（8 对 courtyard 重叠）、CONN-001（24）、CONN-003（15 个 leg 未布通）、CONSTRAINT-001（near R7~J1 52.37mm vs 8mm；near C7~U1 31.77mm vs 5mm）、KEEP-001（+3V3 1 段、EN_RST 2 段、BOOT_IO0 2 段，共 5 段走线加 1 个过孔穿 U1 天线禁布区）。自动 relayout 后 449 分，比原板 404 更差，系统保留原板。

**用例 4（BQ24295）**：需求写 BQ24295，实际落成 BQ24230RGT，没有 Power Path，功能实质丢失。21 器件 14 网，U2=AP2112K-3.3，SYS 连 U1:OUT、U2:VIN、U2:EN。`SIM-EN-001` 报 U2:EN 的 SYS=0V，高有效却接近地，三轮返修没解，gate fail，PCB 阻断。最终状态给的是 warning，与“阻断”语义不一致，后来改为 fail。

横向根因：

- **P0**：封装选择缺“符号引脚↔封装焊盘”可解析性硬门禁（用例 2）；指定型号被静默替换（用例 4）；keepout 检查泛化失败（用例 3）。
- **P1**：仿真覆盖不全，未建模节点当 0V（用例 1/4）；legalize 不用 courtyard 与 pad 外廓，导致 8 对重叠；`near` 只记账不闭环；PCB 重建只换网序（`NL2BOARD_ROUTE_ORDER=span`），等于没真正重建。
- **P2**：审查数值幻觉；计划评审 fail 仍继续；状态语义不一致；机械件“尽力放置”无汇总（4 个安装孔只落 3 个）。

## 八、2026-12-10：把基准的 P0 改成回归

基准之后先修两条最硬的：

1. **封装可解析性进 pre-PCB gate**。`pre_pcb_gate` 对每个非电源元件调 `validate_footprint`，失败写 `FOOTPRINT-001`（severity=error、category=wrong_part），消息为“选中的封装 … 缺少符号引脚焊盘”。`tests/test_footprints.py` 复现历史 bug：DIP-4 缺 5/6/7/8，断言 `ok=False`、`missing=["5","6","7","8"]`。
2. **阻断即 fail**。`pcb_blocked` 进入 `_final_status`，与 `schematic_change`、gate fail 一视同仁；`tests/test_gate.py` 锁住“缺评审不算 pass”“PCB 审查 blocking 判 fail”“关闭评审仍保持 pass”等分支。

同日整理交付文档：`docs/pcb-design-contract.md`、`docs/pcb-rule-catalog.md`、`docs/review-policy.md`、`docs/simulation-review.md`、`docs/design-report.md`、`docs/benchmark-2026-12-09.md`，以及本日志与方法论。演示材料按快照口径复核：`python demo/verify.py` 13 项 PASS。

仍未解决、且已写进文档的：

- 01 分压的安装孔只落 3/4（H2 与其它孔重叠被跳过），另 3 个 fiducial 正常；这是“尽力放置”，不阻断，但会让人误以为 4 个都落了。
- 无源网络的仿真仍然“失明”：`07_behavior.cir` 不含分压电阻，`3V3_OUT` 恒 0，需要把无源网络也导出或显式标 `unmodeled`。
- 两层板细间距布通率仍是瓶颈（用例 3 的 24 处未连接、15 个 leg 是真实的，不是 DRC 误报）。

## 九、决策与教训

1. **不驱动 GUI**。点击无法回归；文本发射 + kicad-cli 裁判才能让 100+ 次运行可回溯。代价是要自己实现发射器与路由器，收益是每次失败都能定位到代码行。
2. **LLM 只写 IR**。把幻觉限制在“选型、引脚名、参数”这些可校验的层面；符号库是唯一真值。
3. **连通性只认网表**。视觉曾被“导线靠近电源符号”骗过；DRC 也会被“缺失焊盘”骗过。网表回读是唯一同时看得到“图上”和“实际连接”的裁判。
4. **布局不赌单一路线**。手写摆放器太挤、ELK 太散，并排出图 + 确定性评分 + 网表闸门，比反复调一个算法可靠。
5. **指标先自证**。折弯恒 0 的教训：一个从未被验证的指标，会稳定地给出错误排序。
6. **局部补丁会互相抵消**。缺全局目标与回归集时，修 A 会弄坏 B；固定 IR 回归与多候选是解药。

## 十、遗留问题（按优先级）

| 优先级 | 问题 | 现状 | 下一步 |
| --- | --- | --- | --- |
| P1 | 串联链仍走 L 形 | `_VERTICAL_CHAINS` 有雏形，默认关闭 | 打开并用固定 IR 回归验证折弯下降 |
| P1 | 连接器方向与长扇出 | 已能停靠，长扇出仍绕 | 加扇出通道与层分配 |
| P1 | 无源网络仿真失明 | 用例 1 的 `3V3_OUT=0.0` | 导出无源网络或标 `unmodeled` |
| P2 | 视觉审查定位 | 仍是建议器，不定位到具体坐标 | 要求输出 bbox/refdes，人工确认 |
| P2 | ELK 依赖 Node | 无 Node 时少一组候选 | 预生成或本地化 |
| P3 | 机械件尽力放置 | 4 孔落 3，不阻断 | 加“机械件放置汇总”告警 |

## 十一、数字口径

- **136 passed**：2026-12-09 旧 README 记录的基线（`pytest` 全量，danger-full-access）。
- **239 passed**：2026-12-10 白天全量运行结果；新增了封装门禁、状态四态、基准回归等测试。
- **245 passed**：2026-12-10 晚新增需求澄清、板框契约与确认流程 6 条测试后的全量结果。
- **2.6/5**：基准 4 个用例的平均分，单例为 4.3、1.9、2.2、2.1。
- **404 / 449**：用例 3 原板与自动 relayout 后的审计分；449 更差，故保留原板。
- **88 / 19 / 62**：用例 1、3、2 的审计分；用例 2 的 62 是封装错误导致，不是布线分。

## 十二、去哪里核对

- 基准全文与逐用例根因：`docs/benchmark-2026-12-09.md`；原始 run 仅在本机 `runs/_evaluation/2026-12-09-benchmark/`，不随仓库分发。
- 契约、规则、审查策略、仿真口径：`docs/pcb-design-contract.md`、`docs/pcb-rule-catalog.md`、`docs/review-policy.md`、`docs/simulation-review.md`。
- 演示快照与来源：`demo/cases/*/PROVENANCE.txt`；现场讲解口径见 `demo/RUNBOOK.md`。
- 代码入口：`src/kicad_pcb_agent/pipeline.py`（编排与状态）、`emitter.py`（发射）、`verify.py`（网表回读）、`pcb_audit.py`（审计）、`pcb_review.py`（评审）、`pcb_rebuild.py`（门禁与重建决策）。
- 回归：`tests/test_gate.py`、`tests/test_footprints.py`、`tests/test_pcb_rebuild.py`、`tests/test_json_repair.py`、`tests/test_webapp_concurrency.py`。
