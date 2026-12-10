#!/usr/bin/env python
"""打印一个演示用例的摘要，供答辩现场投屏。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    case = sys.argv[1] if len(sys.argv) > 1 else "01_divider"
    base = ROOT / "cases" / case
    if not base.exists():
        print(f"没有这个用例: {case}")
        return 2

    print(f"\n=== {case} ===")
    for name in ("09_pre_pcb_gate.json", "10_pcb.json", "11_pcb_audit.json"):
        path = base / name
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if name == "09_pre_pcb_gate.json":
            print(f"pre-PCB gate : ok={data.get('ok')} errors={len(data.get('errors', []))}")
            for err in data.get("errors", [])[:3]:
                print(f"  - {err.get('code')}: {err.get('message', '')[:90]}")
        elif name == "10_pcb.json":
            drc = data.get("drc", {})
            stats = data.get("stats", {})
            print(
                f"PCB          : {stats.get('board_mm')} mm, "
                f"drc errors={drc.get('errors')} unconnected={drc.get('unconnected')}, "
                f"unrouted={stats.get('unrouted_legs')}"
            )
        else:
            summary = data.get("summary", {})
            print(f"audit        : {summary.get('score')}/100 {summary.get('verdict')}")
            print(f"headline     : {summary.get('headline', '')}")
            for finding in data.get("findings", []):
                if finding.get("severity") in ("error", "blocking"):
                    print(f"  - {finding.get('code')}: {finding.get('message', '')[:100]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
