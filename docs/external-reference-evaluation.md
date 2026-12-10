# 外部参考仓库评估与植入方案（kicad_pcb_agent 视角）

- 日期：2026-11-27
- 评估对象：kicad-happy、PCB-Agent-Teams、pcb-agent-workflow、pcba-design-skills
- 视角：只针对 `kicad_pcb_agent/`（IR → 自写发射器 → kicad-cli 验证 → 两轮 LLM 审批）这条主线，不涉及仓库内其他目录
- 方法：读上游 README / SKILL.md / 关键脚本源码 + **在本机真实产物上实测**（不是只看文档）

---

## 0. 结论速览

| 仓库 | 本质 | 对 kicad_pcb_agent 的位置 | 结论 | 估算成本 |
| --- | --- | --- | --- | --- |
| [kicad-happy](https://github.com/aklofas/kicad-happy) | 11 个 skill + 纯 stdlib 分析器（MIT） | 生成之后的**独立第二视角**：ERC 不看的那一层（电源树/去耦/ESD/选型证据/测试点/几何连通） | **已植入**：`kicad` 技能装进项目 `.agents/skills/`，95 份历史产物 **95/95** 解析成功（含 5 例几何近失诊断）；值得再花半天接进 pipeline | 半天（接入） |
| [PCB-Agent-Teams](https://github.com/Zane456/PCB-Agent-Teams) | 10 个 skill 的全流程工作区（PolyForm NC，仅 Claude Code，macOS 实测，Windows 有缺口） | **多智能体协作的方法论**：协议三分法、结构化回传、STATUS 单活状态、门禁失败即回退 | 不装代码，抄 5 条协议，改造现有两轮审批 | 1.5 天 |
| [pcb-agent-workflow](https://github.com/John-owo/pcb-agent-workflow) | 流程文档 + 校验脚本 + 实板范例（MIT，Windows 验证） | **验证纪律**：网表等价门禁、机器可读 release-checks、只读审查+两轮上限+"摘要不是证据" | 抄 3 条纪律，不抄架构 | 0.5 天 |
| [pcba-design-skills](https://github.com/Keitark/pcba-design-skills) | 8 个 skill，知识清单+门禁规则为主（MIT，静默 4 个月） | **审查 rubric**：schematic-humanizer 的视觉审计规则、circuit-audit 清单 | 抄 2 份清单；`compare_connectivity.py` 与现有 V040 重叠，不重复引入 | 0.5 天 |

一句话：**kicad-happy 该"接线"，另外三个该"抄规则"**。四个仓库都不能替你生成电路——它们全部面向"已有工程的分析/评审/制造"，而 kicad_pcb_agent 的难点在生成侧。

---

## 1. 实测证据：kicad-happy 在 kicad_pcb_agent 产物上到底行不行

### 1.1 解析能力（硬结论）

用上游 `skills/kicad/scripts/analyze_schematic.py` 对 `kicad_pcb_agent/runs/*/schematic.kicad_sch` 全量批跑：

| 指标 | 结果 |
| --- | --- |
| 输入文件 | 95 份 `.kicad_sch`（`runs/*/` 全部产物，含 `_emit`、`_halfadder`、`_spike` 等中间产物） |
| 解析成功 | **95 / 95**，0 失败；仅 5 份带 1 条 analyzer diagnostic（见 1.2） |
| 版本识别 | `file_version: 20231120`、`kicad_version: 8.0`（与发射器输出一致，KiCad 10 的 CLI 也能读） |
| finding 总数 | 665 条（单份 3–14 条） |
| 严重度分布 | error 190（= 95 × 2，恒为 `DS-001` + `SS-001`）、warning 9、info 466 |
| 检测器分布 | `DO-DET` 设计观察 123、`LA-AUD` 生命周期 90、`DC-DET` 去耦 69、`RC-DET` RC 滤波 48、`EP-AUD` ESD 30、`NT-001` 单 pin 网 14、其余 6 |
| 单份耗时 | Python 启动 + 分析 < 3 秒（95 份顺序跑在一次工具调用内完成，约 1 分钟级） |
| 依赖 | 纯标准库，Python 3.13.7 直接跑通，**不需要安装 KiCad** |

最新一次 run（`20261127-171028`，3 元件 LED 指示灯）的详细输出：

```
statistics: components=3, nets=3, wires=20, power_rails=[+5V(5V), GND]
nets: +5V(2 pins), GND(2 pins), __unnamed_0(2 pins)
connectivity_issues: unconnected_pins=[], single_pin_nets=[], multi_driver_nets=[]   → 全空
summary: 4 findings = 2 error + 2 info
  error  audit_datasheet_coverage  (DS-001: 全板 0 个 MPN、0 份数据手册)
  error  audit_sourcing_gate       (bom_lock=0%, missing_mpn=[J1,R1,D1])
  info   audit_led_circuits        (LED 驱动方式识别)
  info   audit_lifecycle_skipped   (未联网做生命周期审计)
trust_summary: 4/4 deterministic, provenance 25%, trust_level=high
```

### 1.2 连通性：与 ERC 高度重叠，但几何层面抓到过一次 ERC 没抓的

95 份里只有 5 份出现 `connectivity_issues`（共 17 条），全部是 2026-11-20 的旧 NE555 系列。交叉核对：

- `single_pin_net_findings` / `multi_driver_nets`（例：`20261124-191836` 的 `A1.4 (GND)` 单 pin 网、`20261120-192711` 的 `+5V` 三驱动）**kicad-cli ERC 已经报了**（`ERC:pin_not_connected`、`ERC:pin_to_pin`），这些 run 本来就是 `status=fail`；
- 在干净产物上（ERC 0、网表回读 0 mismatch），它的 `connectivity_issues` 同样全空。

真正的差异在**几何层面**。那 5 份 run 各带 1 条 analyzer diagnostic：

```
schematic.connectivity.build_net_map  (CoordinateNearMiss)
power symbol 'GND' at (82.55, 54.61) mm is 0 mm from wire (82.55, 29.21)-(82.55, 106.68)
effect: not connected (KiCad joins exact coordinates)
```

也就是说：GND 符号"看起来"压在导线上，KiCad 却因为**不在端点、没有 junction** 而不认这条连接。这类问题：

- `kicad-cli sch erc` 不报（电源符号本身不缺驱动）；
- `verify.check_netlist` 不报（V040 只比对 IR 声明过的**元件引脚**，电源符号不在其中）；
- 视觉审查看不出（PNG 上就是一根线和一个 GND 符号叠着）。

这是目前唯一被证实"analyzer 抓到、我们全绿"的类别。2026-11-27 的产物（layout 重构后）已不再出现该诊断，但**没有任何机制保证它不复发**——这正是接进 pipeline 的理由。

排除这一类之后，别把它宣传成"比 ERC 更强"——它不是。它不可替代的价值是 **ERC 根本不看的那一层**：

1. 电源树 / 轨电压 / 睡眠电流 / 电源时序；
2. 去耦、ESD、连接器地分布；
3. 选型证据链（MPN、数据手册覆盖率、BOM 锁定率）——本项目完全没有；
4. 测试点覆盖、装配复杂度、可仿真性；
5. **每条 finding 自带 `confidence` / `evidence_source` / `rule_id`**——这正是 LLM 审查最缺的"可引用的证据"。

### 1.3 两个必须知道的坑

- **error 是噪声**：95 份全部稳定报 2 条 error（共 190 条），都是 `DS-001`（无数据手册）+ `sourcing_gate`（无 MPN）。这是"教学项目的正常状态"，不是电路错误。接入时必须默认降级为 warning（另加 `LC-007` lifecycle 噪声），否则每份产物都被判 fail。
- **真正有效的发现长这样**：`SP-001` 短路 3 处、`NT-001` 单脚网 14 条、`RS-001` 无源驱动 2 处——这三类才是接管判定时值得升级为 error 的；其余在 `info` 层做报告展示即可。
- **`fab_release_gate.py` 的退出码**：FAIL 退 1、WARN 默认退 0（必须加 `--strict` 才是 1），且 `-s`/`-p` 两份输入均必填；我们现在只有原理图，所以 gate/EMC 阶段先不用。
- **技能目录体积**：11 个 skill 的 `description` 都极长（单条 600–1200 字符），整包装进 DSH 会让**每一轮**的技能目录膨胀。只装 `kicad` 一个。

---

## 2. kicad-happy 的三层植入（推荐 A + C，B 作为实验臂）

### 2.1 已完成：C 层——技能层（给人和 agent 的交互入口）

```
<项目>/.agents/skills/kicad/      # 129 文件 / 3.7 MB，实体复制（非 junction）
    SKILL.md                      # 块状 YAML frontmatter，DSH 可直接加载
    LICENSE                       # MIT，Copyright (c) 2025 Andrew Klofas
    scripts/  references/  review/
```

- 为什么放 `.agents/skills/`：这是上游自带的跨客户端布局（仓库里同时有 `.agents/skills`、`.claude-plugin`、`.codex-plugin`），DSH 的 `project-agents` 根（rank 200）会扫描它。放这里**不用写 `~/.dsh`**，随项目走、可提交、可删。
- 验证：`skills_list` 已能看到 `kicad` 且 `loadable: true`；从新位置跑脚本输出与原地一致（4 findings，逐字段相同）。
- 删除方式：`rm -rf .agents/skills/kicad`，无其他副作用。

### 2.2 建议下一步：A 层——把分析器接进 pipeline（半天）

新增 `kicad_pcb_agent/src/kicad_pcb_agent/external.py`：

```python
"""kicad-happy 分析器封装：deterministic findings → kicad_pcb_agent Diagnostic。"""
from __future__ import annotations
import json, os, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]          # kicad_pcb_agent/src/kicad_pcb_agent/x.py → 项目根
ANALYZER = Path(os.environ.get(
    "KICAD_PCB_AGENT_ANALYZER",
    ROOT / ".agents/skills/kicad/scripts/analyze_schematic.py",
))

def analyze_schematic(schematic: Path, out_json: Path) -> dict:
    """跑上游分析器。注意：沙箱禁止管道，stdout/stderr 必须重定向到文件。"""
    log = out_json.with_suffix(".log")
    with open(log, "w", encoding="utf-8") as fh:
        proc = subprocess.run(
            [sys.executable, str(ANALYZER), str(schematic), "-o", str(out_json), "--compact"],
            stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, cwd=str(ANALYZER.parent),
        )
    if proc.returncode != 0 or not out_json.exists():
        raise RuntimeError(f"analyzer failed: {log}")
    return json.loads(out_json.read_text(encoding="utf-8"))
```

`pipeline.py` 的挂载点（`[4/6]` 网表回读之后、`[5/6]` 视觉审查之前）：

```python
analysis = None
if options.analyzer:
    _log("[4b/6] kicad-happy 独立分析")
    analysis = analyze_schematic(schematic, store.path("08_analyzer.json"))
    store.save_json("08_analyzer_summary.json", {
        "summary": analysis["summary"],
        "trust": analysis["trust_summary"],
        "bom_lock": analysis["bom_lock"],
        "power_rails": analysis["statistics"]["power_rails"],
    })
    _log(f"      findings={analysis['summary']['total_findings']} "
         f"trust={analysis['trust_summary']['trust_level']}")
```

严重度映射（写进 `external.py` 的 `to_diagnostics()`）：

| 上游 | 本项目 | 说明 |
| --- | --- | --- |
| `DS-001/DS-002/DS-003`、`sourcing_gate` | `warning`（可静默） | 选型证据缺失，教学项目常态 |
| `analyze_connectivity` 的 error | `error` | 与 ERC 互为交叉验证 |
| 其余 error | `warning` | 需人工 triage |
| info | `info` | 进报告"设计观察"，不参与判定 |

**关键决策：analyzer 默认不参与 `status` 判定**，只作为 `report["analysis"]` 与 HTML 的一个板块，并作为 review2 的输入证据。理由是 1.3 的噪声问题；等 `--strict-analyzer` 打开时才把它算进 pass/fail（用于消融实验的"严格执行"臂）。

### 2.3 B 层——把它当"确定性 critic 的工具层"（多 Agent 的正确用法）

现状：`review.py` 的两轮审查都**没有工具**，只有 JSON/PNG 和提示词。实测代价很清楚：

| run | ERC 错误 | 网表回读 | kicad-happy 连通性 | 视觉审查 |
| --- | --- | --- | --- | --- |
| `20261127-171028`（3 元件 LED） | 0 | 0 mismatch | 全空 | **fail（4 issues）** |

也就是说：**唯一把这个 run 判死的是 LLM 视觉审查，所有确定性检查都通过。** 在一份 3 元件、ERC 全绿的设计上判 fail，属于低精度误判——这恰好是"无工具 critic"的典型症状（也解释了为什么需要给 critic 装工具、且要求证据）。

升级方案（对应 PCB-Agent-Teams 的"结构化回传"与 pcb-agent-workflow 的"摘要不是证据"）：

- `ReviewResult` 增加 `evidence: list[str]` 字段，要求每条 issue 必须引用 `rule_id` / net 名 / 引脚号 / 坐标之一；
- review2 的输入追加 analyzer 摘要（power rails、decoupling、ESD、connectivity），提示词明确"没有 evidence 的 issue 只能标 suggestion，不能导致 fail"；
- review1 输入追加 `circuit-audit` 清单条目（见 §4.3）。

这样"多 Agent"才不是三个 LLM 互相附和，而是 **LLM（语义）+ 规则（V0xx/ERC）+ 分析器（kicad-happy）** 三方证据合议。

### 2.4 复现命令（可写进报告附录）

```bash
# 单份
python .agents/skills/kicad/scripts/analyze_schematic.py \
       kicad_pcb_agent/runs/<run_id>/schematic.kicad_sch -o /tmp/analysis.json --compact
# 人类可读版
python .agents/skills/kicad/scripts/analyze_schematic.py \
       kicad_pcb_agent/runs/<run_id>/schematic.kicad_sch --text --audience reviewer
```

---

## 3. PCB-Agent-Teams：多智能体工作能抄的 5 条

先对齐现状：kicad_pcb_agent 实际已有角色链 **analyst（plan）→ designer → critic1（review_netlist）→ repairer → critic2（review_visual）**，但存在三个结构性问题：

1. 角色只有提示词差异，**没有契约**（输出字段不统一，无 evidence）；
2. **没有共享状态文件**，只有事后 `09_report.json`，中途谁卡住看不出来（`plan_test4.log` 只有一行就是例子）；
3. critic **没有工具**，只能凭 JSON/像素猜。

可搬（按性价比排序）：

| # | 协议 | 落到 kicad_pcb_agent 的具体做法 | 成本 |
| --- | --- | --- | --- |
| 1 | **plan-first + 禁静默 workaround** | 现有 plan 阶段已有 `generate_plan + review_plan`；补一条"不得为让流程继续而绕过 gate，失败要显式回退"进 system prompt | 0.5 天 |
| 2 | **结构化回传契约** | 统一 `{verdict, evidence[], issues[{severity,rule,net,pin,fix}], files_changed[], next_action}`；缺 evidence 的 issue 自动降级 | 0.5 天 |
| 3 | **主线程独占决策** | 明确"IR 冻结 / 参数取值 / 是否重试"只能由 pipeline 主流程决定，子 agent 不得自行改 design.json | 0.2 天 |
| 4 | **STATUS 单活状态 + append-only 回滚** | 新增 `runs/<id>/status.json`：`{phase, artifacts{}, blockers[], stale[]}`，每次转场覆写当前状态、回退时追加历史；HTML 预览读它显示进度 | 1 天 |
| 5 | **sentinel 前置门禁** | 用 `design.json` 的 hash + mtime 做 sentinel：analyzer/审查产物若基于旧 IR 则判 stale，拒绝复用 | 0.5 天 |

**它自己踩过的坑值得当对照组**：`known-bugs.md #7` —— 统计 ERC 时只 grep `pin_not_connected=0`，结果漏掉 22 个 `endpoint_off_grid`。结论：**必须按 severity 统计总错数**。kicad_pcb_agent 的 `erc_to_diagnostics` 目前是按类型映射后再筛 error，行为正确，可作为"我们没犯这个错"的论据写进报告。

搬不了：Windows 下 `pcbnew` 解释器缺口（其 setup 明说"Windows will hit path assumptions; WSL is the realistic route"）、macOS 路径假设、Python 3.12 硬锁、KiCad 10 API、PolyForm NC 的代码（课程可读可用，但不宜再分发）、以及它其实**没有编排运行时**（无 `settings.json`、无 `agents/`，全靠提示词）。

---

## 4. pcb-agent-workflow + pcba-design-skills：抄纪律，不抄架构

### 4.1 网表等价门禁（pcb-agent-workflow）

它的 `compare_netlist.py` 用 `kicad-cli sch export netlist --format kicadxml` 前后对比"每个 net 的 (ref,pin) 集合"，忽略网名差异。kicad_pcb_agent 已有 `verify.check_netlist`（V040/V041 逐网回读），但**缺少跨版本对比**。采纳为实验指标：

- 每次 repair 前后各导一次网表 → 记录 **net 级 delta**（新增/丢失的 pin）；
- 报告里给"修复是否只动了应该动的地方"，直接支撑 D5（最小 Patch）的论证。

### 4.2 三态门禁（INCOMPLETE ≠ PASS）

现在 `status` 只有 `pass/fail`，而 `review2` 的失败经常是"看不清/没把握"。改成三态：

| 状态 | 触发 | 退出码 |
| --- | --- | --- |
| `pass` | 全部确定性检查 + 审查通过 | 0 |
| `warning` | 确定性检查通过，但存在未 triage 的 warning / 审查降级的 suggestion | 1 |
| `incomplete` | 工具缺失（ngspice/PDF 渲染失败）、审查未执行、产物 stale | 2 |
| `fail` | 确定性检查失败 | 3 |

`incomplete` 绝不折算成 pass——这一条直接抄它的 SKILL 明文。

### 4.3 审查清单（pcba-design-skills）

**schematic-humanizer 的视觉审计规则**（8 条，正好补 review2 的空口径）：

1. 导线/总线不得压在符号、位号、值、标题、注记上；
2. 禁止四路交叉、隐式 junction、叠标签；
3. 就近连接画实线，标签只用于跨页/长距；
4. 分页顺序：连接器 → 保护/电平转换 → 处理 → 存储/输出；电源在上、地在下、左→右；
5. 每页导 PDF + 可读 PNG，整页与密集区都要看；
6. 约束标 `[SPEC]/[TARGET]/[TBD-MEASURE]`；
7. 连通性必须**精确相等**且 ERC 无新增；
8. 变更必须显式出现在连通性 delta 里，禁止藏在"美化"里。

**circuit-audit 清单**（改造成 review1 的 rubric）：绝对最大值与 VIH/VIL 余量、上电/掉电/半供电（back-power）、未用引脚与 boot strap、去耦值与摆放意图、稳压器稳定性与热裕量、总线所有权与 break-before-make、按 critical/major/minor/information 分级并要求 evidence。

`compare_connectivity.py` 只认 KiCad **XML 网表**，与我们的 V040 重叠且要先导网表，**不引入**，只借它 `--self-test` 的自检思路。

---

## 5. 落地排期（插进 8 周计划）

| 阶段 | 内容 | 工时 | 交付 |
| --- | --- | --- | --- |
| P0 | 技能植入（已完成）+ `external.py` + `08_analyzer.json` + report/HTML 展示（不参与判定） | 0.5 天 | 每次 run 多一份独立分析 |
| P1 | analyzer 摘要进 review2；`ReviewResult.evidence`；三态 status；repair 前后 netlist delta | 1 天 | 审查有证据、状态可信 |
| P2 | E5 消融实验：critic 三臂（无工具 LLM / 规则+ERC / 规则+ERC+analyzer） | 1–2 天 | 误判率/漏判率/token 三组数据 |
| P3（进阶） | S6 出 PCB 后再装 `emc`、`spice`，`analyze_pcb.py` 进 DRC 闭环 | 2 天 | DRC/EMC 报告 |

P0 当天就能产出报告素材：`findings` 分布、`trust_level`、`bom_lock`、`power_rails`、`test_coverage`，都是"我们的生成器产出可被工业级分析器读懂"的硬证据。

---

## 6. 风险与许可

| 风险 | 说明 | 处置 |
| --- | --- | --- |
| 上游变动 | kicad-happy v3.0.2 活跃；输出 schema 已是 1.4.0 | vendor 固定版本 + 在 `THIRD_PARTY_NOTICES` 记 commit；`schema_version` 不匹配时拒绝解析 |
| 误报 | DS-001 恒定 2 条 error | 默认降级为 warning，只进报告 |
| 体积 | 技能 3.7 MB | 只装 `kicad`；不要整包 11 个技能 |
| 许可 | kicad-happy MIT（需保留版权声明，已随技能放 LICENSE）；PCB-Agent-Teams PolyForm NC（课程/研究可用，不可再分发）；pcba-design-skills MIT 但案例图 CC BY-SA 4.0 需署名 | 报告中标注来源与许可 |
| 维护断档 | pcba-design-skills 已静默约 4 个月 | 只抄清单，不依赖其脚本 |

---

## 7. 验收标准

1. `skills_list` 显示 `kicad` 且 `loadable: true`、`diagnostics: []`（已达成）；
2. 对 `runs/*/schematic.kicad_sch` 全量批跑 100% 可解析（已达成 95/95）；
3. 单 run 接入后增量耗时 < 3 秒；
4. analyzer 与 ERC 在连通性上**零冲突**（冲突即人工核查，作为质量指标记录）；
5. review2 每条 fail 级 issue 都带 `evidence`；无 evidence 的不得导致 fail。

---

## 附：本次实测留痕

- 分析器路径：`.agents/skills/kicad/scripts/analyze_schematic.py`（上游 `skills/kicad/` 实体复制，MIT）
- 样例输出：`docs/evidence/analyzer-sample-20261127-171028.json`
- 批量结果：`docs/evidence/analyzer-batch-summary.json` —— 95 份产物 95 成功（0 失败）；665 条 finding（error 190 = 95×`DS-001`+`SS-001`、warning 9、info 466）；5 份旧 NE555 run 各带 1 条 `CoordinateNearMiss` 几何近失诊断；干净产物上 `connectivity_issues` 全空

---

## 8. 实施进度（2026-11-27 晚）

- **P0 已完成**：`kicad_pcb_agent/src/kicad_pcb_agent/external.py`；pipeline 在网表回读后执行 `[4b/6] kicad-happy 独立分析`；产物 `08_analyzer.json` / `08_analyzer_summary.json` / `08_analyzer_diagnostics.json`；report 增加 `analysis` 与 `analyzer_diagnostics`；HTML 预览新增「独立分析（kicad-happy）」卡片（电源轨、trust、BOM lock、几何连通计数、finding 明细）。
- **P1 部分完成**：
  - `ReviewResult.issues[*].evidence` 已落库；`_normalise` 对无 evidence 的 error 自动降级为 warning（`review.py`）。
  - review2 输入追加分析器摘要（`review2_text(prompt, design, analysis)`），提示词要求 evidence 可引用（net/pin/rule/坐标）。
  - 三态 `status`：`pass / warning / incomplete / fail`，CLI 退出码 `0/1/2/3`；`incomplete` 不折算为 pass。
- **未完成**：repair 前后 netlist delta、`status.json` 单活状态文件、sentinel stale 检查、P2 三臂消融实验、P3 PCB/EMC。
- **实测**：LED（3 件）findings=4、trust=high、rails=2、geo=0；555（12 件）findings=9、trust=mixed、geo=0。分析器对两份产物均 0 冲突。
