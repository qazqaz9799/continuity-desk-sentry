"""Parse a Markdown screenplay into scenes."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = ROOT / "data" / "scripts"


@dataclass
class Scene:
    number: int
    heading: str
    text: str  # heading + body


@dataclass
class Script:
    script_id: str
    title: str
    scenes: list[Scene]

    @property
    def full_text(self) -> str:
        return f"# {self.title}\n\n" + "\n\n".join(s.text for s in self.scenes)

    def scene(self, number: int) -> Scene | None:
        for s in self.scenes:
            if s.number == number:
                return s
        return None


def load_script(script_id: str) -> Script:
    path = SCRIPT_DIR / f"{script_id}.md"
    raw = path.read_text(encoding="utf-8")
    title_match = re.search(r"(?m)^# (.+)$", raw)
    title = title_match.group(1).strip() if title_match else script_id
    scenes: list[Scene] = []
    for chunk in re.split(r"(?m)^## ", raw)[1:]:
        chunk = chunk.strip()
        heading = chunk.splitlines()[0].strip()
        m = re.match(r"Scene (\d+)", heading)
        if not m:
            continue
        scenes.append(Scene(number=int(m.group(1)), heading=heading, text=chunk))
    return Script(script_id=script_id, title=title, scenes=scenes)


def list_scripts() -> list[str]:
    return sorted(p.stem for p in SCRIPT_DIR.glob("*.md"))
