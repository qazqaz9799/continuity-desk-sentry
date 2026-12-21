#!/usr/bin/env python3
"""Run the before/after experiment and write comparison tables, JSON and waterfall PNGs.

Usage:
  PYTHONPATH=src .venv/bin/python scripts/run_experiment.py            # run agents, then analyse
  PYTHONPATH=src .venv/bin/python scripts/run_experiment.py --analyse-only
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from continuity_desk.analysis import render_waterfall, summarize  # noqa: E402

SCRIPTS = ["rainy_night_delivery", "lantern_festival"]
PROFILES = ["buggy", "fixed"]


def score(script_id: str, issues: list[dict]) -> dict:
    truth = json.loads((ROOT / "data" / "ground_truth.json").read_text())[script_id]["issues"]
    expected = {tuple(sorted(i["scenes"])) for i in truth}
    got = set()
    for i in issues:
        sc = i.get("scenes")
        if isinstance(sc, list) and len(sc) == 2 and all(isinstance(x, int) for x in sc):
            got.add(tuple(sorted(sc)))
    tp = len(expected & got)
    return {
        "expected": sorted(expected),
        "reported": sorted(got),
        "true_positives": tp,
        "false_positives": len(got - expected),
        "missed": len(expected - got),
        "recall": (tp / len(expected)) if expected else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--analyse-only", action="store_true")
    ap.add_argument("--no-followup", action="store_true")
    args = ap.parse_args()
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), SENTRY_AGENT_HINTS="0")
    rows = []
    for script in SCRIPTS:
        for profile in PROFILES:
            run = f"{profile}-{script}"
            if not args.analyse_only:
                cmd = [sys.executable, "-m", "continuity_desk", "--script", script, "--profile", profile,
                       "--run-name", run, "--conversation-id", f"cd-{run}"]
                if not args.no_followup:
                    cmd.append("--followup")
                print("$", " ".join(cmd), flush=True)
                subprocess.run(cmd, cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL)
            result = json.loads((ROOT / "results" / f"run-{run}.json").read_text())
            envfile = ROOT / "traces" / f"envelopes-{run}.jsonl"
            s = summarize(envfile, script, result)
            s["profile"], s["script"] = profile, script
            s["score"] = score(script, result.get("issues", []))
            render_waterfall(envfile, ROOT / "results" / f"waterfall-{run}.png",
                             f"Continuity Desk - {profile} profile - {script}")
            rows.append(s)

    (ROOT / "results" / "comparison.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    lines = [
        "| Script | Profile | Model calls | Input tok | Output tok | Total tok | Tool calls | Tool errors | Evidence reached agent | Handoff chars sent -> received | Reported scene pairs | Expected | Wall s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in rows:
        h = s["handoffs"][0] if s["handoffs"] else {}
        ev = s["evidence_seen_by_agent"]
        ev_txt = ", ".join(f"{k}: {'yes' if v else 'NO'}" for k, v in ev.items()) or "n/a"
        lines.append(
            f"| {s['script']} | {s['profile']} | {s['model_calls']} | {s['input_tokens']} | {s['output_tokens']} | "
            f"{s['total_tokens']} | {s['tool_calls']} | {s['tool_errors']} | {ev_txt} | "
            f"{h.get('sent_chars')} -> {h.get('received_chars')} | {s['score']['reported']} | {s['score']['expected']} | {s['wall_s']} |")
    md = "# Before/after comparison (from recorded Sentry envelopes)\n\n" + "\n".join(lines) + "\n"
    (ROOT / "results" / "comparison.md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
