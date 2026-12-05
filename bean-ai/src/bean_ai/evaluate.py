"""Back-test the classifier on the ledger's own recent history.

Takes the last N weeks of booked transactions, hides their counter account,
classifies them using only history *before* that window, and compares.
Only aggregate metrics are returned for the terminal; per-transaction details
go to a local CSV file.
"""

from __future__ import annotations

import csv
import datetime as dt
import time
from dataclasses import dataclass
from pathlib import Path

from .classifier import Classifier, LLM
from .config import ClassifyConfig
from .csv_importer import RawTxn
from .index import HistoryIndex
from .ledger import CATEGORY_ROOTS, root


@dataclass
class EvalSummary:
    total: int
    correct: int
    rule: int
    rule_correct: int
    llm: int
    llm_correct: int
    fallback: int
    flagged: int
    unflagged_correct: int
    seconds: float
    window_start: dt.date | None

    def lines(self) -> list[str]:
        pct = lambda a, b: f"{(100 * a / b):.1f}%" if b else "n/a"  # noqa: E731
        unflagged = self.total - self.flagged
        return [
            f"window start:          {self.window_start}",
            f"transactions:          {self.total}",
            f"accuracy:              {pct(self.correct, self.total)}",
            f"rule hits:             {self.rule} ({pct(self.rule, self.total)}), accuracy {pct(self.rule_correct, self.rule)}",
            f"llm:                   {self.llm}, accuracy {pct(self.llm_correct, self.llm)}",
            f"fallback:              {self.fallback}",
            f"low confidence (!):    {self.flagged} ({pct(self.flagged, self.total)})",
            f"accuracy w/o '!':      {pct(self.unflagged_correct, unflagged)}",
            f"time:                  {self.seconds:.1f}s ({(self.seconds / self.total if self.total else 0):.2f}s/txn)",
        ]


def eval_cases(index: HistoryIndex, weeks: int, sources: set[str] | None):
    """(window_start, [(RawTxn, true_account)]) for 2-posting funding->category txns."""
    if not index.records:
        return None, []
    end = max(r.date for r in index.records)
    start = end - dt.timedelta(weeks=weeks)
    cases = []
    for r in index.records:
        if r.date <= start or len(r.postings) != 2:
            continue
        src = r.funding_account()
        if src is None or (sources and src not in sources):
            continue
        truth = r.label_for(src)
        if truth is None or root(truth) not in CATEGORY_ROOTS:
            continue
        amt = dict(r.postings)[src]
        cases.append((RawTxn(r.date, amt, "", r.payee, r.narration, src, 0), truth))
    return start + dt.timedelta(days=1), cases


def run_eval(
    index: HistoryIndex,
    cfg: ClassifyConfig,
    llm: LLM | None,
    model: str,
    weeks: int,
    details_path: Path,
    sources: set[str] | None = None,
) -> EvalSummary:
    start, cases = eval_cases(index, weeks, sources)
    hist = index.filtered(start) if start else index
    clf = Classifier(hist, cfg, llm, model)
    t0 = time.monotonic()
    results = clf.classify([c[0] for c in cases])
    seconds = time.monotonic() - t0

    s = EvalSummary(len(cases), 0, 0, 0, 0, 0, 0, 0, 0, seconds, start)
    details_path.parent.mkdir(parents=True, exist_ok=True)
    with open(details_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "source", "payee", "narration", "amount", "truth", "predicted",
                    "method", "confidence", "flagged", "correct"])
        for (txn, truth), res in zip(cases, results):
            ok = res.account == truth
            s.correct += ok
            if res.method == "rule":
                s.rule += 1
                s.rule_correct += ok
            elif res.method == "llm":
                s.llm += 1
                s.llm_correct += ok
            else:
                s.fallback += 1
            s.flagged += res.flagged
            s.unflagged_correct += ok and not res.flagged
            w.writerow([txn.date, txn.source_account, txn.payee, txn.narration, txn.amount,
                        truth, res.account, res.method, f"{res.confidence:.2f}",
                        int(res.flagged), int(ok)])
    return s
