"""Two-agent continuity pipeline with Sentry Agent Tracing.

    Supervisor agent  -- lists scenes, writes an audit plan (entities to track)
         |  handoff (notes)
    Continuity Checker -- reads/searches scenes, reports continuity errors as JSON

Each agent run is one trace segment named after the pipeline step, containing
'invoke_agent' -> 'chat' / 'execute_tool' spans. Both agents share a
gen_ai.conversation.id so Sentry's Conversations view replays the whole session.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import sentry_sdk
import sentry_sdk.ai

from .llm import LLMResponse  # noqa: F401
from .script_store import Script
from .tools import ToolError, ToolSpec, Toolbox, parse_arguments
from .tracing import system_text, to_sentry_messages

PIPELINE = "continuity-desk"
SUPERVISOR = "Supervisor"
CHECKER = "Continuity Checker"

SUPERVISOR_PROMPT = """You are the Supervisor of a script continuity team for short dramas.
You receive the list of scenes. Write an audit plan for the Continuity Checker: list the props,
characters and locations whose continuity should be tracked across scenes, one per line in the form
'- <item>: <which scenes it appears in>'. Include every prop and every character that appears in
more than one scene. Write 3 to 5 lines and nothing else. Do not judge continuity yourself."""

CHECKER_PROMPT = """You are a Continuity Checker for short-drama scripts.
Inspect the script with actions, one per line:
ACTION search_scenes <prop, character or place>
ACTION read_scene <scene number>
On your first turn, write ACTION lines: first ACTION read_scene for every scene number, then one ACTION search_scenes line for EACH item in the supervisor's plan, using the item name exactly as written.
After you receive the results, report a continuity error ONLY when the results explicitly show one:
- a line says a prop was left behind, forgotten, or stayed somewhere, but a later scene shows the character using that prop;
- a scene marked CONTINUOUS shows a character in a different place than in the previous scene.
A character simply carrying a prop in two scenes is NOT an error. If the results do not explicitly show a contradiction, reply [].
Reply with ONLY a JSON array, no prose:
[{"scenes": [<earlier scene>, <later scene>], "entity": "<prop/character>", "description": "<quote the conflicting lines>"}]"""

# The 3B local model often answers without calling tools when tools are offered through the
# native tool-calling API. The harness therefore uses a text action protocol and, on the first
# checker turn, constrains decoding with this grammar so the model must plan its tool calls.
ACTION_GRAMMAR = r'''root ::= line ("\n" line)* "\n"?
line ::= "ACTION search_scenes " [^\n]+ | "ACTION read_scene " [^\n]+
'''
ACTION_RE = re.compile(r"^\s*ACTION\s+(search_scenes|read_scene)\s+(.+?)\s*$", re.M)
MAX_ACTIONS_PER_TURN = 8


def parse_actions(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for name, arg in ACTION_RE.findall(text or ""):
        if (name, arg) not in out:
            out.append((name, arg))
    return out[:MAX_ACTIONS_PER_TURN]


def action_arguments(name: str, arg: str) -> dict[str, Any]:
    if name == "search_scenes":
        return {"query": arg.strip().strip('"')}
    arg = arg.strip()
    if "=" in arg:  # e.g. the model retries with "scene_id=2" after an error told it to
        k, v = arg.split("=", 1)
        return {k.strip(): v.strip()}
    return {"scene_number": arg}


@dataclass
class ToolCallRecord:
    agent: str
    name: str
    arguments: dict[str, Any]
    ok: bool
    result_chars: int
    error: str | None = None


@dataclass
class RunResult:
    script_id: str
    profile: str
    conversation_id: str
    plan: str = ""
    handoff_notes: str = ""
    report_text: str = ""
    issues: list[dict[str, Any]] = field(default_factory=list)
    followup_answer: str = ""
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    trace_ids: list[str] = field(default_factory=list)
    wall_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = dict(self.__dict__)
        d["tool_calls"] = [t.__dict__ for t in self.tool_calls]
        return d


def extract_json(text: str) -> Any:
    """Parse the checker's report: a JSON object, a bare JSON array, or either inside a code fence."""
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    candidates = [fence.group(1)] if fence else []
    candidates.append(text)
    if text.startswith("{") and re.search(r"\}\s*,\s*\{", text):
        candidates.append("[" + text + "]")
    for opener, closer in (("{", "}"), ("[", "]")):
        a, b = text.find(opener), text.rfind(closer)
        if a != -1 and b > a:
            candidates.append(text[a:b + 1])
    for c in candidates:
        try:
            return json.loads(c)
        except json.JSONDecodeError:
            continue
    return None


