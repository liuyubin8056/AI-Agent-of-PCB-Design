"""Run a SPICE operating point with the ngspice shared library shipped by KiCad.

KiCad 9/10 does not expose a ``sim`` subcommand in ``kicad-cli``; its Simulator
GUI drives the bundled ``ngspice.dll``.  This module calls the same stable C API
headlessly, so the behavioural review uses the simulator that ships with the
EDA tool instead of a second, separately installed engine.

The wrapper is deliberately optional: when the DLL is absent, or a circuit uses
devices this tiny deck format does not support, callers fall back to the
built-in resistor-network solver and record that fact in the report.
"""

from __future__ import annotations

import ctypes
import os
import re
from pathlib import Path

__all__ = ["find_ngspice_dll", "available", "run_operating_point"]


def _candidates() -> list[Path]:
    env = os.environ.get("KICAD_NGSPICE_DLL")
    out: list[Path] = []
    if env:
        out.append(Path(env))
    # KiCad's Windows distribution keeps ngspice.dll next to kicad-cli.exe.
    roots = [
        os.environ.get("KICAD_BIN"),
        r"C:\Program Files\KiCad\10.0\bin",
        r"C:\Program Files\KiCad\9.0\bin",
    ]
    try:
        from .config import find_kicad_cli

        cli = find_kicad_cli()
        if cli is not None:
            roots.insert(0, str(cli.parent))
    except Exception:  # pragma: no cover - discovery must never break the check
        pass
    for root in roots:
        if root:
            out.append(Path(root) / "ngspice.dll")
    out.append(Path("/usr/lib/kicad/libngspice.so"))
    return out


def find_ngspice_dll() -> Path | None:
    for path in _candidates():
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def available() -> bool:
    return find_ngspice_dll() is not None


class _NgSpice:
    _CHAR = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
    _STAT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
    _EXIT = ctypes.CFUNCTYPE(
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p
    )
    _DATA = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
    _INIT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
    _BG = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)

    def __init__(self, dll: Path) -> None:
        self.lib = ctypes.CDLL(str(dll))
        self.lines: list[str] = []
        self._callbacks = [
            self._CHAR(self._send_char),
            self._STAT(self._send_stat),
            self._EXIT(lambda *_: 0),
            self._DATA(lambda *_: 0),
            self._INIT(lambda *_: 0),
            self._BG(lambda *_: 0),
        ]
        self.lib.ngSpice_Init.argtypes = [
            self._CHAR, self._STAT, self._EXIT, self._DATA, self._INIT, self._BG, ctypes.c_void_p
        ]
        self.lib.ngSpice_Init.restype = ctypes.c_int
        self.lib.ngSpice_Command.argtypes = [ctypes.c_char_p]
        self.lib.ngSpice_Command.restype = ctypes.c_int
        self.lib.ngSpice_Circ.argtypes = [ctypes.POINTER(ctypes.c_char_p)]
        self.lib.ngSpice_Circ.restype = ctypes.c_int
        if self.lib.ngSpice_Init(*self._callbacks, None) != 0:
            raise RuntimeError("ngSpice_Init failed")

    def _send_char(self, text: bytes, _ident: int, _user: int) -> int:
        if text:
            self.lines.append(text.decode("utf-8", "replace"))
        return 0

    def _send_stat(self, text: bytes, _ident: int, _user: int) -> int:
        return self._send_char(text, _ident, _user)

    def command(self, text: str) -> int:
        return int(self.lib.ngSpice_Command(text.encode("ascii", "replace")))

    def run(self, netlist: str) -> str:
        rows = [line.encode("ascii", "replace") for line in netlist.splitlines() if line.strip()]
        rows.append(b"")
        array = (ctypes.c_char_p * len(rows))(*rows)
        self.command("set ngbehavior=ps")
        if self.lib.ngSpice_Circ(array) != 0:
            raise RuntimeError("ngSpice_Circ rejected the deck")
        self.command("op")
        self.command("print all")
        # The shared library streams chunks prefixed with "stdout "/"stderr ",
        # not newline-delimited records; normalise before parsing.
        text = "".join(self.lines)
        return text.replace("stdout ", "\n").replace("stderr ", "\n")


_VALUE = re.compile(r"^\s*([A-Za-z0-9_+\-.]+)\s*=\s*([-+0-9.eE]+)\s*$")


def parse_print_all(text: str) -> dict[str, float]:
    """Extract node voltages from ``print all`` output (branches are skipped)."""
    nodes: dict[str, float] = {}
    for line in text.splitlines():
        line = re.sub(r"^(?:stdout|stderr)\s+", "", line.strip())
        match = _VALUE.match(line)
        if not match:
            continue
        name, raw = match.groups()
        if "#branch" in name or name.lower() in {"temper", "temp"}:
            continue
        try:
            nodes[name] = float(raw)
        except ValueError:
            continue
    return nodes


def run_operating_point(netlist: str) -> dict[str, float]:
    """Return node voltages from KiCad's bundled ngspice, or ``{}`` if unavailable."""
    dll = find_ngspice_dll()
    if dll is None:
        return {}
    engine = _NgSpice(dll)
    text = engine.run(netlist)
    nodes = parse_print_all(text)
    if not nodes:
        raise RuntimeError("ngspice produced no node voltages")
    return nodes
