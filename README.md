# nl2board

自然语言 → 电路 IR → KiCad 原理图。LLM 只输出**引脚与接线 JSON**，KiCad 文件由确定性代码发射；生成后经过两轮独立子智能体审批（网表字段审查 + 渲染图视觉审查），并做网表回读校验。

## 快速开始

### 一键启动（推荐）

- Windows：双击 `start.bat`
- 命令行：`powershell -ExecutionPolicy Bypass -File start.ps1`
- macOS / Linux / Git-Bash：`./start.sh`

脚本会依次做：找 Python → 检查 `.env`（缺失就复制模板并打开记事本）→ 跑 `doctor`
→ 挑一个空闲端口（默认 8765，被占用自动 +1）→ 启动后端并**打开浏览器**。
可选参数：`-Port 9000`、`-NoBrowser`、`-SkipDoctor`、`-Reload`（先杀掉占用端口的旧进程）、
`-SmokeTest`（起服务、自检 200、自动退出，用于 CI）。

网页应用只有一个进程：后端（`webapp.py`）同时提供 JSON API 和静态单页，
所以「前后端」是同一服务，脚本一起拉起。

### 手动启动

```bash
# 1. 配置密钥（只读 .env，不读系统环境变量）
copy .env.example .env
# 编辑 .env，填入 LLM_API_KEY

# 2. 环境自检（KiCad 不在 PATH 也可以，会自动找常见安装位置）
python -m nl2board.cli doctor

# 3. 一句话生成原理图
python -m nl2board.cli run "5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯"

# 4. 启动网页应用（输入需求 / 查看结果 / 一键打开 .kicad_sch / 继续改需求）
python -m nl2board.cli web --port 8765
```

网页会打开 `http://127.0.0.1:8765`；页面左侧是历史设计，右侧可输入自然语言、查看实时日志、在结果卡里点「打开原理图」直接拉起 KiCad，底部输入框可下达修改指令（如「把限流电阻改成 1kΩ」）。

如果直接运行 `python -m nl2board.cli` 找不到包，先安装（开发模式）：

```bash
python -m pip install -e .
```

## 它是怎么工作的

```
自然语言
  └─(LLM)─> Spec + 电路 IR (JSON：元件、网络、引脚)
              └─> 确定性校验（引脚名/网络/短路/去耦…）
                    └─> 子智能体第一轮审批（只看 JSON + 权威引脚表）
                          └─> 布局（连接性摆放 + 电源朝向）
                                └─> 正交 A* 布线（1.27mm 栅格，折弯计费，禁止穿器件）
                                      └─> KiCad 发射器（纯 Python 写 .kicad_sch）
                                            └─> kicad-cli ERC
                                                  └─> PDF/SVG/PNG/网表/BOM
                                                        └─> 网表回读比对（输入 IR == 导出网表）
                                                              └─> 子智能体第二轮审批（看渲染图）
                                                                    └─> runs/<id>/preview.html
```

关键约束：

- **LLM 不写 S 表达式**，也不决定坐标。它只写 IR；摆放、旋转、走线、电源符号全由代码决定。
- **引脚用符号名**（`D1:A`、`U1:XTAL1`）引用，发射时查符号库转成真实引脚，杜绝模型编造编号。
- **连线必须真的连**：信号网优先用导线（正交 A*，折弯有代价、器件体是障碍），只有确实布不通才退回网络标签。
- **原理图自包含**：用到的符号会内嵌进 `lib_symbols`，换台电脑打开不会出现问号。
- 输出格式固定为 **KiCad 8**（`version 20231120`），KiCad 8/9/10 均可打开；本机用 KiCad 10 的 CLI 验证。

## 命令

