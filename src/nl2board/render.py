"""KiCad CLI wrapper: ERC, exports and PDF rasterisation.

Every subprocess redirects stdout/stderr to files.  The DSH sandbox forbids
creating pipes, so ``capture_output=True`` fails with WinError 5.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import find_kicad_cli


class KicadError(RuntimeError):
    pass


@dataclass
class ToolResult:
    args: list[str]
    returncode: int
    log: Path


class KicadTools:
    def __init__(self, cli: Path | None = None, mcp=None):
        self.mcp = mcp
        found = Path(cli) if cli else find_kicad_cli()
        self.cli = found if (found and Path(found).exists()) else None
        if self.cli is None and self.mcp is None:
            raise KicadError("neither kicad-cli nor KiCAD-MCP-Server is available")
        self.log_path = Path("kicad-cli.log")

    def backend(self) -> str:
        if self.mcp is not None and self.cli is not None:
            return "mcp+kicad-cli"
        return "mcp" if self.mcp is not None else "kicad-cli"

    def _run(self, args: list[str], cwd: Path, log_path: Path | None = None) -> ToolResult:
        log_path = Path(log_path) if log_path else cwd / "kicad-cli.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log:
            log.write(f"\n$ kicad-cli {' '.join(args)}\n")
            log.flush()
            proc = subprocess.run(
                [str(self.cli), *args],
                cwd=str(cwd),
                stdout=log,
                stderr=log,
                stdin=subprocess.DEVNULL,
            )
        return ToolResult(args=args, returncode=proc.returncode, log=log_path)

    # ------------------------------------------------------------------- checks
    def erc(self, schematic: Path, out_json: Path, log: Path | None = None) -> list[dict]:
        schematic = Path(schematic)
        if self.mcp is not None:
            try:
                count, text = self.mcp.erc(schematic)
            except Exception as exc:  # MCPError or transport issue
                count, text = -1, f"mcp erc failed: {exc}"
            if count == 0:
                Path(out_json).write_text(
                    json.dumps({"source": "mcp", "sheets": [{"violations": []}]}),
                    encoding="utf-8",
                )
                return []
            if count > 0 and self.cli is None:
                Path(out_json).write_text(
                    json.dumps({"source": "mcp", "text": text}), encoding="utf-8"
                )
                return [{"type": "mcp_erc", "severity": "error", "description": text}]
            if count > 0:
                return self._erc_cli(schematic, out_json, log)
        if self.cli is None:
            raise KicadError("ERC needs kicad-cli or a working KiCAD-MCP-Server")
        return self._erc_cli(schematic, out_json, log)

    def _erc_cli(self, schematic: Path, out_json: Path, log: Path | None = None) -> list[dict]:
        result = self._run(
            [
                "sch",
                "erc",
                "--format",
                "json",
                "--exit-code-violations",
                "-o",
                str(out_json),
                schematic.name,
            ],
            cwd=schematic.parent,
            log_path=log,
        )
        violations: list[dict] = []
        if out_json.exists():
            try:
                data = json.loads(out_json.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                data = {}
            for sheet in data.get("sheets", []):
                violations.extend(sheet.get("violations", []) or [])
        if result.returncode not in (0, 5):  # 5 = violations found
            raise KicadError(
                f"ERC failed with {result.returncode}; see {result.log}"
            )
        return violations

    # ------------------------------------------------------------------ exports
    @staticmethod
    def _clear_output(path: Path) -> None:
        """Remove a stale artefact so kicad-cli can write a fresh one.

        A previous run (or the sandbox's copy step) can leave the target
        read-only; kicad-cli then aborts with "Cannot copy permissions" and
        exit code 2, which used to look like a netlist mismatch.
        """
        path = Path(path)
        if path.is_dir():
            return
        try:
            if path.exists():
                path.chmod(0o666)
                path.unlink()
        except OSError:
            return

    def export_pdf(self, schematic: Path, out_pdf: Path) -> Path:
        self._clear_output(out_pdf)
        schematic = Path(schematic)
        result = self._run(
            ["sch", "export", "pdf", "-o", out_pdf.name, schematic.name],
            cwd=schematic.parent,
            log_path=schematic.parent / "kicad-cli.log",
        )
        if result.returncode != 0 or not out_pdf.exists():
            raise KicadError(f"PDF export failed ({result.returncode})")
        return out_pdf

    def export_svg(self, schematic: Path, out_dir: Path) -> Path:
        schematic = Path(schematic)
        result = self._run(
            ["sch", "export", "svg", "-o", out_dir.name, schematic.name],
            cwd=schematic.parent,
            log_path=schematic.parent / "kicad-cli.log",
        )
        svgs = sorted(out_dir.glob("*.svg")) if out_dir.exists() else []
        if result.returncode != 0 or not svgs:
            raise KicadError(f"SVG export failed ({result.returncode})")
        return svgs[0]

    def export_netlist(self, schematic: Path, out_net: Path) -> Path:
        self._clear_output(out_net)
        schematic = Path(schematic)
        result = self._run(
            ["sch", "export", "netlist", "--format", "kicadsexpr", "-o", out_net.name, schematic.name],
            cwd=schematic.parent,
            log_path=schematic.parent / "kicad-cli.log",
        )
        if result.returncode != 0 or not out_net.exists():
            raise KicadError(f"netlist export failed ({result.returncode})")
        return out_net

    def export_bom(self, schematic: Path, out_csv: Path) -> Path:
        self._clear_output(out_csv)
        schematic = Path(schematic)
        result = self._run(
            [
                "sch",
                "export",
                "bom",
                "--fields",
                "Reference,Value,Footprint,${QUANTITY}",
                "--labels",
                "Ref,Value,Footprint,Qty",
                "-o",
                out_csv.name,
                schematic.name,
            ],
            cwd=schematic.parent,
            log_path=schematic.parent / "kicad-cli.log",
        )
        if result.returncode != 0 or not out_csv.exists():
            raise KicadError(f"BOM export failed ({result.returncode})")
        return out_csv

    def version(self) -> str:
        # The sandbox blocks writes outside the workspace, so the temp log lives
        # next to the process working directory instead of %TEMP%.
        log = Path.cwd() / ".kicad-version.log"
        try:
            with log.open("w", encoding="utf-8") as handle:
                subprocess.run(
                    [str(self.cli), "--version"],
                    stdout=handle,
                    stderr=handle,
                    stdin=subprocess.DEVNULL,
                )
            text = log.read_text(encoding="utf-8", errors="replace").strip()
        finally:
            log.unlink(missing_ok=True)
        # kicad-cli may prefix the output with registry warnings on stderr
        # (the sandbox blocks HKCU writes), so pick the version-looking line.
        for line in text.splitlines():
            stripped = line.strip()
            if re.fullmatch(r"\d+\.\d+(\.\d+)?", stripped):
                return stripped
        return text.splitlines()[-1].strip() if text else "unknown"


    def render_png(self, schematic: Path, png_path: Path, dpi: int = 220) -> Path:
        """Schematic screenshot: prefer the MCP renderer, fall back to PDF."""
        if self.mcp is not None:
            try:
                shot = self.mcp.view_png(schematic, png_path, width=2000, height=1400)
                if shot is not None:
                    return shot
            except Exception:
                pass
        if self.cli is None:
            raise KicadError("no renderer available")
        pdf = Path(png_path).with_suffix(".pdf")
        self.export_pdf(schematic, pdf)
        return pdf_to_png(pdf, png_path, dpi=dpi)


def pdf_to_png(pdf_path: Path, png_path: Path, dpi: int = 220) -> Path:
    try:
        import pymupdf
    except ImportError:  # older installs
        import fitz as pymupdf  # type: ignore
    document = pymupdf.open(str(pdf_path))
    pixmap = document[0].get_pixmap(dpi=dpi)
    pixmap.save(str(png_path))
    document.close()
    return png_path


def find_pdf_renderer() -> str | None:
    for name in ("pdftoppm", "magick", "gswin64c"):
        if shutil.which(name):
            return name
    return None
