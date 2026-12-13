"""Ways to ask a model for a pick. Each backend takes (system, prompt) and returns text.

- llm:    Simon Willison's `llm` CLI, as set up on the Azure VM (e.g. -m oss).
- mlx:    a local model on Apple Silicon through mlx-lm (e.g. the Qwen3.5-4B Elms uses).
- openai: any OpenAI-compatible chat endpoint, such as `mlx_lm.server` on localhost.
- fake:   a deterministic stand-in for tests.
"""

from __future__ import annotations

import os
import subprocess
from typing import Protocol

import requests


class Backend(Protocol):
    name: str

    def complete(self, system: str, prompt: str) -> str: ...


class LLMCli:
    def __init__(self, model: str, reasoning_effort: str | None = None) -> None:
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.name = f"llm:{model}"

    def complete(self, system: str, prompt: str) -> str:
        cmd = ["llm", "-m", self.model, "-R", "-s", system]
        if self.reasoning_effort:
            cmd += ["-o", "reasoning_effort", self.reasoning_effort]
        cmd.append(prompt)
        out = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
        if out.returncode != 0:
            raise RuntimeError(out.stderr.strip()[-500:])
        return out.stdout


class MLX:
    def __init__(self, model: str, max_tokens: int = 400) -> None:
        from mlx_lm import generate, load  # Apple Silicon only; imported lazily

        self._generate = generate
        self.model_id = model
        self.model, self.tokenizer = load(model)
        self.max_tokens = max_tokens
        self.name = f"mlx:{model}"

    def complete(self, system: str, prompt: str) -> str:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        try:
            text = self.tokenizer.apply_chat_template(
                messages, add_generation_prompt=True, tokenize=False, enable_thinking=False
            )
        except TypeError:
            text = self.tokenizer.apply_chat_template(messages, add_generation_prompt=True, tokenize=False)
        return self._generate(self.model, self.tokenizer, prompt=text, max_tokens=self.max_tokens)


class OpenAICompatible:
    def __init__(self, model: str, base_url: str = "http://127.0.0.1:8080/v1") -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.name = f"openai:{model}"

    def complete(self, system: str, prompt: str) -> str:
        headers = {}
        if key := os.environ.get("FORECASTER_API_KEY"):
            headers["Authorization"] = f"Bearer {key}"
        resp = requests.post(
            f"{self.base_url}/chat/completions",
            json={
                "model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "temperature": 0,
                "max_tokens": 400,
            },
            headers=headers,
            timeout=300,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]


class Fake:
    """Answers with a fixed probability, or with whatever `reply` returns for the prompt."""

    def __init__(self, reply=None) -> None:
        self.reply = reply or (lambda system, prompt: '{"home_win_prob": 0.6, "reason": "home field"}')
        self.name = "fake"

    def complete(self, system: str, prompt: str) -> str:
        return self.reply(system, prompt)


def make(backend: str, model: str, **kw) -> Backend:
    if backend == "llm":
        return LLMCli(model, reasoning_effort=kw.get("reasoning_effort"))
    if backend == "mlx":
        return MLX(model)
    if backend == "openai":
        return OpenAICompatible(model, base_url=kw.get("base_url") or "http://127.0.0.1:8080/v1")
    if backend == "fake":
        return Fake()
    raise ValueError(f"unknown backend {backend!r}")