def extract_issues(text: str) -> list[dict[str, Any]]:
    obj = extract_json(text)
    if isinstance(obj, dict):
        obj = obj.get("issues", [])
    if not isinstance(obj, list):
        return []
    return [i for i in obj if isinstance(i, dict)]


class ContinuityPipeline:
    def __init__(self, llm: Any, script: Script, profile: str, verbose: bool = True,
                 max_steps: int = 8):
        self.llm = llm
        self.script = script
        self.profile = profile
        self.tools = Toolbox(script, profile)
        self.verbose = verbose
        self.max_steps = max_steps

    def log(self, text: str) -> None:
        if self.verbose:
            print(text, flush=True)

    # ------------------------------------------------------------------ LLM
    def _chat(self, agent: str, messages: list[dict[str, Any]], tools: list[ToolSpec] | None,
              max_tokens: int = 400, tool_choice: str = "auto", grammar: str | None = None) -> Any:
        defs = [t.definition() for t in tools] if tools else None
        attrs: dict[str, Any] = {
            "sentry.op": "gen_ai.chat",
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": getattr(self.llm, "provider", "unknown"),
            "gen_ai.request.model": self.llm.model,
            "gen_ai.agent.name": agent,
            "gen_ai.pipeline.name": PIPELINE,
            "gen_ai.request.max_tokens": max_tokens,
            "gen_ai.request.temperature": 0.0,
            "gen_ai.input.messages": json.dumps(to_sentry_messages(messages)),
        }
        sys_txt = system_text(messages)
        if sys_txt:
            attrs["gen_ai.system_instructions"] = sys_txt
        if defs:
            attrs["gen_ai.tool.definitions"] = json.dumps(defs)
        if grammar:
            attrs["continuity.decoding"] = "action-grammar"
        with sentry_sdk.start_span(name=f"chat {self.llm.model}", attributes=attrs) as span:
            try:
                resp = self.llm.chat(messages, tools=defs, max_tokens=max_tokens, tool_choice=tool_choice,
                                 grammar=grammar)
            except Exception as exc:
                span.status = "error"
                span.set_attribute("error.type", type(exc).__name__)
                raise
            span.set_attribute("gen_ai.response.model", resp.response_model)
            span.set_attribute("gen_ai.response.id", resp.response_id)
            span.set_attribute("gen_ai.response.finish_reasons", json.dumps([resp.finish_reason]))
            span.set_attribute("gen_ai.usage.input_tokens", resp.input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", resp.output_tokens)
            if resp.cached_tokens:
                span.set_attribute("gen_ai.usage.cache_read.input_tokens", resp.cached_tokens)
            out_parts: list[dict[str, Any]] = []
            if resp.content:
                out_parts.append({"type": "text", "content": resp.content})
            for tc in resp.tool_calls:
                out_parts.append({"type": "tool_call", "id": tc.get("id"),
                                  "name": tc["function"]["name"], "arguments": tc["function"].get("arguments")})
            span.set_attribute("gen_ai.output.messages", json.dumps([{"role": "assistant", "parts": out_parts}]))
        calls = ", ".join(tc["function"]["name"] for tc in resp.tool_calls) or "-"
        self.log(f"    [chat] {agent}: {resp.input_tokens} in / {resp.output_tokens} out tokens, "
                 f"{resp.latency_s:.1f}s, tool_calls={calls}")
        return resp

    # ----------------------------------------------------------------- tool
    def _exec_tool(self, agent: str, specs: list[ToolSpec], name: str, args: dict[str, Any],
                   result: RunResult) -> str:
        spec = next((s for s in specs if s.name == name), None)
        attrs = {
            "sentry.op": "gen_ai.execute_tool",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": name,
            "gen_ai.agent.name": agent,
            "gen_ai.pipeline.name": PIPELINE,
            "gen_ai.tool.call.arguments": json.dumps(args),
        }
        if spec:
            attrs["gen_ai.tool.description"] = spec.description
        with sentry_sdk.start_span(name=f"execute_tool {name}", attributes=attrs) as span:
            if spec is None:
                err = ToolError(f"unknown tool '{name}'", "unknown_tool")
                span.status = "error"
                span.set_attribute("error.type", err.kind)
                span.set_attribute("gen_ai.tool.call.result", str(err))
                result.tool_calls.append(ToolCallRecord(agent, name, args, False, 0, str(err)))
                return f"ERROR: {err}"
            try:
                out = spec.fn(**args)
            except ToolError as exc:
                span.status = "error"
                span.set_attribute("error.type", exc.kind)
                span.set_attribute("gen_ai.tool.call.result", f"ERROR: {exc}")
                result.tool_calls.append(ToolCallRecord(agent, name, args, False, 0, str(exc)))
                self.log(f"    [tool] {name}({json.dumps(args)}) -> ERROR: {exc}")
                return f"ERROR: {exc}"
            except TypeError as exc:
                span.status = "error"
                span.set_attribute("error.type", "invalid_arguments")
                result.tool_calls.append(ToolCallRecord(agent, name, args, False, 0, str(exc)))
                return f"ERROR: {exc}"
            span.set_attribute("gen_ai.tool.call.result", out)
            span.set_attribute("continuity.result_chars", len(out))
            result.tool_calls.append(ToolCallRecord(agent, name, args, True, len(out)))
            self.log(f"    [tool] {name}({json.dumps(args)}) -> {len(out)} chars")
            return out

    # ------------------------------------------------------------ agent loop
    def _action_loop(self, agent: str, messages: list[dict[str, Any]], specs: list[ToolSpec],
                     result: RunResult, first_turn_actions: bool = True) -> str:
        """Text action protocol: the model writes ACTION lines, the harness runs the tools."""
        defs = [s.definition() for s in specs]
        for step in range(self.max_steps):
            resp = self._chat(agent, messages, None, grammar=ACTION_GRAMMAR if (step == 0 and first_turn_actions) else None)
            self._last_tool_defs = defs
            content = resp.content or ""
            actions = parse_actions(content)
            if not actions:
                messages.append({"role": "assistant", "content": content})
                return content
            tool_calls = []
            outputs = []
            for i, (name, arg) in enumerate(actions):
                args = action_arguments(name, arg)
                out = self._exec_tool(agent, specs, name, args, result)
                outputs.append(f"{name}({json.dumps(args, ensure_ascii=False)}) =>\n{out}")
            messages.append({"role": "assistant", "content": content})
            messages.append({"role": "user", "content": "RESULTS:\n" + "\n\n".join(outputs) +
                             "\n\nNow report the continuity errors as a JSON array. "
                             "If you need more evidence, reply with ACTION lines instead."})
        messages.append({"role": "user", "content": "Stop inspecting and give your final JSON answer now."})
        resp = self._chat(agent, messages, None)
        return resp.content

    def _segment(self, name: str, conversation_id: str, user_id: str):
        sentry_sdk.ai.set_conversation_id(conversation_id)
        sentry_sdk.set_user({"id": user_id})
        return sentry_sdk.start_span(name=name, attributes={"continuity.profile": self.profile,
                                                            "continuity.script": self.script.script_id})

    # ---------------------------------------------------------------- run
    def run(self, conversation_id: str, user_request: str, followup: str | None = None,
            user_id: str = "writer-01") -> RunResult:
        t0 = time.perf_counter()
        result = RunResult(self.script.script_id, self.profile, conversation_id)

        # ---- Supervisor
        self.log(f"  > Supervisor plans the audit of '{self.script.title}'")
        sup_specs = self.tools.supervisor_tools()
        with self._segment("continuity.supervise", conversation_id, user_id) as seg:
            result.trace_ids.append(seg.trace_id)
            scene_list = self._exec_tool(SUPERVISOR, sup_specs, "list_scenes", {}, result)
            sup_messages = [
                {"role": "system", "content": SUPERVISOR_PROMPT},
                {"role": "user", "content": f"{user_request}\nScript: {self.script.title}\nScenes:\n{scene_list}"
                                            f"\n\nFull script:\n{self.script.full_text}"},
            ]
            with sentry_sdk.start_span(name=f"invoke_agent {SUPERVISOR}", attributes={
                "sentry.op": "gen_ai.invoke_agent",
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.name": SUPERVISOR,
                "gen_ai.pipeline.name": PIPELINE,
                "gen_ai.system_instructions": SUPERVISOR_PROMPT,
                "gen_ai.input.messages": json.dumps(to_sentry_messages(sup_messages)),
            }) as agent_span:
                plan = self._chat(SUPERVISOR, sup_messages, None, max_tokens=300).content
                agent_span.set_attribute("gen_ai.output.messages", json.dumps(
                    [{"role": "assistant", "parts": [{"type": "text", "content": plan}]}]))
            result.plan = plan
            notes = self.tools.handoff_notes(plan)
            result.handoff_notes = notes
            with sentry_sdk.start_span(name=f"handoff {SUPERVISOR} -> {CHECKER}", attributes={
                "sentry.op": "gen_ai.handoff",
                "gen_ai.pipeline.name": PIPELINE,
                "gen_ai.agent.name": SUPERVISOR,
                "continuity.handoff.from": SUPERVISOR,
                "continuity.handoff.to": CHECKER,
                "continuity.handoff.notes_sent": plan,
                "continuity.handoff.notes_received": notes,
                "continuity.handoff.notes_chars_sent": len(plan),
                "continuity.handoff.notes_chars_received": len(notes),
                "continuity.handoff.truncated": len(notes) < len(plan),
            }):
                pass
        self.log(f"  > Handoff notes: {len(plan)} chars sent, {len(notes)} chars received")

        # ---- Continuity Checker
        self.log("  > Continuity Checker verifies the plan against the script")
        chk_specs = self.tools.checker_tools()
        chk_messages = [
            {"role": "system", "content": CHECKER_PROMPT},
            {"role": "user", "content": f"Script: {self.script.title}. Supervisor's audit plan:\n{notes}\n\n"
                                        "Write the ACTION lines."},
        ]
        with self._segment("continuity.check", conversation_id, user_id) as seg:
            result.trace_ids.append(seg.trace_id)
            with sentry_sdk.start_span(name=f"invoke_agent {CHECKER}", attributes={
                "sentry.op": "gen_ai.invoke_agent",
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.name": CHECKER,
                "gen_ai.pipeline.name": PIPELINE,
                "gen_ai.system_instructions": CHECKER_PROMPT,
                "gen_ai.input.messages": json.dumps(to_sentry_messages(chk_messages)),
            }) as agent_span:
                report = self._action_loop(CHECKER, chk_messages, chk_specs, result)
                agent_span.set_attribute("gen_ai.output.messages", json.dumps(
                    [{"role": "assistant", "parts": [{"type": "text", "content": report}]}]))
            result.report_text = report
            result.issues = extract_issues(report)

            if followup:
                self.log(f"  > Follow-up: {followup}")
                chk_messages.append({"role": "user", "content": followup})
                with sentry_sdk.start_span(name=f"invoke_agent {CHECKER}", attributes={
                    "sentry.op": "gen_ai.invoke_agent",
                    "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.name": CHECKER,
                    "gen_ai.pipeline.name": PIPELINE,
                    "gen_ai.input.messages": json.dumps([{"role": "user", "parts": [{"type": "text", "content": followup}]}]),
                }) as fu_span:
                    answer = self._action_loop(CHECKER, chk_messages, chk_specs, result, first_turn_actions=False)
                    fu_span.set_attribute("gen_ai.output.messages", json.dumps(
                        [{"role": "assistant", "parts": [{"type": "text", "content": answer}]}]))
                result.followup_answer = answer

        result.wall_s = time.perf_counter() - t0
        return result
