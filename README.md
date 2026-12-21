# Continuity Desk - traced multi-agent script continuity checker

Entry for the [Sentry Agent Tracing Challenge on DEV](https://dev.to/challenges/sentry-2026-12-02).

Continuity Desk checks a short-drama script for continuity errors (a prop that reappears
after being left behind, a character in two places during a CONTINUOUS scene). Two agents
cooperate:

1. **Supervisor** lists the scenes (list_scenes), reads the full script and writes an audit plan.
2. **handoff** passes the plan to the checker (recorded as its own gen_ai.handoff span with the notes sent and received).
3. **Continuity Checker** inspects the script with read_scene / search_scenes and returns a JSON list of issues; an optional follow-up question continues the same conversation.

The model is **Qwen2.5-3B-Instruct (Q4_K_M)**, open weights, served locally by llama.cpp's
OpenAI-compatible server. No paid API, no GPU, $0.

## Why a text action protocol?

With native tool calling, the 3B model frequently answered without calling any tool.
The harness therefore uses a small text protocol: the model writes lines such as
"ACTION read_scene 2", and on the first checker turn decoding is constrained with a GBNF grammar
so it must plan tool calls. Every action still becomes a real gen_ai.execute_tool span with
arguments, result and status.

## Sentry Agent Tracing

Manual instrumentation per Sentry's Python manual-instrumentation guide (sentry-sdk 3.1.0):

    continuity.supervise | continuity.check         (trace segment)
      |- execute_tool list_scenes                    gen_ai.execute_tool
      |- invoke_agent Supervisor                     gen_ai.invoke_agent
      |    \- chat qwen2.5-3b-instruct               gen_ai.chat  (input/output tokens, messages)
      \- handoff Supervisor -> Continuity Checker    gen_ai.handoff (notes sent / received / truncated)
    continuity.check
      |- invoke_agent Continuity Checker
      |    |- chat qwen2.5-3b-instruct
      |    |- execute_tool read_scene                (status=error when the call is broken)
      |    \- execute_tool search_scenes
      \- invoke_agent Continuity Checker             (follow-up turn)

Both agents call sentry_sdk.ai.set_conversation_id() and set_user(), so Sentry's Conversations
view groups the supervisor, checker and follow-up turns.

TeeTransport writes every envelope the SDK produces to traces/envelopes-<run>.jsonl. If
SENTRY_DSN is set, the same envelopes are forwarded to Sentry unchanged.

## The planted bugs (profile "buggy") and the fixes (profile "fixed")

| # | Bug in buggy | Fix in fixed |
|---|---|---|
| 1 | read_scene schema advertises scene_number, implementation reads scene_id: every call fails with "invalid arguments: expected 'scene_id'" | implementation reads scene_number |
| 2 | read_scene returns only the first 314 chars + "[preview]"; the CUTAWAY at the end of Scene 2 is lost | returns the full scene |
| 3 | search_scenes indexes only the first 314 chars of each scene and returns whole previews (bigger results, missing endings) | searches the full text, returns matching lines |
| 4 | handoff notes are cut to 60 chars without telling the checker | full notes |

## Setup

    git clone https://github.com/qazqaz9799/continuity-desk-sentry && cd continuity-desk-sentry
    uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt

    # llama.cpp CPU build + model (not included in this repo; download them)
    mkdir -p vendor models
    curl -sL -o vendor/llama.tar.gz https://github.com/ggml-org/llama.cpp/releases/download/b13559/llama-b13559-bin-ubuntu-x64.tar.gz
    tar xzf vendor/llama.tar.gz -C vendor
    curl -sL -o models/qwen2.5-3b-instruct-q4_k_m.gguf https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf

    scripts/start_llm.sh            # serves http://127.0.0.1:8091

## Run

    export PYTHONPATH=src
    # optional: send traces to Sentry (free Developer plan)
    export SENTRY_DSN="https://<public-key>@<org>.ingest.sentry.io/<project>"

    .venv/bin/python -m continuity_desk --script rainy_night_delivery --profile buggy --followup
    .venv/bin/python -m continuity_desk --script rainy_night_delivery --profile fixed --followup

    # full before/after experiment: 2 scripts x 2 profiles, table + waterfall PNGs
    .venv/bin/python scripts/run_experiment.py
    .venv/bin/python scripts/run_experiment.py --analyse-only   # re-analyse recorded runs

    # tests (no model server needed)
    .venv/bin/python -m pytest -q tests

    # demo video from recorded terminal output + waterfalls
    .venv/bin/python scripts/make_demo_video.py

## Results (recorded Sentry envelopes, CPU box)

See results/comparison.md. Summary for *Rainy Night Delivery*:

| | buggy | fixed |
|---|---|---|
| read_scene errors | 3 | 0 |
| decisive evidence ("left her own behind") reached the checker | no | yes |
| handoff notes sent -> received | 112 -> 60 chars | 112 -> 112 chars |
| reported issue | scenes [1, 2] (wrong) | scenes [2, 5], quoting the CUTAWAY (correct) |
| total tokens | 2,423 | 3,148 |
| cost | $0 | $0 |

Known limitation: neither profile catches the second planted error (Jun is at the hospital in
Scene 3 but at his dispatch desk in Scene 4, marked CONTINUOUS), and on the clean control script
*Lantern Festival* the 3B checker reports a false positive. Both are model-capability limits,
visible in the traces, and are disclosed in the write-up.

## Files

- src/continuity_desk/ - pipeline, tools, tracing, analysis
- data/scripts/ - two sample scripts; data/ground_truth.json - planted errors
- traces/ - recorded Sentry envelopes (JSONL)
- results/ - run outputs, comparison.md, waterfall PNGs (local replays, not Sentry UI screenshots)
- demo/ - terminal logs and continuity-desk-demo.mp4
- submission_draft.md - DEV post draft
