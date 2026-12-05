"""Minimal client for a *local* Ollama server.

Uses only the standard library. Proxies are explicitly disabled (an
``HTTP_PROXY`` env var must never route ledger data elsewhere), and the host is
re-validated with ``check_local_host`` on construction.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from .config import OllamaConfig, check_local_host


class OllamaError(RuntimeError):
    pass


class ModelNotFound(OllamaError):
    pass


class OllamaClient:
    def __init__(self, cfg: OllamaConfig):
        check_local_host(cfg.host)
        self.cfg = cfg
        self.base = cfg.host.rstrip("/")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(req, timeout=self.cfg.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if e.code == 404 and "not found" in body:
                raise ModelNotFound(body) from e
            raise OllamaError(f"ollama {path} HTTP {e.code}: {body[:300]}") from e
        except urllib.error.URLError as e:
            raise OllamaError(f"cannot reach ollama at {self.base}: {e.reason}") from e

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        out = self._post("/api/embed", {"model": model, "input": texts})
        return out["embeddings"]

    def chat_json(
        self, model: str, system: str, user: str, schema: dict[str, Any]
    ) -> dict[str, Any]:
        """Structured-output chat: temperature 0, thinking off, JSON schema."""
        out = self._post(
            "/api/chat",
            {
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "format": schema,
                "stream": False,
                "think": False,
                "options": {"temperature": 0, "num_ctx": self.cfg.num_ctx},
            },
        )
        content = out.get("message", {}).get("content", "")
        try:
            return json.loads(content)
        except json.JSONDecodeError as e:
            raise OllamaError(f"model returned non-JSON output: {content[:200]!r}") from e
