"""Analyse locally recorded Sentry envelopes and render trace waterfalls.

The TeeTransport stores exactly the envelopes the Sentry SDK would send, so the
numbers here are the same ones Sentry computes from (token usage, durations,
span status). Waterfall PNGs are labelled as local replays; the submission must
also include real screenshots from the Sentry UI.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EVIDENCE = {
    "rainy_night_delivery": ["left her own behind"],
    "lantern_festival": [],
}


@dataclass
class Span:
    trace_id: str
    span_id: str
    parent: str | None
    name: str
    op: str | None
    status: str
    start: float
    end: float
    segment: bool
    attrs: dict[str, Any] = field(default_factory=dict)

    @property
    def dur_ms(self) -> float:
        return (self.end - self.start) * 1000


def load_spans(path: Path) -> list[Span]:
    spans: dict[str, Span] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        env = json.loads(line)
        for item in env["items"]:
            if item["type"] != "span":
                continue
            for s in item["payload"].get("items", []):
                attrs = {k: v.get("value") for k, v in (s.get("attributes") or {}).items()}
                spans[s["span_id"]] = Span(
                    trace_id=s["trace_id"], span_id=s["span_id"], parent=s.get("parent_span_id"),
                    name=s.get("name", ""), op=attrs.get("sentry.op"), status=s.get("status", "ok"),
                    start=float(s["start_timestamp"]), end=float(s["end_timestamp"]),
                    segment=bool(s.get("is_segment")), attrs=attrs)
    return sorted(spans.values(), key=lambda s: s.start)


def summarize(path: Path, script_id: str, result: dict[str, Any] | None = None) -> dict[str, Any]:
    spans = load_spans(path)
    chats = [s for s in spans if s.op == "gen_ai.chat"]
    tools = [s for s in spans if s.op == "gen_ai.execute_tool"]
    agents = [s for s in spans if s.op == "gen_ai.invoke_agent"]
    handoffs = [s for s in spans if s.op == "gen_ai.handoff"]
    segments = [s for s in spans if s.segment]
    tool_results = " ".join(str(s.attrs.get("gen_ai.tool.call.result", "")) for s in tools)
    evidence = EVIDENCE.get(script_id, [])
    summary = {
        "envelope_file": str(path),
        "trace_ids": sorted({s.trace_id for s in spans}),
        "conversation_ids": sorted({s.attrs["gen_ai.conversation.id"] for s in spans if s.attrs.get("gen_ai.conversation.id")}),
        "segments": [s.name for s in segments],
        "agent_runs": len(agents),
        "model_calls": len(chats),
        "input_tokens": sum(int(s.attrs.get("gen_ai.usage.input_tokens", 0)) for s in chats),
        "output_tokens": sum(int(s.attrs.get("gen_ai.usage.output_tokens", 0)) for s in chats),
        "cached_input_tokens": sum(int(s.attrs.get("gen_ai.usage.cache_read.input_tokens", 0)) for s in chats),
        "model_time_s": round(sum(s.end - s.start for s in chats), 2),
        "tool_calls": len(tools),
        "tool_errors": sum(1 for s in tools if s.status == "error"),
        "tool_errors_by_tool": {},
        "tool_result_chars": sum(len(str(s.attrs.get("gen_ai.tool.call.result", ""))) for s in tools),
        "evidence_seen_by_agent": {e: (e in tool_results) for e in evidence},
        "handoffs": [{
            "sent_chars": h.attrs.get("continuity.handoff.notes_chars_sent"),
            "received_chars": h.attrs.get("continuity.handoff.notes_chars_received"),
            "truncated": h.attrs.get("continuity.handoff.truncated"),
        } for h in handoffs],
        "wall_s": round(max(s.end for s in spans) - min(s.start for s in spans), 2) if spans else 0,
        "cost_usd": 0.0,
    }
    summary["total_tokens"] = summary["input_tokens"] + summary["output_tokens"]
    for s in tools:
        if s.status == "error":
            name = s.attrs.get("gen_ai.tool.name", s.name)
            summary["tool_errors_by_tool"][name] = summary["tool_errors_by_tool"].get(name, 0) + 1
    if result:
        summary["issues"] = result.get("issues", [])
        summary["report_text"] = result.get("report_text", "")
    return summary


def _depth(span: Span, by_id: dict[str, Span]) -> int:
    d, cur = 0, span
    while cur.parent and cur.parent in by_id:
        cur = by_id[cur.parent]
        d += 1
    return d


def render_waterfall(path: Path, out_png: Path, title: str) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    spans = load_spans(path)
    by_id = {s.span_id: s for s in spans}
    children: dict[str | None, list[Span]] = {}
    for s in spans:
        key = s.parent if s.parent in by_id else None
        children.setdefault(key, []).append(s)
    ordered: list[Span] = []

    def walk(parent: str | None) -> None:
        for c in sorted(children.get(parent, []), key=lambda x: x.start):
            ordered.append(c)
            walk(c.span_id)

    walk(None)
    t0 = min(s.start for s in spans)
    colors = {
        "gen_ai.invoke_agent": "#7c3aed",
        "gen_ai.chat": "#2563eb",
        "gen_ai.execute_tool": "#059669",
        "gen_ai.handoff": "#d97706",
        "http.client": "#9ca3af",
    }
    fig_h = max(3.0, 0.36 * len(ordered) + 1.4)
    fig, ax = plt.subplots(figsize=(13, fig_h))
    labels = []
    for i, s in enumerate(ordered):
        depth = _depth(s, by_id)
        color = "#dc2626" if s.status == "error" else colors.get(s.op or "", "#475569")
        start = s.start - t0
        width = max(s.end - s.start, 0.02)
        ax.barh(i, width, left=start, color=color, height=0.62)
        extra = ""
        if s.op == "gen_ai.chat":
            extra = f"  [{s.attrs.get('gen_ai.usage.input_tokens', 0)} in / {s.attrs.get('gen_ai.usage.output_tokens', 0)} out tok]"
        if s.op == "gen_ai.execute_tool":
            extra = f"  {s.attrs.get('gen_ai.tool.call.arguments', '')}"
            if s.status == "error":
                extra += f"  {s.attrs.get('gen_ai.tool.call.result', '')}"
        if s.op == "gen_ai.handoff":
            extra = (f"  notes {s.attrs.get('continuity.handoff.notes_chars_sent')} -> "
                     f"{s.attrs.get('continuity.handoff.notes_chars_received')} chars")
        ax.text(start + width + 0.1, i, f"{s.dur_ms:.0f} ms{extra}", va="center", fontsize=7.5, color="#111827")
        labels.append("    " * depth + s.name + ("  [segment]" if s.segment else ""))
    ax.set_yticks(range(len(ordered)))
    ax.set_yticklabels(labels, fontsize=8, family="monospace")
    ax.invert_yaxis()
    ax.set_xlabel("seconds since trace start")
    trace = spans[0].trace_id if spans else ""
    sdk = spans[0].attrs.get("sentry.sdk.version", "") if spans else ""
    ax.set_title(f"{title}\ntrace {trace}  (local replay of the envelopes recorded from sentry-sdk {sdk})", fontsize=10)
    handles = [Patch(color=c, label=k) for k, c in colors.items()] + [Patch(color="#dc2626", label="error")]
    ax.legend(handles=handles, loc="lower right", fontsize=7.5)
    ax.grid(axis="x", alpha=0.3)
    xmax = max(s.end for s in spans) - t0
    ax.set_xlim(0, xmax * 1.45)
    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=130)
    plt.close(fig)
    return out_png
