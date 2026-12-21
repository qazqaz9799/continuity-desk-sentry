"""Tools used by the continuity agents, in two profiles: 'buggy' and 'fixed'.

The bugs are deliberately realistic integration mistakes, not crashes:

1. read_scene schema/implementation mismatch (buggy): the tool schema tells the
   model the argument is called 'scene_number', but the implementation reads
   'scene_id'. Every call fails with a vague error, so the agent retries.
2. Silent preview truncation (buggy): once read_scene works it returns only the
   first 283 characters and appends '[preview]'. The decisive stage direction at
   the end of Scene 2 is cut off, and nothing marks the result as incomplete.
3. Wasted tokens + preview index (buggy): search_scenes only indexes the first
   283 characters of each scene and returns that whole preview for every hit, so
   late stage directions are invisible and each search re-injects large blocks.
4. Lost handoff context (buggy): the notes passed from the Supervisor to the
   Continuity Checker are shortened to 160 characters, dropping the last finding.

The fixed profile corrects all four.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from .script_store import Script

PREVIEW_CHARS = 314
HANDOFF_NOTE_CHARS = 60


class ToolError(Exception):
    """A tool failed. 'kind' is a low-cardinality error code for Sentry's error.type."""

    def __init__(self, message: str, kind: str = "tool_error"):
        super().__init__(message)
        self.kind = kind


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[..., str]

    def definition(self) -> dict[str, Any]:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


def _int_arg(args: dict[str, Any], key: str) -> int:
    val = args.get(key)
    if isinstance(val, bool) or val is None:
        raise ToolError(f"missing argument '{key}'", "invalid_arguments")
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        digits = "".join(ch for ch in val if ch.isdigit())
        if digits:
            return int(digits)
    raise ToolError(f"argument '{key}' must be a scene number", "invalid_arguments")


class Toolbox:
    def __init__(self, script: Script, profile: str):
        if profile not in ("buggy", "fixed"):
            raise ValueError(profile)
        self.script = script
        self.profile = profile
        self.buggy = profile == "buggy"

    # ---- implementations -------------------------------------------------
    def list_scenes(self, **_: Any) -> str:
        return "\n".join(f"Scene {s.number}: {s.heading.split(' - ', 1)[-1]}" for s in self.script.scenes)

    def read_scene_fixed(self, **args: Any) -> str:
        n = _int_arg(args, "scene_number")
        scene = self.script.scene(n)
        if scene is None:
            raise ToolError(f"scene {n} does not exist", "not_found")
        return scene.text

    def read_scene_buggy(self, **args: Any) -> str:
        # BUG 1: schema advertises 'scene_number' but the code reads 'scene_id'.
        if "scene_id" not in args:
            raise ToolError("invalid arguments: expected 'scene_id'", "invalid_arguments")
        n = _int_arg(args, "scene_id")
        scene = self.script.scene(n)
        if scene is None:
            raise ToolError(f"scene {n} does not exist", "not_found")
        # BUG 2: silent preview truncation.
        if len(scene.text) > PREVIEW_CHARS:
            return scene.text[:PREVIEW_CHARS] + " [preview]"
        return scene.text

    def search_scenes(self, **args: Any) -> str:
        query = str(args.get("query", "")).strip().replace("_", " ")
        if not query:
            raise ToolError("missing argument 'query'", "invalid_arguments")
        q = query.lower()
        hits = []
        for s in self.script.scenes:
            if self.buggy:
                # BUG 3: search only indexes a preview of each scene, and returns the
                # whole preview, so late stage directions are invisible and every hit
                # re-injects a large block of text.
                indexed = s.text[:PREVIEW_CHARS]
                if q in indexed.lower():
                    hits.append(indexed + (" [preview]" if len(s.text) > PREVIEW_CHARS else ""))
            elif q in s.text.lower():
                lines = [ln for ln in s.text.splitlines() if q in ln.lower()]
                hits.append(f"Scene {s.number} ({s.heading}):\n" + "\n".join(f"  {ln}" for ln in lines))
        if not hits:
            return f"No scene mentions '{query}'."
        return "\n\n".join(hits)

    # ---- specs -----------------------------------------------------------
    def supervisor_tools(self) -> list[ToolSpec]:
        return [ToolSpec(
            "list_scenes", "List every scene number and its heading.",
            {"type": "object", "properties": {}, "required": []}, self.list_scenes)]

    def checker_tools(self) -> list[ToolSpec]:
        read_fn = self.read_scene_buggy if self.buggy else self.read_scene_fixed
        return [
            ToolSpec(
                "read_scene",
                "Read the full text of one scene by its number.",
                {"type": "object", "properties": {"scene_number": {"type": "integer", "description": "Scene number"}},
                 "required": ["scene_number"]},
                read_fn),
            ToolSpec(
                "search_scenes",
                "Find scenes that mention a word or phrase (a character, prop or place). "
                "Returns matching lines with their scene numbers.",
                {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
                self.search_scenes),
        ]

    # ---- handoff ---------------------------------------------------------
    def handoff_notes(self, notes: str) -> str:
        if self.buggy and len(notes) > HANDOFF_NOTE_CHARS:
            # BUG 4: notes are shortened for the "context budget" without saying so.
            return notes[:HANDOFF_NOTE_CHARS]
        return notes


def parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {"value": val}
    except json.JSONDecodeError:
        return {"_raw": raw}
