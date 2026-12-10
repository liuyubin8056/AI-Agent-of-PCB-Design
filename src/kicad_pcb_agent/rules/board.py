"""Board-level geometric rules: keepouts and area budget."""

from __future__ import annotations

from typing import Any

from ..facts import segment_intersects_polygon
from .base import Finding, Rule, RuleContext, register


def _layer_hits(keep, layer: str) -> bool:
    if not keep.layers:
        return True
    return layer in keep.layers or "*.Cu" in keep.layers


class KeepoutViolation(Rule):
    id = "KEEP-001"
    category = "placement"
    severity = "error"
    description = "Tracks and vias must not enter a footprint keepout area."

    def evaluate(self, ctx: RuleContext):
        for keep in ctx.facts.keepouts:
            if keep.no_tracks:
                hits: dict[str, list[Any]] = {}
                for seg in ctx.facts.segments:
                    if not _layer_hits(keep, str(getattr(seg, "layer", ""))):
                        continue
                    start = (float(getattr(seg, "x1", 0.0)), float(getattr(seg, "y1", 0.0)))
                    end = (float(getattr(seg, "x2", 0.0)), float(getattr(seg, "y2", 0.0)))
                    if segment_intersects_polygon(start, end, keep.polygon):
                        hits.setdefault(str(getattr(seg, "net", "") or "(no net)"), []).append(seg)
                for net, segments in hits.items():
                    first = segments[0]
                    length = sum(float(getattr(s, "length", 0.0) or 0.0) for s in segments)
                    yield Finding(
                        id=self.id,
                        severity="error",
                        category=self.category,
                        title=f"网络 {net} 有 {len(segments)} 段走线穿过 {keep.ref} 的 keepout 区",
                        detail="keepout 内禁止走线；天线净空被破坏会直接恶化射频性能。",
                        refs=(keep.ref,),
                        evidence=(
                            f"net={net}",
                            f"segments={len(segments)} length={length:.2f}mm",
                            f"at=({float(getattr(first, 'x1', 0.0)):.2f},{float(getattr(first, 'y1', 0.0)):.2f})",
                            f"keepout_bbox={tuple(round(v, 2) for v in keep.bbox)}",
                        ),
                        measurements={
                            "net": net,
                            "segments": len(segments),
                            "length_mm": round(length, 3),
                            "keepout": keep.ref,
                        },
                        fix="重布该网络绕开 keepout（换层/绕行），并在布线网格中把 keepout 设为硬障碍。",
                    )
            if keep.no_vias:
                inside = [v for v in ctx.facts.vias if _point_in(v, keep.polygon)]
                for via in inside[:8]:
                    yield Finding(
                        id=self.id,
                        severity="error",
                        category=self.category,
                        title=f"过孔落在 {keep.ref} 的 keepout 区内",
                        refs=(keep.ref,),
                        evidence=(
                            f"net={getattr(via, 'net', '')}",
                            f"at=({float(getattr(via, 'x', 0.0)):.2f},{float(getattr(via, 'y', 0.0)):.2f})",
                        ),
                        measurements={"keepout": keep.ref},
                        fix="移走过孔或改为绕行换层。",
                    )


def _point_in(via, polygon) -> bool:
    from ..facts import point_in_polygon

    return point_in_polygon((float(getattr(via, "x", 0.0)), float(getattr(via, "y", 0.0))), polygon)


class BoardAreaBudget(Rule):
    id = "BOARD-001"
    category = "mechanical"
    severity = "warning"
    description = "Board outline must stay inside the contract area budget."

    def evaluate(self, ctx: RuleContext):
        spec = ctx.board_spec
        if spec is None:
            return
        budget = float(getattr(spec, "max_area_mm2", 0.0) or 0.0)
        area = ctx.facts.board_area_mm2
        if budget <= 0 or area <= budget * 1.02:
            return
        width, height = ctx.facts.board_width, ctx.facts.board_height
        yield Finding(
            id=self.id,
            severity="warning",
            category=self.category,
            title=f"板框 {width:.1f}×{height:.1f}mm（{area:.0f}mm²）超出契约预算 {budget:.0f}mm²",
            detail="板框应由功能块面积 + 布线/装配余量推导，而不是按行式排版结果外扩。",
            evidence=(f"area={area:.1f}mm2", f"budget={budget:.1f}mm2", f"ratio={area / budget:.2f}"),
            measurements={"area_mm2": round(area, 1), "budget_mm2": budget},
            fix="压缩功能块间距/改用约束图合法化，或明确提高 max_area_mm2 并记录理由。",
        )


register(KeepoutViolation())
register(BoardAreaBudget())
