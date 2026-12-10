"""Runtime configuration: paths, .env loading and environment lookups."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent.parent
KNOWLEDGE_DIR = PACKAGE_DIR / "knowledge"
RUNS_DIR = PROJECT_ROOT / "runs"
CACHE_DIR = PROJECT_ROOT / ".cache"

_DOTENV_CACHE: dict[str, str] | None = None


def _parse_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def dotenv_values() -> dict[str, str]:
    """Values from ``.env`` in the project root (then ``$CWD/.env``).

    The file deliberately takes precedence over the process environment: the
    project should be configured through ``.env`` rather than machine-wide
    variables.
    """
    global _DOTENV_CACHE
    if _DOTENV_CACHE is None:
        merged: dict[str, str] = {}
        for candidate in (Path.cwd() / ".env", PROJECT_ROOT / ".env"):
            if candidate.is_file():
                merged.update(_parse_dotenv(candidate))
        _DOTENV_CACHE = merged
    return _DOTENV_CACHE


def reload_dotenv() -> None:
    global _DOTENV_CACHE
    _DOTENV_CACHE = None


def _setting(*names: str) -> str | None:
    """Look up ``.env`` first, then the real environment."""
    env = dotenv_values()
    for name in names:
        value = env.get(name)
        if value:
            return value.strip()
    for name in names:
        value = os.environ.get(name)
        if value:
            return value.strip()
    return None


def _first_env(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value.strip()
    return None


def functional_advisory() -> bool:
    """Opt-in downgrade for heuristic checks on non-linear/complex topologies.

    Strict by default: a functional failure blocks.  Set
    ``KICAD_PCB_AGENT_FUNCTIONAL_ADVISORY=1`` (or ``KICAD_PCB_AGENT_FUNCTIONAL_MODE=advisory``)
    to turn those failures into warnings for switching supplies, diode/transistor
    clamps, op-amp/comparator circuits and similar topologies where the internal
    DC model is only an approximation.  DRC/keepout/short checks stay strict.
    """
    value = _setting("KICAD_PCB_AGENT_FUNCTIONAL_ADVISORY", "KICAD_PCB_AGENT_FUNCTIONAL_MODE")
    return bool(value) and value.strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
        "advisory",
        "warn",
        "warning",
    }


def find_kicad_cli() -> Path | None:
    """Locate kicad-cli without insisting it is on PATH."""
    env = _setting("KICAD_CLI")
    if env and Path(env).exists():
        return Path(env)
    for candidate in (
        Path(r"F:\KiCard\bin\kicad-cli.exe"),
        Path(r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"),
        Path(r"C:\Program Files\KiCad\9.0\bin\kicad-cli.exe"),
        Path(r"C:\Program Files\KiCad\8.0\bin\kicad-cli.exe"),
    ):
        if candidate.exists():
            return candidate
    found = shutil.which("kicad-cli")
    return Path(found) if found else None


def find_kicad_libs() -> Path | None:
    """Locate the stock symbol library directory (``*.kicad_sym``)."""
    env = _setting("KICAD_SYMBOL_DIR")
    if env and Path(env).is_dir():
        return Path(env)
    cli = find_kicad_cli()
    if cli is not None:
        candidate = cli.parent.parent / "share" / "kicad" / "symbols"
        if candidate.is_dir():
            return candidate
    for base in (
        r"F:\KiCard",
        r"C:\Program Files\KiCad\10.0",
        r"C:\Program Files\KiCad\9.0",
        "/usr/share/kicad",
        "/usr/local/share/kicad",
    ):
        candidate = Path(base) / "share" / "kicad" / "symbols"
        if candidate.is_dir():
            return candidate
    return None


def find_kicad_footprints() -> Path | None:
    """Locate the stock footprint tree (``*.pretty`` libraries).

    Honours ``KICAD_FOOTPRINT_DIR`` first, then derives the path from the
    detected ``kicad-cli``/symbol tree, so a normal KiCad install needs no
    extra configuration.
    """
    env = _setting("KICAD_FOOTPRINT_DIR")
    if env and Path(env).is_dir():
        return Path(env)
    cli = find_kicad_cli()
    if cli is not None:
        candidate = cli.parent.parent / "share" / "kicad" / "footprints"
        if candidate.is_dir():
            return candidate
    libs = find_kicad_libs()
    if libs is not None:
        candidate = libs.parent / "footprints"
        if candidate.is_dir():
            return candidate
    return None


def llm_config() -> dict[str, str]:
    """Read LLM credentials from ``.env`` only.

    The process environment is intentionally *not* consulted for the API key:
    this project is configured through ``.env`` so machine-wide variables can
    never leak in silently.
    """
    env = dotenv_values()
    key = next(
        (env[n] for n in ("LLM_API_KEY", "DEEPSEEK_API", "DEEPSEEK_API_KEY", "OPENAI_API_KEY") if env.get(n)),
        "",
    )
    base = next(
        (env[n] for n in ("LLM_BASE_URL", "DEEPSEEK_BASE_URL", "OPENAI_BASE_URL") if env.get(n)),
        "https://api.deepseek.com",
    )
    model = next(
        (env[n] for n in ("LLM_MODEL", "KICAD_PCB_AGENT_MODEL", "DEEPSEEK_MODEL") if env.get(n)),
        "deepseek-flash",
    )
    return {"api_key": key, "base_url": base.rstrip("/"), "model": model}


def llm_key_source() -> str:
    """Human readable hint about where the API key came from."""
    env = dotenv_values()
    for name in ("LLM_API_KEY", "DEEPSEEK_API", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        if env.get(name):
            return f".env:{name}"
    return "missing (.env)"
