"""Command line entry point: ``python -m kicad_pcb_agent.cli``."""

from __future__ import annotations

import argparse
import json
import platform
import sys
import tempfile
from pathlib import Path

from .config import RUNS_DIR, find_kicad_cli, find_kicad_libs, llm_config, llm_key_source
from .pipeline import Options, PipelineError, emit_only, run


def _ok(flag: bool) -> str:
    return "[ok]  " if flag else "[FAIL]"


def cmd_doctor(args: argparse.Namespace) -> int:
    print("kicad-pcb-agent doctor")
    failures = 0

    version = platform.python_version()
    py_ok = tuple(int(x) for x in version.split(".")[:2]) >= (3, 10)
    print(f"{_ok(py_ok)} python {version}")
    failures += 0 if py_ok else 1

    cli = find_kicad_cli()
    print(f"{_ok(bool(cli))} kicad-cli: {cli or 'not found (set KICAD_CLI)'}")
    if cli:
        from .render import KicadTools

        try:
            print(f"       version: {KicadTools(cli).version()}")
        except Exception as exc:
            print(f"       version check failed: {exc}")
    else:
        failures += 1

    libdir = find_kicad_libs()
    if libdir:
        from .kicadlib import SymbolLibrary

        count = SymbolLibrary(libdir).count
        print(f"[ok]   symbols: {libdir} ({count} symbols)")
        if count < 1000:
            print("       warning: suspiciously few symbols")
    else:
        print("[FAIL] symbols: directory not found")
        failures += 1

    try:
        import pymupdf  # noqa: F401

        print("[ok]   pymupdf (PDF -> PNG for visual review)")
    except ImportError:
        try:
            import fitz  # noqa: F401

            print("[ok]   PyMuPDF as fitz (PDF -> PNG)")
        except ImportError:
            print("[FAIL] pymupdf missing: python -m pip install pymupdf")
            failures += 1

    cfg = llm_config()
    if cfg["api_key"]:
        masked = cfg["api_key"][:4] + "..." + cfg["api_key"][-4:]
        print(f"[ok]   llm: {cfg['base_url']} model={cfg['model']} key={masked} ({llm_key_source()})")
    else:
        print("[FAIL] llm: no API key in .env (copy .env.example to .env and fill LLM_API_KEY)")
        failures += 1

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.NamedTemporaryFile(dir=RUNS_DIR, suffix=".tmp", delete=True):
            pass
        print(f"[ok]   runs dir writable: {RUNS_DIR}")
    except OSError as exc:
        print(f"[FAIL] runs dir not writable: {exc}")
        failures += 1

    print()
    print("doctor:", "all good" if failures == 0 else f"{failures} problem(s) found")
    return 0 if failures == 0 else 1


def cmd_run(args: argparse.Namespace) -> int:
    options = Options(
        mode=args.mode,
        review=not args.no_review,
        plan=not args.no_plan,
        max_repairs=args.max_repairs,
        fresh=args.fresh,
        model=args.model,
        backend=args.backend,
        analyzer=not args.no_analyzer,
        strict_analyzer=args.strict_analyzer,
        layout=args.layout,
        pcb=args.pcb,
    )
    try:
        report = run(args.prompt, options)
    except PipelineError as exc:
        print(f"\nFAILED: {exc}", file=sys.stderr)
        return 2
    print()
    print(f"status : {report['status']}")
    print(f"design : {report['spec']['title']}")
    print(f"preview: {report['preview']}")
    print(f"index  : {report['index']}")
    print(f"dir    : {report['store']}")
    return {"pass": 0, "warning": 1, "incomplete": 2}.get(report["status"], 3)


