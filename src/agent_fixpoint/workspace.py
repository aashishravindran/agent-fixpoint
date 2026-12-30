"""The working copy: ``.agent-fixpoint/``. Originals change only in ``push``."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import shutil
import time
from pathlib import Path

from agent_fixpoint.setups import Setup

START, END = "<!-- agent-fixpoint:start -->", "<!-- agent-fixpoint:end -->"
BLOCK = re.compile(rf"\n*{re.escape(START)}.*?{re.escape(END)}\n?", re.DOTALL)


def _digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def with_block(text: str, rules: str) -> str:
    """``text`` with our one marked block replaced, added, or (if ``rules`` is empty) removed."""
    rest = BLOCK.sub("\n", text).rstrip("\n")
    if not rules:
        return rest + "\n" if rest else ""
    return (rest + "\n\n" if rest else "") + f"{START}\n{rules}{END}\n"


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root, self.dir = root, root / ".agent-fixpoint"
        self.manifest = self.dir / "manifest.json"

    def pull(self, setup: Setup) -> list[Path]:
        files = self.dir / "files"
        if files.exists():
            shutil.rmtree(files)
        self.dir.mkdir(exist_ok=True)
        (self.dir / ".gitignore").write_text("*\n")
        for rel in setup.files:
            copy = files / rel
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_text((self.root / rel).read_text() if (self.root / rel).exists() else "")
        self.manifest.write_text(json.dumps({
            "kind": setup.kind, "files": {str(r): _digest(self.root / r) for r in setup.files}}, indent=2))
        return setup.files

    def load(self) -> dict:
        if not self.manifest.exists():
            raise ValueError("nothing pulled yet; run `agent-fixpoint pull` first")
        return json.loads(self.manifest.read_text())

    def copy_of(self, rel: str) -> Path:
        return self.dir / "files" / rel

    def edited(self) -> list[str]:
        """Pulled files whose working copy differs from the project's."""
        def text(p: Path) -> str:
            return p.read_text() if p.exists() else ""
        return [r for r in self.load()["files"] if text(self.copy_of(r)) != text(self.root / r)]

    def diff(self) -> str:
        out = []
        for rel in self.edited():
            old = (self.root / rel).read_text() if (self.root / rel).exists() else ""
            out += difflib.unified_diff(old.splitlines(True), self.copy_of(rel).read_text().splitlines(True),
                                        f"now/{rel}", f"suggested/{rel}")
        return "".join(out)

    def push(self) -> tuple[list[str], Path | None]:
        """Copy edited files back, after backing up. Nothing is written if any original has moved on."""
        data, edited = self.load(), self.edited()
        moved = [r for r in edited if _digest(self.root / r) != data["files"][r]]
        if moved:
            raise ValueError(f"changed since you pulled: {', '.join(moved)}. Run `pull` and `suggest` again")
        links = [r for r in edited if (self.root / r).is_symlink()]
        if links:
            raise ValueError(f"these are links to other files, so edit them by hand: {', '.join(links)}")
        backup = self.dir / "backups" / time.strftime("%Y%m%d-%H%M%S") if edited else None
        for rel in edited:
            target = self.root / rel
            if target.exists():
                (backup / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup / rel)
        for rel in edited:
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(self.copy_of(rel).read_text())
            data["files"][rel] = _digest(self.root / rel)
        self.manifest.write_text(json.dumps(data, indent=2))
        return edited, backup if backup and backup.exists() else None
