from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from bean_ai.config import load_config
from bean_ai.ledger import load_ledger

FIX = Path(__file__).parent / "fixtures"


class FakeLLM:
    """Deterministic stand-in for Ollama: hashed bag-of-chars embeddings and a
    scripted chat reply. Records every call so tests can assert on them."""

    def __init__(self, reply=None):
        self.reply = reply
        self.chat_calls = []
        self.embed_calls = []

    def embed(self, model, texts):
        self.embed_calls.append((model, list(texts)))
        out = []
        for t in texts:
            v = [0.0] * 64
            for ch in t:
                v[int(hashlib.md5(ch.encode()).hexdigest(), 16) % 64] += 1.0
            out.append(v)
        return out

    def chat_json(self, model, system, user, schema):
        self.chat_calls.append({"model": model, "user": user, "schema": schema})
        if callable(self.reply):
            return self.reply(user, schema)
        return self.reply


@pytest.fixture
def fixdir(tmp_path):
    d = tmp_path / "fx"
    shutil.copytree(FIX, d)
    return d


@pytest.fixture
def cfg(fixdir):
    return load_config(fixdir / "config.yaml")


@pytest.fixture
def ledger(cfg):
    return load_ledger(cfg.ledger)
