"""Routing-connectivity rules driven by the DRC report.

The check is intentionally generic: it reports *what the DRC proved* (an open
net, a dangling track) and a generic repair, never a package-specific recipe.
"""

from __future__ import annotations

import re

from .base import Finding, Rule, RuleContext, register


def _item_texts(entry: dict) -> list[str]:
    out: list[str] = []
    for sub in entry.get("items") or []:
        if isinstance(sub, dict):
            text = str(sub.get("description", "")).strip()
        else:
            text = str(sub).strip()
        if text and text not in out:
            out.append(text)
    return out


def _nets_from_texts(texts: list[str]) -> tuple[str, ...]:
    """Pull ``[NET]`` tokens out of KiCad DRC item descriptions."""
    nets: list[str] = []
    for text in texts:
        for match in re.findall(r"\[([^\]]+)\]", text):
            name = match.strip()
            if name and name not in nets:
                nets.append(name)
    return tuple(nets)


class UnconnectedNet(Rule):
    id = "CONN-001"
    category = "connectivity"
    severity = "error"
    description = "Every net must be fully connected (DRC unconnected == 0)."

    def evaluate(self, ctx: RuleContext):
        entries = [e for e in ctx.drc if e.get("type") == "unconnected_items"]
        if not entries:
            return
        details = [text for entry in entries for text in _item_texts(entry)]
        yield Finding(
            id=self.id,
            severity="error",
            category=self.category,
            refs=_nets_from_texts(details),
            title=f"存在 {len(entries)} 处未连接网络，板子不能投板",
            detail="DRC 的 unconnected 是确定性事实；必须补线/补 via 后重跑，不能靠评审解释。",
            evidence=tuple(details[:8]) or (f"unconnected_items={len(entries)}",),
            measurements={"count": len(entries)},
            fix="逐网补线或在换层处补回流 via，重跑 DRC 直到 unconnected=0。",
        )


class DanglingTrack(Rule):
    id = "CONN-002"
    category = "connectivity"
    severity = "warning"
    description = "No track may end in free space."

    def evaluate(self, ctx: RuleContext):
        entries = [e for e in ctx.drc if e.get("type") == "track_dangling"]
        if not entries:
            return
        details = [text for entry in entries for text in _item_texts(entry)]
        yield Finding(
            id=self.id,
            severity="warning",
            category=self.category,
            refs=_nets_from_texts(details),
            title=f"有 {len(entries)} 段走线悬空（端点未落在焊盘/过孔/其他走线上）",
            detail="悬空段通常是换层缺 via 或布线中断，会在实物上形成天线。",
            evidence=tuple(details[:8]),
            measurements={"count": len(entries)},
            fix="删除多余段，或在换层点补 via 后重跑 DRC。",
        )


class UnroutedLegs(Rule):
    id = "CONN-003"
    category = "connectivity"
    severity = "error"
    description = "The router must report every leg it could not complete."

    def evaluate(self, ctx: RuleContext):
        legs = [e for e in (ctx.stats.get("unrouted") or []) if isinstance(e, dict)]
        if not legs:
            return
        nets = tuple(dict.fromkeys(str(e.get("net", "")) for e in legs if e.get("net")))
        yield Finding(
            id=self.id,
            severity="error",
            category=self.category,
            refs=nets,
            title=f"布线器有 {len(legs)} 个 leg 未布通（不是 DRC 误报）",
            detail=(
                "这些 leg 在布线阶段就被放弃，KiCad 只会把它们显示为 unconnected；"
                "必须重试/拆线重布，不能把“已处理”当作“已连接”。"
            ),
            evidence=tuple(
                f"{e.get('net')} @ {e.get('from')} ({e.get('reason', 'no legal path')})"
                for e in legs[:10]
            ),
            measurements={"count": len(legs)},
            fix="调整网序/扩大逃逸搜索，或对阻挡网做有界 rip-up 后重试；仍失败则明确阻断。",
        )


register(UnconnectedNet())
register(DanglingTrack())
register(UnroutedLegs())
