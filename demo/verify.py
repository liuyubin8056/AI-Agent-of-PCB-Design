#!/usr/bin/env python
"""答辩前 10 秒自检：只读，不改任何文件。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases"
FAILS = []


def load(case: str, name: str) -> dict:
    path = CASES / case / name
    if not path.exists():
        FAILS.append(f"{case}/{name} 缺失")
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        FAILS.append(f"{case}/{name} 无法解析: {exc}")
        return {}


def check(ok: bool, label: str) -> str:
    if not ok:
        FAILS.append(label)
    return "PASS" if ok else "FAIL"


def image_ok(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 4096


def main() -> int:
    rows = []

    # CASE 01：必须能过
    pcb = load("01_divider", "10_pcb.json")
    audit = load("01_divider", "11_pcb_audit.json")
    drc = pcb.get("drc", {})
    summary = audit.get("summary", {})
    rows.append(("01 分压 DRC 0/0", check(drc.get("errors") == 0 and drc.get("unconnected") == 0, "01 DRC 不是 0/0")))
    rows.append(("01 审计 pass", check(summary.get("verdict") == "pass", "01 审计不是 pass")))
    rows.append(("01 板图存在", check(image_ok(CASES / "01_divider/pcb3d.png"), "01 pcb3d.png 缺失")))
    rows.append(("01 原理图存在", check(image_ok(CASES / "01_divider/schematic.png"), "01 schematic.png 缺失")))

    # CASE 02：必须被审查拦住
    pcb2 = load("02_esp32_gated", "10_pcb.json")
    audit2 = load("02_esp32_gated", "11_pcb_audit.json")
    drc2 = pcb2.get("drc", {})
    summary2 = audit2.get("summary", {})
    rows.append(("02 DRC 有错", check((drc2.get("errors") or 0) > 0, "02 未被 DRC 拦住")))
    rows.append(("02 未连接 >0", check((drc2.get("unconnected") or 0) > 0, "02 未连接数为 0")))
    rows.append(("02 审计 fail", check(summary2.get("verdict") == "fail", "02 审计不是 fail")))
    rows.append(("02 板图存在", check(image_ok(CASES / "02_esp32_gated/pcb3d.png"), "02 pcb3d.png 缺失")))

    # CASE 03：必须被建板前门禁拦住
    gate = load("03_bq_blocked", "09_pre_pcb_gate.json")
    rows.append(("03 门禁 blocked", check(gate.get("ok") is False, "03 gate 未拦截")))
    rows.append(("03 有原因", check(bool(gate.get("errors")), "03 gate 没有 errors 明细")))
    rows.append(("03 原理图存在", check(image_ok(CASES / "03_bq_blocked/schematic.png"), "03 schematic.png 缺失")))

    # 静态页面与文档
    rows.append(("index.html", check((ROOT / "index.html").exists(), "index.html 缺失")))
    rows.append(("RUNBOOK.md", check((ROOT / "RUNBOOK.md").exists(), "RUNBOOK.md 缺失")))

    width = max(len(name) for name, _ in rows)
    print(f"\n{'检查项'.ljust(width)}  结果")
    print("-" * (width + 8))
    for name, result in rows:
        print(f"{name.ljust(width)}  {result}")
    print()
    if FAILS:
        print("❌ 未通过：")
        for item in FAILS:
            print("  -", item)
        return 1
    print("✅ 演示材料自检通过（快照口径，不代表所有板均可用）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
