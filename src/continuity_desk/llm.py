"""Minimal OpenAI-compatible chat client (stdlib only) for a local llama.cpp server."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

DEFAULT_BASE_URL = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:8091/v1")
DEFAULT_MODEL = os.environ.get("LLM_MODEL", "qwen2.5-3b-instruct")


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[dict[str, Any]]
    finish_reason: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    response_model: str
    response_id: str
    latency_s: float
    raw_message: dict[str, Any] = field(default_factory=dict)


class LocalLLM:
    provider = "llama.cpp"

    def __init__(self, base_url: str = DEFAULT_BASE_URL, model: str = DEFAULT_MODEL, timeout: float = 3600.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             max_tokens: int = 400, temperature: float = 0.0, seed: int = 42,
             tool_choice: str = "auto", grammar: str | None = None) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "seed": seed,
            # Penalise repetition: without it the 3B model can fall into list loops.
            "frequency_penalty": float(os.environ.get("LLM_FREQUENCY_PENALTY", "0.5")),
        }
        if grammar:
            body["grammar"] = grammar
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read())
        latency = time.perf_counter() - t0
        choice = data["choices"][0]
        message = choice.get("message") or {}
        usage = data.get("usage") or {}
        return LLMResponse(
            content=message.get("content") or "",
            tool_calls=message.get("tool_calls") or [],
            finish_reason=choice.get("finish_reason") or "",
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            cached_tokens=int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
            response_model=self.model,
            response_id=data.get("id") or "",
            latency_s=latency,
            raw_message=message,
        )


def server_available(base_url: str = DEFAULT_BASE_URL) -> bool:
    try:
        root = base_url.rstrip("/")
        if root.endswith("/v1"):
            root = root[:-3]
        with urllib.request.urlopen(root + "/health", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False