def cmd_emit(args: argparse.Namespace) -> int:
    design = Path(args.design)
    if not design.is_file():
        print(f"no such file: {design}", file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else design.parent / "manual_emit"
    path = emit_only(design, out)
    print(f"wrote {path}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    rows = []
    for manifest in sorted(RUNS_DIR.glob("*/manifest.json")):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        rows.append((data.get("created", ""), data.get("status", "?"), data.get("run_id", manifest.parent.name)))
    if not rows:
        print("no runs yet")
        return 0
    for created, status, run_id in sorted(rows, reverse=True):
        print(f"{created}  {status:<4}  {run_id}")
    return 0


def cmd_pcb(args: argparse.Namespace) -> int:
    import json
    from pathlib import Path as _Path

    from .config import find_kicad_libs
    from .kicadlib import SymbolLibrary
    from .pcb import build_pcb
    from .schema import Design

    design = Design.from_dict(
        json.loads(_Path(args.design).read_text(encoding="utf-8"))
    )
    libs = SymbolLibrary(find_kicad_libs())
    out = _Path(args.out)
    result = build_pcb(design, libs, out)
    drc = result.get("drc") or {}
    print(f"board      : {result.get('board')}")
    print(f"footprints : {result.get('footprints')}  nets: {result.get('nets')}")
    print(f"tracks     : {(result.get('stats') or {}).get('tracks')}")
    print(f"drc        : violations={drc.get('violations')} errors={drc.get('errors')} unconnected={drc.get('unconnected')}")
    print(f"preview    : {result.get('preview')}")
    return 0 if result.get("built") else 2


def cmd_pcbcalc(args: argparse.Namespace) -> int:
    import json

    from . import pcbcalc

    payload: dict = {}
    if args.current:
        payload["trace_width"] = pcbcalc.trace_width(
            args.current,
            temp_rise_c=args.temp_rise,
            copper_oz=args.copper_oz,
            internal=args.internal,
        ).to_dict()
    if args.impedance:
        payload["single_ended"] = pcbcalc.width_for_impedance(
            args.impedance,
            args.height_mil,
            er=args.er,
            trace_type=args.trace_type,
        )
    if args.diff:
        payload["differential"] = pcbcalc.width_for_differential(
            args.diff,
            args.height_mil,
            args.gap_mil,
            er=args.er,
        )
    if args.stackup:
        payload["stackup"] = pcbcalc.stackup_report(
            layers=args.layers,
            copper_oz=args.copper_oz,
            er=args.er,
            height_mil=args.height_mil,
            target_se_ohm=args.impedance or 50.0,
            target_diff_ohm=args.diff or 100.0,
            spacing_mil=args.gap_mil,
        )
    if args.rules or not payload:
        print(pcbcalc.rules_markdown())
        return 0
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_web(args: argparse.Namespace) -> int:
    import threading
    import webbrowser

    from .webapp import serve

    httpd = serve(args.host, args.port)
    url = f"http://{args.host}:{args.port}"
    print(f"KiCad-PCB-Agent web: {url}")
    print("按 Ctrl+C 停止")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kicad-pcb-agent",
        description="自然语言 -> 电路 IR -> KiCad 原理图（带两轮独立审查）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="检查本机环境")
    doctor.set_defaults(func=cmd_doctor)

    run_p = sub.add_parser("run", help="从自然语言生成原理图")
    run_p.add_argument("prompt", help="自然语言描述，例如：5V 点亮一个红色 LED")
    run_p.add_argument("--mode", choices=["block", "free"], default="block",
                       help="block=带积木提示，free=纯模型生成（消融实验）")
    run_p.add_argument("--no-review", action="store_true", help="跳过两轮子智能体审批")
    run_p.add_argument("--no-plan", action="store_true", help="跳过 plan 阶段（先计划、再审计划）")
    run_p.add_argument("--no-analyzer", action="store_true", help="跳过 kicad-happy 独立分析")
    run_p.add_argument("--pcb", action="store_true", help="同时生成 PCB（封装/布局/布线/DRC）")
    run_p.add_argument(
        "--layout", choices=["auto", "classic", "elk"], default="auto",
        help="布局引擎：auto 两种都画按几何评分取优（默认）",
    )
    run_p.add_argument(
        "--strict-analyzer",
        action="store_true",
        help="把分析器的短路/单脚网/无源驱动升级为 error 并参与判定",
    )
    run_p.add_argument(
        "--backend",
        choices=("auto", "mcp", "cli"),
        default="auto",
        help="ERC/渲染后端：auto 优先 KiCAD-MCP-Server，cli 只用 kicad-cli",
    )
    run_p.add_argument("--max-repairs", type=int, default=2, help="最多修复轮数")
    run_p.add_argument("--fresh", action="store_true", help="忽略 LLM 缓存")
    run_p.add_argument("--model", default=None, help="覆盖模型名")
    run_p.set_defaults(func=cmd_run)

    emit_p = sub.add_parser("emit", help="只把已有设计 JSON 发射成原理图")
    emit_p.add_argument("design", help="设计 JSON（含 spec 与 ir）")
    emit_p.add_argument("--out", default=None, help="输出目录")
    emit_p.set_defaults(func=cmd_emit)

    pcb_p = sub.add_parser("pcb", help="从设计 JSON 生成 PCB（封装/布局/布线/DRC）")
    pcb_p.add_argument("--design", required=True, help="设计 JSON（spec+ir）")
    pcb_p.add_argument("--out", default="runs/_pcb", help="输出目录")
    pcb_p.set_defaults(func=cmd_pcb)

    list_p = sub.add_parser("list", help="列出历史运行")
    list_p.set_defaults(func=cmd_list)

    web_p = sub.add_parser("web", help="启动本地网页应用（输入自然语言画电路）")
    web_p.add_argument("--host", default="127.0.0.1")
    web_p.add_argument("--port", type=int, default=8765)
    web_p.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    web_p.set_defaults(func=cmd_web)

    calc = sub.add_parser("pcbcalc", help="PCB 设计规则计算器（线宽/阻抗/差分/叠层）")
    calc.add_argument("--current", type=float, default=0.0, help="电流 A")
    calc.add_argument("--temp-rise", type=float, default=10.0, help="允许温升 ℃")
    calc.add_argument("--copper-oz", type=float, default=1.0, help="铜厚 oz/ft²")
    calc.add_argument("--internal", action="store_true", help="内层走线")
    calc.add_argument("--impedance", type=float, default=0.0, help="目标单端阻抗 Ω")
    calc.add_argument("--diff", type=float, default=0.0, help="目标差分阻抗 Ω")
    calc.add_argument("--gap-mil", type=float, default=6.0, help="差分间距 mil")
    calc.add_argument("--height-mil", type=float, default=6.0, help="介质厚度 mil")
    calc.add_argument("--er", type=float, default=4.2, help="相对介电常数")
    calc.add_argument("--layers", type=int, default=2, help="层数")
    calc.add_argument(
        "--trace-type", choices=("microstrip", "stripline"), default="microstrip"
    )
    calc.add_argument("--stackup", action="store_true", help="输出叠层/阻抗汇总")
    calc.add_argument("--rules", action="store_true", help="只打印设计规则清单")
    calc.set_defaults(func=cmd_pcbcalc)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
