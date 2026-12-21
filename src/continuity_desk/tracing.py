"""Sentry Agent Tracing setup for Continuity Desk.

Manual instrumentation following Sentry's Python manual instrumentation guide:

    invoke_agent <agent>   (sentry.op = gen_ai.invoke_agent)
      |- chat <model>      (sentry.op = gen_ai.chat)
      |- execute_tool <t>  (sentry.op = gen_ai.execute_tool)
    handoff <a> -> <b>     (custom span, sentry.op = gen_ai.handoff)

Every envelope the SDK produces is ALSO written to a local JSONL file
(traces/envelopes-<run>.jsonl) by TeeTransport, so runs can be analysed and
rendered without a Sentry account. When SENTRY_DSN is set the same envelopes
are forwarded to Sentry unchanged.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import sentry_sdk
from sentry_sdk.transport import HttpTransport, Transport

ROOT = Path(__file__).resolve().parents[2]
TRACE_DIR = ROOT / "traces"


class TeeTransport(Transport):
    """Record every envelope locally; forward to Sentry only if a DSN exists."""

    def __init__(self, options: dict[str, Any], record_path: Path, forward: bool):
        super().__init__(options)
        self.record_path = record_path
        self.record_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # The dict passed in only carries the DSN; HttpTransport needs the full SDK
        # options, so it is created lazily on first use from the live client options.
        self._forward_wanted = forward
        self._forward: HttpTransport | None = None
        self._forward_lock = threading.Lock()

    def _forwarder(self) -> HttpTransport | None:
        if not self._forward_wanted:
            return None
        if self._forward is None:
            with self._forward_lock:
                if self._forward is None:
                    opts = dict(sentry_sdk.get_client().options)
                    if not opts.get("dsn"):
                        opts["dsn"] = (self.options or {}).get("dsn")
                    self._forward = HttpTransport(opts)
        return self._forward

    def capture_envelope(self, envelope):  # type: ignore[override]
        records = []
        for item in envelope.items:
            records.append({"type": item.type, "payload": item.payload.json})
        with self._lock, self.record_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.time(), "items": records}, default=str) + "\n")
        fwd = self._forwarder()
        if fwd is not None:
            fwd.capture_envelope(envelope)

    def flush(self, timeout, callback=None):  # type: ignore[override]
        fwd = self._forwarder()
        if fwd is not None:
            fwd.flush(timeout, callback)


_STATE: dict[str, Any] = {"record_path": None, "forwarding": False}


def init_sentry(run_name: str, environment: str | None = None) -> Path:
    """Initialise Sentry once per process. Returns the local envelope log path."""
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    record_path = TRACE_DIR / f"envelopes-{run_name}.jsonl"
    if record_path.exists():
        record_path.unlink()

    holder: dict[str, Any] = {}

    sentry_sdk.init(
        dsn=dsn or "https://local@localhost/0",
        transport=holder.setdefault("t", TeeTransport({"dsn": dsn or "https://local@localhost/0"}, record_path, forward=bool(dsn))),
        traces_sample_rate=1.0,
        environment=environment or os.environ.get("SENTRY_ENVIRONMENT", "challenge"),
        release=os.environ.get("SENTRY_RELEASE", "continuity-desk@0.1.0"),
    )
    _STATE["record_path"] = record_path
    _STATE["forwarding"] = bool(dsn)
    return record_path


def forwarding_enabled() -> bool:
    return bool(_STATE["forwarding"])


def flush() -> None:
    sentry_sdk.flush(timeout=15)


def to_sentry_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert OpenAI-style chat messages to Sentry's {role, parts} format (system kept apart)."""
    out = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        if role == "tool":
            out.append({"role": "tool", "parts": [{
                "type": "tool_call_response", "id": m.get("tool_call_id"), "content": m.get("content", "")}]})
            continue
        parts: list[dict[str, Any]] = []
        if m.get("content"):
            parts.append({"type": "text", "content": m["content"]})
        for tc in m.get("tool_calls") or []:
            parts.append({
                "type": "tool_call",
                "id": tc.get("id"),
                "name": tc["function"]["name"],
                "arguments": tc["function"].get("arguments"),
            })
        out.append({"role": role, "parts": parts})
    return out


def system_text(messages: list[dict[str, Any]]) -> str | None:
    sys_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
    return "\n".join(sys_parts) if sys_parts else None
