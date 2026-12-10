# PCB 设计契约（字段表）

本文件是 kicad_pcb_agent PCB 阶段的**唯一字段契约**。prompt 只保留角色/目标/输出契约/阶段/知识包 id；
数值口径与布局规范在 `src/kicad_pcb_agent/knowledge/`，规则编号见 `pcb-rule-catalog.md`。
契约与知识冲突时，以本契约和确定性 audit 为准。

## 1. 设计 IR（designer 输出，`spec + ir + blocks_used`）

| 字段 | 类型 | 必填 | 约束 | 消费者 |
| --- | --- | --- | --- | --- |
| `spec.title` | str | 是 | 板名，短 | 报告/评审 |
| `spec.board_type` | str | 是 | 稳定枚举式短名（`led_indicator` 等） | 布局/评审 |
| `spec.supply` | str | 是 | 供电描述，含电压 | 电源审计 |
| `spec.functions` | list[str] | 是 | 每条可验证 | 需求一致性 |
| `spec.constraints` | list[str] | 否 | 尺寸/接口/环境等硬约束 | 布局/评审 |
| `ir.components` | list[obj] | 是 | 见下表 | 全部下游 |
| `ir.nets` | list[obj] | 是 | 见下表 | 全部下游 |
| `ir.no_connect` | list[str] | 否 | 形如 `REF:PIN` | ERC/评审 |
| `ir.layout` | obj | 否 | 声明式布局提示，见 §2 | 确定性摆放/布线 |
| `blocks_used` | list[str] | 否 | 复用的 block 名 | 报告 |

### 1.1 component

| 字段 | 类型 | 必填 | 约束 |
| --- | --- | --- | --- |
| `ref` | str | 是 | 前缀合法且全局唯一，从 1 起 |
| `lib_id` | str | 是 | 必须来自 catalog，不得臆造 |
| `value` | str | 是 | 标准值/型号/颜色 |
| `footprint` | str | 是 | 不确定写 `""`，由封装映射补 |
| `block` | str | 是 | 功能块名（中文短名），同块协同 |
| `notes` | str | 否 | 替代原因/假设 |
| `unit` | int | 否 | 多单元器件从 1 起，同一 ref 多条目 |

### 1.2 net

| 字段 | 类型 | 必填 | 约束 |
| --- | --- | --- | --- |
| `name` | str | 是 | 信号网唯一；电源网用标准名（GND/+5V/+3V3/VBUS…） |
| `pins` | list[str] | 是 | `REF:PIN`；PIN 用 catalog 引脚名或编号 |
| `class` | `power`\|`signal` | 是 | 电源网必须 `power`，允许 IR 层单引脚 |

## 2. 布局提示 `ir.layout`（LLM 可写，**只声明关系**）

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `blocks[].name` | str | 已存在的 `block` 名 |
| `blocks[].order` | int | 摆放先后（小在前） |
| `blocks[].side` | `top`\|`bottom` | 可选 |
| `constraints[].type` | `near`\|`edge`\|`keepout`\|`fixed` | 关系类型 |
| `constraints[].ref` / `target` | str | 已存在的 ref/net |
| `constraints[].value` | float | `near` 距离 mm；`fixed` 用 `x_mm/y_mm` |
| `nets[].route_first` | bool | 优先布线的网 |
| `nets[].layer` | `F.Cu`\|`B.Cu` | 可选 |
| `nets[].width_mm` | float | 目标线宽 |

禁止字段：`x`/`y` 坐标（`fixed` 约束内除外）、走线路径、任意几何脚本。最多 12 条。

## 3. 确定性事实（audit / facts，只读输入）

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `board.width_mm` / `height_mm` / `layers` | float/int | 板框与层数 |
| `metrics.min_width_mm` | float | 实测最小线宽 |
| `metrics.recommended_width_mm` | float | 按电流/温升推荐 |
| `metrics.clearance_mm` | float | 实测最小间距 |
| `nets[].pads` | list | 该网络实际焊盘 |
| `components[].decoupling` | obj | 去耦距离/数量 |
| `findings[].code` | `A10x/A11x/A12x` | 确定性缺陷编号 |
| `coverage` | obj | 检查覆盖率，缺项必须说明 |

## 4. 评审输出（`pcb_review`，JSON）

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `verdict` | `pass`\|`fail`\|`warning` | 有 P0 必 `fail` |
| `score` | int 0–100 | 与 checklist/issues 自洽 |
| `blocking` | bool | P0 或 fail 时 true |
| `summary` | str | 2–4 句，含最严重问题与数字 |
| `checklist[]` | `{name,status,evidence}` | 固定 12 项；fail 必须对应 issue |
| `issues[]` | obj | `code/priority/severity/category/target/message/evidence/impact/fix` |
| `issues[].priority` | `P0`\|`P1`\|`P2` | 与 severity 严格对应 |
| `issues[].evidence` | str | 必须是 audit/DRC/BOM 的原始数字或对象 |

## 5. 知识包 frontmatter（`knowledge/**/*.md`）

| 字段 | 类型 | 必填 | 约束 |
| --- | --- | --- | --- |
| `id` | str | 是 | 全局唯一，kebab-case |
| `title` | str | 是 | 展示标题 |
| `tags` | list[str] | 是 | 块状 YAML；用于 prompt/阶段检索 |
| `applies_to` | list[str] | 是 | 阶段名或 `all` |
| `priority` | int | 是 | 越大越先选（0–100） |
| `body` | markdown | 是 | 15–40 行，可执行、无具体 refdes |

正文末尾给 1–3 个权威 URL（Espressif / KiCad docs / IPC / JLCPCB / USB-IF）。