| 命令 | 作用 |
| --- | --- |
| `nl2board doctor` | 检查 Python / kicad-cli / 符号库 / PyMuPDF / API key 来源 |
| `nl2board run "..."` | 完整流水线，产物在 `runs/<时间戳-描述>/` |
| `nl2board run "..." --mode free` | 关闭积木提示（消融实验对照） |
| `nl2board run "..." --no-review` | 跳过两轮审批（调试用） |
| `nl2board emit design.json` | 只把已有 IR 发射成原理图 |
| `nl2board web` | 启动本地网页应用 |
| `nl2board list` | 列出历史运行 |

## 产物目录

```
runs/<run_id>/
├─ preview.html          # 单次运行的静态报告
├─ schematic.kicad_sch   # 生成的原理图（网页上可一键打开）
├─ schematic.pdf / .png / svg/
├─ netlist.net / bom.csv
├─ 00_symbol_catalog.txt # 本次检索到的符号与权威引脚表
├─ 01_design_attempt*.json
├─ 02_diagnostics.json
├─ 03_review_netlist.json
├─ 05_erc_diagnostics.json
├─ 06_review_visual.json
├─ 07_netlist_check.json # IR 与导出网表的逐网比对
├─ 09_report.json        # 汇总（含 parent_run / instruction）
├─ llm_calls.jsonl       # 每次调用与 token 用量
└─ manifest.json
```

## 配置

所有配置都在 `nl2board/.env`（已 gitignore）：

| 变量 | 说明 |
| --- | --- |
| `LLM_API_KEY` | API key（必填） |
| `LLM_BASE_URL` | 默认 `https://api.deepseek.com`，可指向任意 OpenAI 兼容接口 |
| `LLM_MODEL` | 默认 `deepseek-flash` |
| `KICAD_CLI` | 可选，手动指定 `kicad-cli` 路径 |
| `KICAD_SYMBOL_DIR` | 可选，手动指定符号库目录 |

## 当前状态

- [x] 符号库解析 + KiCad 10 → 8 语法降级
- [x] IR Schema / 确定性校验 / 修复循环
- [x] 原理图发射器（电源符号、PWR_FLAG、正交走线、junction、no_connect）
- [x] 连接性布局 + 正交 A* 布线（折弯计费、器件避障）
- [x] ERC / PDF / SVG / 网表 / BOM 导出
- [x] 网表回读校验（逐网比对，防"看着连了其实没连"）
- [x] 两轮独立审查
- [x] 本地网页应用：生成 / 修改指令 / 一键打开 `.kicad_sch`
- [ ] PCB 布局布线 + DRC 闭环
- [ ] 多 Agent 协作（需求分析 / 设计 / 审查三角色）
- [ ] 仿真评测


## 工作历程

> 按时间记录每个可运行里程碑（对应 commit 见文末表格），供最终报告与答辩引用。

### 2026-11-20 环境勘察与路线定型

- 实测本机：Python 3.13.7、KiCad **10.0.7**（`F:\KiCard`，不在 PATH）、`kicad-cli` 的 `sch erc` / `sch export netlist|svg|pdf|bom` / `pcb drc` 全链路可用；KiCad 自带 Python 3.11.5 可 `import pcbnew`。
- 用 KiCad demo `pic_programmer` 验证：ERC 0 违规、网表/SVG/PDF/BOM 导出、PCB DRC 0 违规，退出码均为 0 —— 确定「**不驱动 GUI，交给官方 CLI 当裁判**」的技术路线。
- 定下编译式流水线：自然语言 → Spec → 电路 IR(JSON) → 确定性校验 → KiCad 发射器 → ERC/网表 → 两轮独立审批 → 渲染图。

### 2026-11-20 发射器 spike：第一个 ERC=0 的原理图

- 自写 S 表达式读写（区分裸原子与引号串，否则 `hide`/`yes` 会被误引号化）。
- 建立符号库索引：`F:\KiCard\share\kicad\symbols` 共 **22,905** 个符号；把 KiCad 10 语法降级为 **KiCad 8**（`version 20231120`），并用 KiCad 10 CLI 验证可读（新读旧）。
- 手写 LED IR 发射原理图：电源符号、PWR_FLAG、正交走线、`no_connect`；首版 14 条 `endpoint_off_grid`，把坐标对齐 1.27mm 栅格后 **ERC 0 违规**。
- 踩坑记录：沙箱内 `subprocess.run(capture_output=True)` 必失败（禁止管道），全部改为重定向到日志文件；`no_connect` 必须是 `(at x y)` 两坐标，写成三坐标会让 KiCad 8 拒绝加载。

