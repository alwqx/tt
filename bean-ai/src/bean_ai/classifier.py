"""Rule-first, retrieval-augmented classification with a local LLM."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from .config import ClassifyConfig
from .csv_importer import RawTxn
from .index import HistoryIndex, embed_texts
from .ledger import CATEGORY_ROOTS, make_text, normalize, root
from .ollama import ModelNotFound

log = logging.getLogger(__name__)

MAX_CONSECUTIVE_FAILURES = 3


class LLM(Protocol):
    def chat_json(self, model: str, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]: ...
    def embed(self, model: str, texts: list[str]) -> list[list[float]]: ...


@dataclass
class Classified:
    txn: RawTxn
    account: str
    confidence: float
    method: str  # rule | llm | fallback
    flagged: bool


SYSTEM_PROMPT = """You are a bookkeeping assistant for a personal beancount ledger.
For each new transaction, choose the counter account it should be booked to.
Rules:
- Pick exactly one account from the allowed list (the JSON schema enforces it).
- Follow how the owner booked similar transactions in the past; those examples are the strongest signal.
- Negative amount = money left the source account (usually an Expenses:* account). Positive = money came in (usually Income:* or a refund to the same Expenses:* account).
- confidence is your probability (0..1) that the account is what the owner would choose. Use < 0.8 when the examples disagree or nothing similar exists.
Return one result per transaction id."""


def build_schema(accounts: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "account": {"type": "string", "enum": accounts},
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    },
                    "required": ["id", "account", "confidence"],
                },
            }
        },
        "required": ["results"],
    }


def validate_llm_output(
    out: Any, ids: list[int], allowed: set[str]
) -> dict[int, tuple[str, float]]:
    """Keep only well-formed results for requested ids with an allowed account.

    Anything the model invents (unknown id, account not opened, bad confidence)
    is dropped, and the caller falls back for those transactions.
    """
    result: dict[int, tuple[str, float]] = {}
    if not isinstance(out, dict) or not isinstance(out.get("results"), list):
        return result
    wanted = set(ids)
    for item in out["results"]:
        if not isinstance(item, dict):
            continue
        i, acct, conf = item.get("id"), item.get("account"), item.get("confidence")
        if isinstance(i, bool) or not isinstance(i, int) or i not in wanted or i in result:
            continue
        if not isinstance(acct, str) or acct not in allowed:
            continue
        if isinstance(conf, bool) or not isinstance(conf, (int, float)):
            continue
        result[i] = (acct, min(max(float(conf), 0.0), 1.0))
    return result


class Classifier:
    def __init__(
        self,
        index: HistoryIndex,
        cfg: ClassifyConfig,
        llm: LLM | None,
        model: str,
    ):
        self.index = index
        self.cfg = cfg
        self.llm = llm
        self.model = model
        self.accounts = list(index.accounts)
        self._rules: dict[str | None, dict[str, Counter]] = {}
        self._by_text = index.records_by_text()
        self._failures = 0  # consecutive failed LLM calls
        self._fallback_counts: Counter | None = None

    # ---- rules ----------------------------------------------------------
    def _table(self, source: str | None) -> dict[str, Counter]:
        if source not in self._rules:
            self._rules[source] = self.index.payee_labels(source)
        return self._rules[source]

    def rule_match(self, t: RawTxn) -> str | None:
        key = normalize(t.payee) or normalize(t.narration)
        c = self._table(t.source_account).get(key)
        if not c:
            return None
        acct, n = c.most_common(1)[0]
        total = sum(c.values())
        if total < self.cfg.rule_min_count or n / total < self.cfg.rule_min_ratio:
            return None
        if acct not in self.accounts or acct == t.source_account:
            return None
        return acct

    # ---- retrieval ------------------------------------------------------
    def examples(self, t: RawTxn, qvec: np.ndarray | None) -> list[str]:
        lines = []
        if qvec is None:
            return lines
        for text, sim in self.index.similar(qvec, self.cfg.top_k):
            recs = self._by_text.get(text, [])
            labels = Counter(r.label_for(t.source_account) for r in recs)
            labels.pop(None, None)
            if not labels:
                continue
            last = max(recs, key=lambda r: r.date)
            amt = next((n for a, n in last.postings if a == last.label_for(t.source_account)), None)
            booked = ", ".join(f"{a} x{n}" for a, n in labels.most_common(3))
            lines.append(f"- {text} | amount {amt} | booked to: {booked} (similarity {sim:.2f})")
        return lines

    def fallback_account(self, t: RawTxn, qvec: np.ndarray | None) -> str:
        if qvec is not None:
            for text, _ in self.index.similar(qvec, self.cfg.top_k):
                for r in self._by_text.get(text, []):
                    a = r.label_for(t.source_account)
                    if a in self.accounts and a != t.source_account:
                        return a
        want = "Expenses" if t.amount < 0 else "Income"
        if self._fallback_counts is None:
            self._fallback_counts = Counter(
                a for a in (r.label_for(None) for r in self.index.records) if a
            )
        for a, _ in self._fallback_counts.most_common():
            if root(a) == want and a in self.accounts:
                return a
        cands = [a for a in self.accounts if root(a) == want] or [
            a for a in self.accounts if a != t.source_account
        ]
        return cands[0]

    # ---- main -----------------------------------------------------------
    def classify(self, txns: list[RawTxn]) -> list[Classified]:
        results: list[Classified | None] = [None] * len(txns)
        pending: list[int] = []
        for i, t in enumerate(txns):
            acct = self.rule_match(t)
            if acct:
                results[i] = Classified(t, acct, 1.0, "rule", False)
            else:
                pending.append(i)

        qvecs: dict[int, np.ndarray] = {}
        if pending and self.llm is not None and self.index.embed_model and self.index.vectors.size:
            vecs = embed_texts(
                self.llm, self.index.embed_model,
                [make_text(txns[i].payee, txns[i].narration) for i in pending],
            )
            qvecs = dict(zip(pending, vecs))

        bs = max(1, self.cfg.batch_size)
        for start in range(0, len(pending), bs):
            batch = pending[start : start + bs]
            got = self._llm_batch(txns, batch, qvecs)
            missing = [i for i in batch if i not in got]
            if missing and len(batch) > 1:
                for i in missing:  # retry individually before giving up
                    got.update(self._llm_batch(txns, [i], qvecs))
            for i in batch:
                t = txns[i]
                if i in got:
                    acct, conf = got[i]
                    results[i] = Classified(t, acct, conf, "llm", conf < self.cfg.confidence_threshold)
                else:
                    acct = self.fallback_account(t, qvecs.get(i))
                    results[i] = Classified(t, acct, 0.0, "fallback", True)
        return [r for r in results if r is not None]

    def _llm_batch(self, txns, batch, qvecs) -> dict[int, tuple[str, float]]:
        if self.llm is None or not batch:
            return {}
        sources = {txns[i].source_account for i in batch}
        allowed = [a for a in self.accounts if a not in sources]
        parts = []
        for i in batch:
            t = txns[i]
            ex = self.examples(t, qvecs.get(i)) or ["- (no similar history)"]
            parts.append(
                f"### id {i}\nsource account: {t.source_account}\n"
                f"date: {t.date}  amount: {t.amount} {t.currency}\n"
                f"payee: {t.payee or '-'}\nnarration: {t.narration or '-'}\n"
                "similar past transactions:\n" + "\n".join(ex)
            )
        hint = ", ".join(sorted({root(a) for a in allowed if root(a) in CATEGORY_ROOTS}))
        user = (
            f"Classify these {len(batch)} transactions (typical targets: {hint} accounts).\n\n"
            + "\n\n".join(parts)
        )
        try:
            out = self.llm.chat_json(self.model, SYSTEM_PROMPT, user, build_schema(allowed))
        except ModelNotFound:
            raise  # misconfigured model name: stop instead of silently falling back
        except Exception as e:  # noqa: BLE001 - any other model failure -> fallback
            self._failures += 1
            log.warning("LLM call failed for %d txns: %s", len(batch), e)
            if self._failures >= MAX_CONSECUTIVE_FAILURES:
                log.warning("%d consecutive LLM failures; using fallback for the remaining "
                            "transactions (all flagged '!')", self._failures)
                self.llm = None
            return {}
        self._failures = 0
        return validate_llm_output(out, batch, set(allowed))
