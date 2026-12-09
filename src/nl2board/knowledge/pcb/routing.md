---
id: pcb-routing
title: 布线策略与失败处理
tags:
  - routing
  - fanout
  - rip-up
  - unconnected
  - net-order
applies_to:
  - pcb
  - routing
  - review
priority: 80
---

# 布线策略与失败处理

## 顺序与几何

- 先宽后窄：电源/大电流网络优先，按 IPC-2221 载流公式取宽度；信号网按类目取最小宽度。
- 先难后易：焊盘多、扇出窄、跨板长的网络先布；不要按网表字母序。
- 先近后远：同一功能块的引脚优先直连；同网相邻焊盘（≤2 mm）允许直接短接，不绕远路。
- 禁止把“布线失败”当成“已连接”：每个 leg 必须返回 `ok / reason`，失败写入 `unrouted`，由审查门禁显式阻断。

## 扇出与细间距

- 0.5 mm pitch 连接器/QFN 在 2 层板上必须做 fanout：焊盘端部短段 → 过孔 → 内层/背面；不能在焊盘中心直接拉长线。
- 过孔直径与孔环要放得下：0.5 mm pitch 下 0.45 mm 过孔会与相邻焊盘冲突，应改用 0.3 mm 激光孔/4 层，或换连接器。
- 逃逸方向从“焊盘阵列中心”向外，不是从 footprint 原点向外；模块类封装的原点常在天线角，直接用它会把线画进模块内部。
- 边缘连接器优先向板内逃逸，再折向目标；向板外逃逸会撞板边/被裁掉。

## 失败恢复

- 有界 rip-up：只拆与失败走廊相交的少量网络（例如 ≤6 网/≤12 段），快照后重试；失败必须回滚，不能留下半条线。
- 多网序重试：宽网优先/焊盘多优先/最短跨度优先各跑一次，取 unconnected 最少的结果；不要无限随机。
- 仍失败就报告：`unrouted[{net, from, reason}]` + `CONN-003`，并说明是“容量/扇出/层数”哪类限制。

## 规则与验证

- 布线前先生成板级规则（`.kicad_pro` + `.kicad_dru`），再跑 DRC；否则默认规则会制造大量假违规。
- 板边 0.3 mm 是对 track/via 的约束；边缘连接器焊盘可用 `.kicad_dru` 的 pad 条件豁免，不能全局放宽。
- NPTH 安装孔在两层都挖铜，必须作为两层障碍；只按 F.Cu 焊盘处理会让 B.Cu 线穿过钻孔。
- 每次修复后重跑 DRC，保留“违规数 + unconnected 数 + 失败网名”三组证据。

## 参考

- KiCad custom rules: https://docs.kicad.org/9.0/en/pcbnew/pcbnew.html
- KiCadRoutingTools: https://github.com/drandyhaas/KiCadRoutingTools
- Freerouting: https://freerouting.org/llms-full.txt
- IPC-2221: https://www.ipc.org/