### 2026-11-20 MVP 流水线：一句话 → 原理图 → 双审通过

- 模块：`schema.py`（Spec/IR/Design 契约）、`validate.py`（V0xx 确定性检查）、`llm.py`（磁盘缓存 + 重试 + usage 日志）、`prompts.py`（目录检索、设计/审查/修复提示词）、`emitter.py`（纯代码写 `.kicad_sch`）、`render.py`（kicad-cli 封装 + PDF→PNG）、`review.py`（两轮子智能体审批）、`runstore.py`（`runs/<id>/` 版本化）、`html.py`、`pipeline.py`、`cli.py`。
- 首个端到端：「5V 电源供电，用限流电阻点亮一个红色 LED，作为电源指示灯」→ 2 元件 3 网、ERC 0、两轮审批 pass。
- 第二阶段用 555 闪烁电路压测，暴露 label 拼接可读性差、长线穿器件体等问题。

### 2026-11-20 布局/布线重写：从 label 拼接改为真导线

- 参考（子智能体调研）：ELK layered 的分层与端口约束、netlistsvg 的超边拆分、SPAR(1994) A* 迷宫布线、libavoid 的折弯代价、Weave(arXiv 2607.03835) 的「只排信号网 + 并查集回读校验」。
- 新增 `layout.py`：连接性 BFS 摆放 + 电源脚朝向偏好 + 去耦电容横移 + 标题栏禁区；大设计（>8 元件）改为按引脚包围盒行打包。
- 新增 `router.py`：1.27mm 栅格四向 A*，代价 = 步长 3.0 + 转弯 8.0，器件包围盒与已布 stub 都是硬障碍，多端网星形布线并自动补 junction。
- 新增 `verify.py`：导出网表**回读**与输入 IR 逐网比对（V040/V041）——曾真实抓到一次「图上连着、网表断开」的短路。
- 结果：LED 一条竖直线 **0 折弯**；555 全部信号网用导线连接，ERC 0、网表 0 mismatch、两轮审批 pass。
- 确定性修复：布局里所有 dict/set 迭代改为 `sorted()`，两次运行的 uuid-stripped 原理图完全一致。

### 2026-11-20 网页应用与本地配置

- `webapp.py` + `web/index.html`：纯标准库单页应用，支持输入自然语言生成、实时日志、结果卡、**一键打开 `.kicad_sch`**、底部**修改指令**（基于上次设计生成新版本并记录 `parent_run`）。
- 配置迁移到 `nl2board/.env`（`.env.example` 模板）：程序只读 `.env`，不再读取系统环境变量；`doctor` 会打印 key 来源。

### 2026-11-23 多单元封装与「加法器」压测

- 支持 74 系列多单元封装：IR 增加 `unit`，布局/发射/校验按 `(ref, unit)` 索引；修 `extends` 子符号命名（`74HC86 extends 74LS86` 时 KiCad 会拒绝加载）。
- 修 `LLMError: empty completion`：实测 `finish_reason=length`、`reasoning_content` 吃光 8000 token；改为默认 16000、空内容且截断则翻倍重试（上限 64000），并把 `finish_reason` 写进 `llm_calls.jsonl`。
- 修电源轨短路：电源网先布、rail/flag 占位后信号布线避让；密集布局（18 元件）改为行打包。
- 电源/去耦区停靠：纯电源件（芯片电源单元 + 去耦电容）按「一片芯片一组」排到页面底部，不再散落角落。
- 新增 **V019**（信号网只连输入脚 = 无驱动）与提示词规则 12（对外输入/输出必须用连接器引出）；模型因此为加法器补出 J1（A/B/CIN）与 J2（SUM/COUT）。
- 视觉审批口径收敛：只有「会让人接错线」的缺陷算 error，审美问题降为 warning，消除同一张图 pass/fail 抖动。
- 结果：「用基础门电路芯片搭建一个加法器」18 元件 → ERC 0、网表 0 mismatch、两轮审批 pass；LED / 555 回归 pass；11 个单元测试通过。

