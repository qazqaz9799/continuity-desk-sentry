---
title: My continuity checker blamed Scene 1. Sentry showed the evidence never reached it.
published: false
tags: devchallenge, sentrychallenge, ai, python
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built

**Continuity Desk** checks short-drama scripts for continuity errors: a prop that shows up again
after a character left it behind, or a character who is in two places during a scene marked
CONTINUOUS. Script supervisors do this by hand before a shoot.

It is a small two-agent pipeline:

- a **Supervisor** agent lists the scenes, reads the script and writes an audit plan (which props and characters to track);
- the plan is **handed off** to a **Continuity Checker** agent, which inspects scenes with two tools, read_scene and search_scenes, and returns a JSON list of issues;
- a follow-up question continues in the same conversation.

The model is **Qwen2.5-3B-Instruct** (open weights, Q4_K_M), served locally by **llama.cpp** on a CPU.
No paid API and no GPU: the whole project costs $0. I wrote the harness myself. Because the 3B model
often answered without using tools through the native tool-calling API, the checker uses a small text
action protocol ("ACTION read_scene 2"), and its first turn is grammar-constrained so it has to plan tool calls.

The test script, *Rainy Night Delivery*, has a planted error: in Scene 2 a closing CUTAWAY reveals that
Mei walked out with Old Chen's identical spare umbrella and left her own red umbrella at the noodle
shop; in Scene 5 she opens a red umbrella in the rain.

## Demo

[DEMO LINK: upload demo/continuity-desk-demo.mp4 (72 s) to YouTube/DEV and embed it here; ideally add a short screen recording of the Sentry UI]

## Code

[REPO LINK: optional, a public repository is not required for this challenge]

## How I Traced My Agent with Sentry

I used sentry-sdk 3.1.0 for Python with manual instrumentation, following Sentry's manual
instrumentation guide for agents:

- each pipeline step is a trace segment (continuity.supervise, continuity.check);
- every agent run is an "invoke_agent <agent>" span (gen_ai.invoke_agent);
- every model call is a "chat qwen2.5-3b-instruct" span (gen_ai.chat) with gen_ai.usage.input_tokens, gen_ai.usage.output_tokens, cached tokens, input/output messages and finish reason;
- every tool execution is an "execute_tool <tool>" span (gen_ai.execute_tool) with arguments and result; failed calls set the span status to error and set error.type;
- the Supervisor to Checker handoff is its own span carrying the notes that were sent and the notes that arrived.

Both agents call sentry_sdk.ai.set_conversation_id() with the same session id, so the Conversations
view replays the supervisor plan, the checker's investigation and the follow-up as one session.

    sentry_sdk.init(dsn=os.environ["SENTRY_DSN"], traces_sample_rate=1.0)
    sentry_sdk.ai.set_conversation_id(conversation_id)

    with sentry_sdk.start_span(name="invoke_agent Continuity Checker", attributes={
        "sentry.op": "gen_ai.invoke_agent",
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.agent.name": "Continuity Checker",
    }):
        with sentry_sdk.start_span(name="chat qwen2.5-3b-instruct", attributes={
            "sentry.op": "gen_ai.chat",
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": "qwen2.5-3b-instruct",
            "gen_ai.usage.input_tokens": resp.input_tokens,
            "gen_ai.usage.output_tokens": resp.output_tokens,
        }):
            ...

To compare runs offline I also record every envelope the SDK emits to a local JSONL file; when
SENTRY_DSN is set the same envelopes go to Sentry.

## What the Traces Showed

### 1. How the agent performs

[FILL FROM SENTRY after sending traces: latency per agent run, tokens per model call.]

On the local CPU box one full check (supervisor + checker + follow-up) takes about 13-17 s and
4 model calls. The buggy run used 2,423 tokens and the fixed run 3,148 tokens. Cost is $0 because the
model runs locally. Almost all the time is model inference; tool calls take well under 1 ms.

### 2. What went wrong

The first version reported a continuity error between Scene 1 and Scene 2, which is not an error,
and missed the real one between Scene 2 and Scene 5. Nothing crashed: the agent span finished with
status OK. The trace showed why:

