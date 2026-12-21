"""CLI: python -m continuity_desk --script rainy_night_delivery --profile buggy"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from .agents import ContinuityPipeline
from .llm import DEFAULT_BASE_URL, DEFAULT_MODEL, LocalLLM, server_available
from .script_store import list_scripts, load_script
from .tracing import ROOT, flush, forwarding_enabled, init_sentry

DEFAULT_REQUEST = "Please check this script for continuity errors before we shoot."
DEFAULT_FOLLOWUP = "Which scene first shows the red umbrella, and where is it at the end of that scene?"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Continuity Desk: traced multi-agent script continuity check")
    ap.add_argument("--script", default="rainy_night_delivery", choices=list_scripts())
    ap.add_argument("--profile", default="fixed", choices=["buggy", "fixed"])
    ap.add_argument("--followup", action="store_true", help="ask a follow-up question in the same conversation")
    ap.add_argument("--request", default=DEFAULT_REQUEST)
    ap.add_argument("--conversation-id", default=None)
    ap.add_argument("--run-name", default=None)
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--out", default=None, help="write the run result JSON here")
    args = ap.parse_args(argv)

    if not server_available(args.base_url):
        print(f"Local LLM server not reachable at {args.base_url}. Start it with scripts/start_llm.sh", file=sys.stderr)
        return 2

    run_name = args.run_name or f"{args.profile}-{args.script}"
    record = init_sentry(run_name, environment=args.profile)
    conv = args.conversation_id or f"cd-{args.profile}-{args.script}-{uuid.uuid4().hex[:6]}"
    print(f"Continuity Desk | script={args.script} profile={args.profile} conversation={conv}")
    print(f"Sentry: forwarding={'on' if forwarding_enabled() else 'off (local recording only)'} | envelopes -> {record}")

    llm = LocalLLM(args.base_url, args.model)
    pipe = ContinuityPipeline(llm, load_script(args.script), args.profile)
    res = pipe.run(conv, args.request, followup=DEFAULT_FOLLOWUP if args.followup else None)
    flush()

    print("\n=== Supervisor plan ===\n" + res.plan.strip())
    if res.handoff_notes != res.plan:
        print("\n=== Notes received by checker (truncated) ===\n" + res.handoff_notes.strip())
    print("\n=== Continuity report ===\n" + res.report_text.strip())
    print("\nParsed issues:", json.dumps(res.issues, ensure_ascii=False))
    if args.followup:
        print("\n=== Follow-up answer ===\n" + res.followup_answer.strip())
    failed = sum(1 for t in res.tool_calls if not t.ok)
    print(f"\nTool calls: {len(res.tool_calls)} ({failed} failed) | wall {res.wall_s:.1f}s | traces {res.trace_ids}")

    out = Path(args.out) if args.out else ROOT / "results" / f"run-{run_name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Result -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
