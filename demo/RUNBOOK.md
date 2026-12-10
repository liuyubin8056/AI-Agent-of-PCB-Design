# 答辩演示 Runbook（2026-12-11）

> 目标不是“证明所有板都可用”，而是证明系统**能生成、能检查、敢拒绝**。
> 现场只做 1 次真实 PCB 重建（极简板，约 15–30 秒）；复杂板只看快照，避免超时。

## 0. 答辩前 30 分钟

```bat
cd /d "<本仓库根目录>"
python demo\verify.py
```

必须看到 `✅ 演示材料自检通过`。

再开一个本地页面（答辩时投屏）：

```bat
python -m http.server 8000 -d demo
```

浏览器访问 <http://127.0.0.1:8000/>。若端口占用，换 `8001`。

检查：

- [ ] `demo\cases\01_divider\pcb3d.png` 能显示完整板子（不是左上角小图）。
- [ ] `demo\cases\01_divider\schematic.png` 能显示原理图。
- [ ] `demo\cases\02_esp32_gated\pcb3d.png` 能显示复杂板。
- [ ] 关闭会弹窗的软件（KiCad、串口助手），避免抢焦点。

## 1. 三分钟讲稿

### 0:00–0:30 问题

“一句话生成 PCB，最危险的不是画不出来，而是**看起来画出来了，实际不能用**。我们最初也踩了这个坑：DRC 全绿，但稳压器使能脚被永久关断、分压算出来是 2.59V 不是 3.3V。”

### 0:30–1:30 CASE 01：完整闭环（真实重建）

```bat
rmdir /s /q demo\out\divider 2>nul
python -m kicad_pcb_agent pcb --design demo\cases\01_divider\02_design.json --out demo\out\divider
```

预期输出：

```text
footprints : 5  nets: 3
drc        : violations=5 errors=0 unconnected=0
```

讲：

- 设计 IR 明确写了 R1/R2/C1/J1/J2，不是“让模型画线”。
- 功能契约：R1=470Ω、R2=180Ω，空载 3.323V。
- 建板：合法化 → 布线 → DRC 0 error / 0 unconnected。
- 审计：88/100 pass；5 条 warning 都是丝印，不是电气问题。

展示：

```bat
python demo\summary.py 01_divider
```

打开 `demo\out\divider\pcb3d.png`（或页面上的 CASE 01）。

### 1:30–2:20 CASE 02：审查拦住复杂板

打开页面 CASE 02，或：

```bat
python demo\summary.py 02_esp32_gated
```

讲：

- 功能契约是过的：I²C 上拉 4.7k、LDO 反馈 3.298V、USB CC 5.1k。
- 但几何审查不通过：38 DRC error、24 unconnected、keepout、courtyard 重叠。
- 系统结论是 **fail / 不可直接投产**，没有把板图藏起来假装通过。
- 这正是“审查端变严”的代价：不合格率上升，但**假通过率下降**。

### 2:20–3:00 CASE 03：建板前止损

打开页面 CASE 03，或：

```bat
python demo\summary.py 03_bq_blocked
```

讲：

- 电源板在原理图/仿真阶段就被 `pre-PCB gate` 拦下，没有进入建板。
- 原因写在 `09_pre_pcb_gate.json`，不是等 DRC 才发现。
- 这是“任务前简报 + 审查反馈”两层缓解的落点：先把验收条件说清楚，再让门禁按同一套条件拒绝。

## 2. 如果现场翻车

| 现象 | 处理 |
|---|---|
| `pcb` 命令超时/报 KiCad 错 | 停止重建，直接打开 `demo/cases/01_divider/pcb3d.png` 和 `11_pcb_audit.json`，说“这是同一设计在 22:10 的保存结果，现场重建只是复现” |
| `python -m kicad_pcb_agent` 找不到 | 确认在 `kicad_pcb_agent` 目录；或 `set PYTHONPATH=.` 后重试 |
| 浏览器打不开 | 直接双击 `demo/index.html`；图片和 JSON 都是相对路径 |
| 页面图片空白 | 检查 `demo/cases/.../pcb3d.png` 是否存在；`python demo/verify.py` 会指出 |
| 被问“为什么 ESP32 不通过” | 承认 2 层板 + 0.5mm pitch USB-C 的 fanout 限制；说明这是真实边界，不是演示脚本造假 |

## 3. 评委可能追问

**Q：这和“让大模型直接画 PCB”有什么区别？**
A：模型只输出设计 IR（器件、网络、布局意图），坐标/走线/DRC 由代码和 KiCad 引擎做；审查用 facts + 规则，不靠模型自评。

**Q：怎么保证审查不是“另一个模型随口说”？**
A：确定性 error（DRC、keepout、未连接、功能契约）直接强制 P0；LLM 的 P0 必须有 code/evidence，否则降级。12 项 checklist 缺项、fail 无 issue 都会判 review invalid。

**Q：仿真用什么？**
A：优先调用 KiCad 自带的 `ngspice.dll`（`engine=kicad-ngspice`），同时导出 `.cir`；没有 ngspice 时回退内置 DC 求解器，不把外部工具设成硬依赖。

**Q：为什么简单板能过，复杂板过不了？**
A：简单板网络少、间距大；复杂板受 2 层布通率、细间距连接器 fanout、安装孔/基准点放置影响。我们选择**如实 fail**，而不是放宽规则让它“看起来通过”。

**Q：课程“仿真软件评测”怎么对应？**
A：`07_behavior.json` / `.cir` 是外部 I/O 工作点证据；`SIM-EN-001` / `SIM-FB-001` 是行为断言；报告里有失败案例（2.59V、SYS 未建模）。这就是 EDA Bench 式“看电气行为，不看文本像不像”。

## 4. 现场不要做

- 不要现场跑完整 `python -m kicad_pcb_agent run "...ESP32..."`：会调用 LLM，2–5 分钟且结果不稳定。
- 不要现场重建 CASE 02/03：CASE 02 约 2–4 分钟且仍 fail；CASE 03 本来就不建板。
- 不要承诺“4/4 安装孔、3/3 fiducial”：当前是尽量放置，CASE 01 是 3/4 + 3/3。
- 不要说“所有 DRC 都 0”：CASE 01 是 0 error / 5 warning；CASE 02 是 38 error。

## 5. 提交材料索引

- 演示页：`demo/index.html`
- 自检：`demo/verify.py`
- 摘要：`demo/summary.py`
- 用例：`demo/cases/01_divider`、`02_esp32_gated`、`03_bq_blocked`
- 基准报告：`docs/benchmark-2026-12-09.md`
- 设计/审查说明：`docs/pcb-design-contract.md`、`docs/pcb-rule-catalog.md`、`docs/simulation-review.md`、`docs/review-policy.md`
