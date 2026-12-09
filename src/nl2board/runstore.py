"""Run directory handling and the machine-readable manifest."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path


def slugify(text: str, limit: int = 32) -> str:
    text = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text.strip()).strip("-")
    return text[:limit] or "design"


def new_run_id(prompt: str, base: Path) -> str:
    """Reserve a run id atomically.

    Concurrent jobs can start in the same second; ``exists()`` followed by a
    later directory creation would let two runs pick the same id and overwrite
    each other.  Creating the directory here is the reservation.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    slug = slugify(prompt)
    index = 1
    while True:
        suffix = "" if index == 1 else f"-{index}"
        candidate = f"{stamp}-{slug}{suffix}"
        path = Path(base) / candidate
        try:
            path.mkdir(parents=True)
        except FileExistsError:
            index += 1
            continue
        return candidate


@dataclass
class RunStore:
    root: Path
    run_id: str
    manifest: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.dir = Path(self.root) / self.run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.manifest.setdefault("run_id", self.run_id)
        self.manifest.setdefault("created", time.strftime("%Y-%m-%dT%H:%M:%S"))

    def path(self, name: str) -> Path:
        return self.dir / name

    def save_json(self, name: str, data) -> Path:
        path = self.path(name)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def load_json(self, name: str, default=None):
        path = self.path(name)
        if not path.is_file():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def save_text(self, name: str, text: str) -> Path:
        path = self.path(name)
        path.write_text(text, encoding="utf-8")
        return path

    def record(self, **values) -> None:
        self.manifest.update(values)

    def finish(self, status: str) -> Path:
        self.manifest["status"] = status
        self.manifest["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.manifest["dir"] = str(self.dir)
        self.manifest["files"] = sorted(
            p.name for p in self.dir.iterdir() if p.is_file()
        )
        self.save_json("manifest.json", self.manifest)
        return self.dir / "manifest.json"

    def write_preview(self, html: str) -> Path:
        return self.save_text("preview.html", html)
