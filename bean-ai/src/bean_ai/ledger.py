"""Read the user's ledger (locally) into history records and the account list."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from beancount import loader
from beancount.core import data

FUNDING_ROOTS = ("Assets", "Liabilities")
CATEGORY_ROOTS = ("Expenses", "Income")


def root(account: str) -> str:
    return account.split(":", 1)[0]


@dataclass(frozen=True)
class Record:
    """One historical transaction, reduced to what classification needs."""

    date: dt.date
    payee: str
    narration: str
    postings: tuple[tuple[str, Decimal], ...]  # (account, units number)

    @property
    def text(self) -> str:
        return make_text(self.payee, self.narration)

    def label_for(self, source: str | None = None) -> str | None:
        """The account this transaction was booked to, seen from `source`.

        Prefers an Expenses/Income posting; for pure transfers (e.g. a credit
        card repayment) falls back to the largest counter posting.
        """
        others = [(a, n) for a, n in self.postings if a != source]
        if not others:
            return None
        cats = [p for p in others if root(p[0]) in CATEGORY_ROOTS]
        pool = cats or others
        if not cats and source is None:
            pos = [p for p in pool if p[1] > 0]
            pool = pos or pool
        return max(pool, key=lambda p: abs(p[1]))[0]

    def funding_account(self) -> str | None:
        funds = [p for p in self.postings if root(p[0]) in FUNDING_ROOTS]
        if len(funds) != 1:
            return None
        return funds[0][0]


_ws = re.compile(r"\s+")


def normalize(s: str) -> str:
    return _ws.sub(" ", (s or "").strip().lower())


def make_text(payee: str, narration: str) -> str:
    return f"{(payee or '').strip()} | {(narration or '').strip()}"


@dataclass
class Ledger:
    entries: list
    errors: list
    options: dict

    @property
    def open_accounts(self) -> list[str]:
        """Accounts opened and not closed (as of the ledger's end)."""
        opened: dict[str, data.Open] = {}
        closed: set[str] = set()
        for e in self.entries:
            if isinstance(e, data.Open):
                opened[e.account] = e
            elif isinstance(e, data.Close):
                closed.add(e.account)
        return sorted(a for a in opened if a not in closed)

    def records(self) -> list[Record]:
        out = []
        for e in self.entries:
            if not isinstance(e, data.Transaction):
                continue
            postings = tuple(
                (p.account, p.units.number if p.units and p.units.number is not None else Decimal(0))
                for p in e.postings
            )
            if len(postings) < 2:
                continue
            out.append(Record(e.date, e.payee or "", e.narration or "", postings))
        return out


def load_ledger(path: str | Path) -> Ledger:
    entries, errors, options = loader.load_file(str(path))
    return Ledger(entries, errors, options)
