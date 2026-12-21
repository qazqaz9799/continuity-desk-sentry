"""Unit tests that do not need the local LLM server (a scripted fake model is used)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from continuity_desk.agents import (  # noqa: E402
    ContinuityPipeline, action_arguments, extract_issues, parse_actions)
from continuity_desk.analysis import load_spans, summarize  # noqa: E402
from continuity_desk.llm import LLMResponse  # noqa: E402
from continuity_desk.script_store import load_script  # noqa: E402
from continuity_desk.tools import PREVIEW_CHARS, Toolbox, ToolError  # noqa: E402
from continuity_desk import tracing  # noqa: E402


# ---------------------------------------------------------------- script store
def test_script_parsing():
    s = load_script("rainy_night_delivery")
    assert s.title == "Rainy Night Delivery"
    assert [sc.number for sc in s.scenes] == [1, 2, 3, 4, 5, 6]
    assert "left her own behind" in s.scene(2).text


# ---------------------------------------------------------------- tools
def test_fixed_read_scene_returns_full_text():
    tb = Toolbox(load_script("rainy_night_delivery"), "fixed")
    out = tb.read_scene_fixed(scene_number=2)
    assert "left her own behind" in out
    assert "[preview]" not in out


def test_buggy_read_scene_rejects_documented_argument():
    tb = Toolbox(load_script("rainy_night_delivery"), "buggy")
    with pytest.raises(ToolError) as e:
        tb.read_scene_buggy(scene_number=2)
    assert e.value.kind == "invalid_arguments"
    assert "scene_id" in str(e.value)


def test_buggy_read_scene_truncates_silently():
    tb = Toolbox(load_script("rainy_night_delivery"), "buggy")
    out = tb.read_scene_buggy(scene_id=2)
    assert len(out) <= PREVIEW_CHARS + len(" [preview]")
    assert "left her own behind" not in out
    assert "holding it over her head" in out


def test_search_fixed_returns_lines_buggy_returns_previews():
    script = load_script("rainy_night_delivery")
    fixed = Toolbox(script, "fixed").search_scenes(query="Red_Umbrella")
    buggy = Toolbox(script, "buggy").search_scenes(query="Red_Umbrella")
    assert "left her own behind" in fixed
    assert "left her own behind" not in buggy
    assert "[preview]" in buggy
    assert len(buggy) > len(fixed)


def test_handoff_truncation_only_in_buggy():
    script = load_script("rainy_night_delivery")
    notes = "x" * 200
    assert len(Toolbox(script, "buggy").handoff_notes(notes)) < 200
    assert Toolbox(script, "fixed").handoff_notes(notes) == notes


# ---------------------------------------------------------------- parsing
def test_parse_actions_dedupes_and_maps_arguments():
    text = "ACTION read_scene 1\nACTION read_scene 1\nACTION search_scenes Red Umbrella\nACTION read_scene scene_id=2"
    acts = parse_actions(text)
    assert acts == [("read_scene", "1"), ("search_scenes", "Red Umbrella"), ("read_scene", "scene_id=2")]
    assert action_arguments("read_scene", "3") == {"scene_number": "3"}
    assert action_arguments("read_scene", "scene_id=2") == {"scene_id": "2"}
    assert action_arguments("search_scenes", "Jun") == {"query": "Jun"}


@pytest.mark.parametrize("text,expected", [
    ('[{"scenes": [2, 5], "entity": "u"}]', 1),
    ('{"issues": [{"scenes": [2, 5]}]}', 1),
    ('{"scenes": [2, 5]},{"scenes": [3, 4]}', 2),
    ("[]", 0),
    ("no json here", 0),
])
def test_extract_issues(text, expected):
    assert len(extract_issues(text)) == expected


# ---------------------------------------------------------------- tracing
class FakeLLM:
    provider = "fake"
    model = "fake-model"

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, max_tokens=400, temperature=0.0, seed=42, tool_choice="auto", grammar=None):
        self.calls += 1
        last_user = [m for m in messages if m["role"] == "user"][-1]["content"]
        system = messages[0]["content"]
        if "Supervisor" in system:
            content = "- Red Umbrella: Scene 1, Scene 2, Scene 5\n- Mei: Scene 1-6\n- Jun: Scene 3, Scene 4"
        elif last_user.startswith("RESULTS:"):
            content = '[{"scenes": [2, 5], "entity": "Red Umbrella", "description": "test"}]'
        elif "follow-up" in last_user.lower():
            content = "Scene 1."
        else:
            content = "ACTION read_scene 2\nACTION search_scenes Red Umbrella"
        return LLMResponse(content=content, tool_calls=[], finish_reason="stop", input_tokens=100,
                           output_tokens=10, cached_tokens=0, response_model=self.model,
                           response_id="fake", latency_s=0.0)


@pytest.mark.parametrize("profile", ["buggy", "fixed"])
def test_pipeline_emits_agent_tracing_spans(profile, tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "TRACE_DIR", tmp_path)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    path = tracing.init_sentry(f"test-{profile}")
    pipe = ContinuityPipeline(FakeLLM(), load_script("rainy_night_delivery"), profile, verbose=False)
    res = pipe.run(f"conv-{profile}", "check", followup="follow-up: where is the umbrella?")
    tracing.flush()
    spans = load_spans(path)
    ops = [s.op for s in spans]
    assert "gen_ai.invoke_agent" in ops
    assert "gen_ai.chat" in ops
    assert "gen_ai.execute_tool" in ops
    assert "gen_ai.handoff" in ops
    # token usage recorded on every model call
    for s in spans:
        if s.op == "gen_ai.chat":
            assert s.attrs["gen_ai.usage.input_tokens"] == 100
            assert s.attrs["gen_ai.usage.output_tokens"] == 10
    # conversation id groups the session
    convs = {s.attrs.get("gen_ai.conversation.id") for s in spans if s.op and s.op.startswith("gen_ai")}
    assert convs == {f"conv-{profile}"}
    # tool spans are children of the checker agent span
    by_id = {s.span_id: s for s in spans}
    tool_spans = [s for s in spans if s.op == "gen_ai.execute_tool" and s.attrs.get("gen_ai.tool.name") == "read_scene"]
    assert tool_spans
    assert by_id[tool_spans[0].parent].op == "gen_ai.invoke_agent"
    errors = [s for s in tool_spans if s.status == "error"]
    summary = summarize(path, "rainy_night_delivery")
    if profile == "buggy":
        assert errors and summary["tool_errors"] >= 1
        assert summary["evidence_seen_by_agent"]["left her own behind"] is False
    else:
        assert not errors
        assert summary["evidence_seen_by_agent"]["left her own behind"] is True
    assert res.issues and res.issues[0]["scenes"] == [2, 5]
