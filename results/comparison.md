# Before/after comparison (from recorded Sentry envelopes)

| Script | Profile | Model calls | Input tok | Output tok | Total tok | Tool calls | Tool errors | Evidence reached agent | Handoff chars sent -> received | Reported scene pairs | Expected | Wall s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| rainy_night_delivery | buggy | 4 | 2233 | 190 | 2423 | 5 | 3 | left her own behind: NO | 112 -> 60 | [(1, 2)] | [(2, 5), (3, 4)] | 14.4 |
| rainy_night_delivery | fixed | 4 | 2912 | 236 | 3148 | 7 | 0 | left her own behind: yes | 112 -> 112 | [(2, 5)] | [(2, 5), (3, 4)] | 15.89 |
| lantern_festival | buggy | 4 | 2080 | 234 | 2314 | 6 | 4 | n/a | 61 -> 60 | [(1, 2)] | [] | 14.29 |
| lantern_festival | fixed | 4 | 2330 | 199 | 2529 | 6 | 0 | n/a | 61 -> 61 | [(2, 4)] | [] | 13.08 |


## Live Sentry upload (Dec 21, 2026)

Both *Rainy Night Delivery* runs were sent to the live Sentry project **chaoluolab / continuity-desk**
(organization `chaoluolab`, project `continuity-desk`) with `SENTRY_DSN` supplied only as an environment variable.
The DSN is not stored in this repository.

Project: https://chaoluolab.sentry.io/

| Profile | Trace ID | Conversation ID | Trace link |
|---|---|---|---|
| buggy | `c0a7b9c5b9ae44fb9240c5a2eb612daf` | `cd-buggy-rainy_night_delivery` | https://chaoluolab.sentry.io/explore/traces/trace/c0a7b9c5b9ae44fb9240c5a2eb612daf |
| fixed | `a8e2ccbcb50448a689f612573413c2dd` | `cd-fixed-rainy_night_delivery` | https://chaoluolab.sentry.io/explore/traces/trace/a8e2ccbcb50448a689f612573413c2dd |

The SDK streams spans (span envelopes), so these runs have trace IDs rather than separate transaction event IDs.

Live-run metrics (*Rainy Night Delivery*, with follow-up):

| | buggy (live) | fixed (live) |
|---|---|---|
| Model calls | 4 | 4 |
| Input / output tokens | 2,285 / 205 | 2,789 / 227 |
| Total tokens | 2,490 | 3,016 |
| Tool calls | 6 | 6 |
| Tool errors (read_scene) | 4 | 0 |
| Decisive evidence ("left her own behind") reached the checker | no | yes |
| Handoff chars sent -> received | 121 -> 60 (truncated) | 64 -> 64 (full) |
| Reported scene pairs | [1, 2] (wrong) | [2, 5], quoting the CUTAWAY (correct) |

The before/after pattern matches the earlier local recording above. The exact counts differ slightly because the
3B model's plan and tool choices vary between runs (4 failed read_scene calls instead of 3; handoff notes of
121 and 64 chars instead of 112). The *Lantern Festival* control runs were not repeated live because the box CPU
was heavily loaded; their rows above are from the earlier local recording.