### 2026-11-23 簇内聚与电源分区（第二次提交）

- 问题：加法器里同一片 74HC86 的 4 个门被分散到不同行，跨芯片的长线横穿整张图；芯片电源单元与去耦电容因为没有信号边，被 BFS 甩到左下角，看起来像孤岛。
- 布局增加两级结构：
  - **簇内聚**：先按 `ref` 把同一片芯片的多个单元聚成一簇，簇之间按信号连接强度做 BFS 排序（`_cluster_order`），再在簇内按 unit 排序后装箱（`_pack_rows`）。
  - **电源分区**：`_dock_power_parts` 识别"所有引脚都在电源网上"的纯电源件，按「一片芯片一组（100nF + 该芯片 VCC/GND 单元）」停靠到页面底部，等间距对齐。
- 密集排版宽度收敛到 203.2mm、簇间 15.24mm、行距 20.32mm，避免所有元件挤成一行。
- 结果：加法器 18 元件两轮审批 pass、ERC 0、网表 0 mismatch；LED / 555 回归 pass；11 个单元测试通过。

### 2026-11-23 四项布线质量优化（待确认后合入单个 commit）

- **端口定向**：`_best_rotation` 的评分加入引线长度估计（pin 旋转后坐标 + stub 5.08，与邻居中心的曼哈顿距离），朝向相同但更短的旋转胜出。
- **簇感知行内排序**：打包后每行按「其他行邻居的平均 x」排序，但先按 `ref` 成组、再排组，保证同一片芯片的单元不会被拆散。
- **电源总线**：纯电源件（芯片电源单元 + 去耦电容）不再一 pin 一个符号，改为上下两条 trunk：每网一个直立符号 + 一个 `PWR_FLAG`，垂直短引线 + junction 接入。加法器电源符号从 12 个降到 2 个。
- **文字避让**：按 Reference/Value 的近似文本框给路由器加障碍；若文本框会盖住任何引脚或 stub 端点则跳过，避免上次 ±5.08 光晕把 stub 挡死的老问题。
- 结果：加法器 18 元件 ERC 0 error（9 条 warning 全部为可读性提示）、网表 0 mismatch、两轮审批 pass；LED / 555 回归 pass（555 ERC 0 违规）；11 个单元测试通过。

### 里程碑与提交对照

| 日期 | 里程碑 | 验证方式 |
| --- | --- | --- |
| 11-20 | 发射器 spike | 手写 LED IR → ERC 0 |
| 11-20 | MVP 流水线 | LED 提示词端到端 pass |
| 11-20 | 布局/布线重写 | LED 0 折弯、555 pass、网表回读 0 mismatch |
| 11-20 | 网页应用 + `.env` | Chrome/HTTP 冒烟 + `/api/run`、`/api/modify` pass |
| 11-23 | 多单元 + 密集布局 + 电源区 | 加法器 18 元件 pass |
| 11-23 | 簇内聚（按芯片成簇排序） | 加法器两轮 pass、ERC 0、网表 0 |
| 11-23 | 四项布线优化（定向/排序/电源总线/文字避让） | 加法器 pass、555 ERC 0、单测 11 通过 |
| 11-24 | 一键启动脚本（start.bat/ps1/sh） | SmokeTest：`/api/runs` → 200 |

## 致谢

符号库格式参考 KiCad 官方文档与 `kicad-cli` 行为；布局/布线思路参考 ELK layered、netlistsvg 的超边拆解与 SPAR 的 A* 迷宫布线，详见设计报告。
