"""Pin-name / pad-number mapping rules.

These replace the former ``A104``/``A107`` checks, which compared a symbol pin
*name* against a footprint pad *number* and counted duplicate thermal pads as
extra electrical pads.  The fact layer now resolves both directions first, so
the rules below only talk about gaps that are actually real.
"""

from __future__ import annotations

from .base import Finding, Rule, RuleContext, register


def _fmt_numbers(numbers: tuple[str, ...], limit: int = 12) -> str:
    shown = list(numbers)[:limit]
    suffix = " …" if len(numbers) > limit else ""
    return ", ".join(shown) + suffix


class MissingPadNumber(Rule):
    id = "PAD-MAP-001"
    category = "connectivity"
    severity = "error"
    description = "Every symbol pin number must exist as a footprint pad."

    def evaluate(self, ctx: RuleContext):
        for ref, missing in ctx.facts.missing_pin_numbers.items():
            comp = ctx.facts.components.get(ref)
            if comp is None or not comp.pins:
                continue
            pads = _fmt_numbers(tuple(sorted({p.number for p in comp.pads if p.number})))
            yield Finding(
                id=self.id,
                severity="error",
                category=self.category,
                title=f"{ref} 的符号引脚 {_fmt_numbers(missing)} 在封装「{comp.footprint}」中没有对应焊盘",
                detail="引脚编号必须与封装焊盘编号一一对应；仅引脚数量相同不代表封装正确。",
                refs=(ref,),
                evidence=(
                    f"symbol pins={_fmt_numbers(tuple(p.number for p in comp.pins if p.number))}",
                    f"footprint pads={pads or '(none)'}",
                    f"missing={_fmt_numbers(missing)}",
                ),
                measurements={"missing": list(missing), "footprint": comp.footprint},
                fix="换成数据手册封装名对应的 footprint，或修正符号引脚编号后重建网表。",
            )


class OrphanPadNumber(Rule):
    id = "PAD-MAP-002"
    category = "manufacturing"
    severity = "warning"
    description = "Numbered pads without a symbol pin should be explained."

    def evaluate(self, ctx: RuleContext):
        for ref, extra in ctx.facts.orphan_pad_numbers.items():
            comp = ctx.facts.components.get(ref)
            if comp is None or not comp.pins:
                continue
            pads = [p for p in comp.pads if p.number in extra]
            all_floating = all(not p.net for p in pads)
            mechanical_like = all((not p.number[:1].isdigit()) or p.kind == "np_thru_hole" for p in pads)
            severity = "info" if all_floating and mechanical_like else "warning"
            yield Finding(
                id=self.id,
                severity=severity,
                category=self.category,
                title=f"{ref} 封装「{comp.footprint}」有 {len(extra)} 个焊盘在符号中没有引脚：{_fmt_numbers(extra)}",
                detail="屏蔽/固定/散热焊盘可以存在，但必须有明确归属（接 GND 或标 no_connect）。",
                refs=(ref,),
                evidence=(
                    f"orphan={_fmt_numbers(extra)}",
                    f"all_floating={all_floating}",
                    f"kinds={sorted({p.kind for p in pads})}",
                ),
                measurements={"orphan": list(extra)},
                fix="为机械/屏蔽焊盘指定网络或 no_connect；若为误选封装则更换 footprint。",
            )


class DuplicatePadPartial(Rule):
    id = "PAD-MAP-003"
    category = "connectivity"
    severity = "error"
    description = "Duplicate pad numbers (thermal/stacked) must share one net."

    def evaluate(self, ctx: RuleContext):
        for ref, duplicates in ctx.facts.duplicate_pad_numbers.items():
            comp = ctx.facts.components.get(ref)
            if comp is None:
                continue
            for number, count in duplicates.items():
                pads = ctx.facts.pads_of(ref, number)
                nets = {p.net for p in pads}
                if len(nets) <= 1 and "" not in nets:
                    continue  # all pads share one net -> intentional thermal pad
                all_floating = len(nets) == 1 and "" in nets
                severity = "info" if all_floating else "error"
                named = sorted(n for n in nets if n)
                if all_floating:
                    title = f"{ref}:{number} 有 {count} 个同号焊盘，全部未分配网络"
                else:
                    title = f"{ref}:{number} 有 {count} 个同号焊盘，网络不一致（{named}）"
                yield Finding(
                    id=self.id,
                    severity=severity,
                    category=self.category,
                    title=title,
                    detail="同号焊盘在电气上并联；任何一个未分配网络都会留下悬空铜皮。",
                    refs=(ref,),
                    evidence=(
                        f"count={count}",
                        f"nets={sorted(nets)}",
                        f"positions={[(round(p.x, 2), round(p.y, 2)) for p in pads[:6]]}",
                    ),
                    measurements={"pad": number, "count": count, "nets": sorted(nets)},
                    fix="把所有同号焊盘并入同一网络（热焊盘通常接 GND），或删除多余焊盘。",
                )


register(MissingPadNumber())
register(OrphanPadNumber())
register(DuplicatePadPartial())