- **Broken tool calls.** Three "execute_tool read_scene" spans were red. The arguments were {"scene_number": "1"}, "2" and "5", exactly what the tool schema told the model to send, but each returned "ERROR: invalid arguments: expected 'scene_id'". The schema and the implementation disagreed on the argument name, so the checker never read a single scene.
- **Silently truncated evidence.** The only scene text that reached the checker came from search_scenes, and every hit ended with "[preview]". The preview stopped right after "Mei picks up the red umbrella and walks out into the rain, holding it over her head." The CUTAWAY that follows, which says she left her own umbrella behind, was never in any tool result.
- **Lost handoff context.** The handoff span showed notes_chars_sent = 112 but notes_chars_received = 60: the notes were cut in the middle of the second line, and the checker was not told.

So the checker answered from a partial preview and blamed the wrong scenes.

### 3. How I fixed it

- read_scene now reads the scene_number argument that its schema documents.
- read_scene and search_scenes now work on the full scene text; search returns only matching lines.
- The handoff passes the complete plan.

After the fix the trace has no tool errors, the handoff shows 112 to 112 chars, the CUTAWAY appears in
the tool results, and the checker reports scenes [2, 5] and quotes the CUTAWAY.

| | Before | After |
|---|---|---|
| read_scene errors | 3 | 0 |
| Decisive evidence reached the checker | no | yes |
| Handoff notes sent / received | 112 / 60 | 112 / 112 |
| Reported issue | scenes [1, 2] (wrong) | scenes [2, 5] (correct) |
| Total tokens | 2,423 | 3,148 |

The fix used more tokens, because the checker could finally read the scenes. Fewer tokens would not
have helped here; the problem was missing evidence, not cost.

What is still wrong: neither version catches the second planted error (Jun waits at the hospital in
Scene 3, then answers the phone at his dispatch desk in Scene 4, marked CONTINUOUS), and on a clean
control script the 3B checker reports a false positive. The traces show it reads those scenes, so this
is a reasoning limit of the small model rather than a tooling bug.

## Live traces in Sentry

Both runs were uploaded to my Sentry project **chaoluolab / continuity-desk**:

- **Before (buggy):** trace `c0a7b9c5b9ae44fb9240c5a2eb612daf`, conversation `cd-buggy-rainy_night_delivery` - https://chaoluolab.sentry.io/explore/traces/trace/c0a7b9c5b9ae44fb9240c5a2eb612daf
- **After (fixed):** trace `a8e2ccbcb50448a689f612573413c2dd`, conversation `cd-fixed-rainy_night_delivery` - https://chaoluolab.sentry.io/explore/traces/trace/a8e2ccbcb50448a689f612573413c2dd

Live-run numbers for *Rainy Night Delivery*: the buggy run had 4 failed read_scene calls, a handoff cut from 121 to 60 chars, the CUTAWAY evidence never reached the checker, and it reported scenes [1, 2]. The fixed run had 0 tool errors, a full handoff (64 to 64 chars), the CUTAWAY reached the checker, and it reported scenes [2, 5].

## Traces and Screenshots

[REQUIRED: insert real Sentry screenshots]

- [ ] Trace waterfall of the buggy run, AI Spans view, showing the red execute_tool read_scene spans
- [ ] Span details of a failed read_scene: arguments scene_number, result "expected 'scene_id'"
- [ ] search_scenes result ending in "[preview]"
- [ ] Handoff span attributes: notes sent vs received
- [ ] Trace waterfall of the fixed run
- [ ] Dashboards / AI Agents (Overview, Models, Tools), including the Tool Errors widget
- [ ] Conversations view for cd-buggy-rainy_night_delivery and cd-fixed-rainy_night_delivery

Local replays of the recorded envelopes (reference only, not a substitute for Sentry screenshots):
results/waterfall-buggy-rainy_night_delivery.png, results/waterfall-fixed-rainy_night_delivery.png.

## Bonus

- **Broken tool calls:** the red tool spans exposed the schema mismatch, which otherwise only appeared as a vague error string.
- **Conversations:** [FILL after opening the Conversations view: what the follow-up turn shows.]
- **Evidence check:** comparing tool results in the trace with the script showed that the decisive line never reached the model in the buggy run.
