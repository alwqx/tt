"""Generic CSV importer driven by a YAML column mapping (beangulp-compatible)."""

from __future__ import annotations

import csv
import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

import beangulp
from beancount.core import amount, data, flags

from .config import SourceConfig


@dataclass
class RawTxn:
    """A parsed statement row, before classification."""

    date: dt.date
    amount: Decimal  # signed from the *source account's* point of view
    currency: str
    payee: str
    narration: str
    source_account: str
    lineno: int


class ParseError(ValueError):
    pass


_num_clean = re.compile(r"[,\s¥$€£￥]|CNY|RMB|USD", re.IGNORECASE)


def parse_amount(text: str) -> Decimal:
    s = _num_clean.sub("", (text or "").strip())
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1]
    try:
        value = Decimal(s)
    except InvalidOperation as e:
        raise ParseError(f"bad amount {text!r}") from e
    return -value if neg else value


def parse_date(text: str, fmt: str) -> dt.date:
    text = (text or "").strip()
    try:
        return dt.datetime.strptime(text, fmt).date()
    except ValueError:
        # tolerate a trailing time when only a date format is configured
        try:
            return dt.datetime.strptime(text.split()[0], fmt).date()
        except (ValueError, IndexError) as e:
            raise ParseError(f"bad date {text!r} for format {fmt!r}") from e


def read_rows(path: str | Path, src: SourceConfig) -> list[RawTxn]:
    cols = src.columns
    out: list[RawTxn] = []
    with open(path, encoding=src.encoding, newline="") as f:
        for _ in range(src.skip_rows):
            next(f, None)
        reader = csv.DictReader(f, delimiter=src.delimiter)
        if reader.fieldnames:
            reader.fieldnames = [h.strip().lstrip("﻿") for h in reader.fieldnames]
        missing = [v for v in cols.values() if v not in (reader.fieldnames or [])]
        if missing:
            raise ParseError(f"{path}: CSV header lacks columns {missing}")
        for row in reader:
            lineno = reader.line_num + src.skip_rows
            row = {k: (v or "").strip() for k, v in row.items() if k is not None}
            if not any(row.values()):
                continue
            if src.filter_column and row.get(src.filter_column) in src.skip_values:
                continue
            raw_amt = parse_amount(row[cols["amount"]])
            if "direction" in cols and src.direction_values:
                d = row.get(cols["direction"], "")
                if d in src.direction_values.get("expense", []):
                    signed = -abs(raw_amt)
                elif d in src.direction_values.get("income", []):
                    signed = abs(raw_amt)
                else:
                    continue
            elif src.amount_sign == "expense_positive":
                signed = -raw_amt
            else:
                signed = raw_amt
            if signed == 0:
                continue
            out.append(
                RawTxn(
                    date=parse_date(row[cols["date"]], src.date_format),
                    amount=signed,
                    currency=row.get(cols.get("currency", ""), "") or src.currency,
                    payee=row.get(cols.get("payee", ""), ""),
                    narration=row.get(cols.get("narration", ""), ""),
                    source_account=src.account,
                    lineno=lineno,
                )
            )
    return out


class GenericCsvImporter(beangulp.Importer):
    """beangulp importer: yields single-posting transactions (counter side
    left open), so it can also be plugged into a stock beangulp workflow."""

    def __init__(self, src: SourceConfig):
        self.src = src

    @property
    def name(self) -> str:
        return f"bean_ai.csv.{self.src.name}"

    def identify(self, filepath: str) -> bool:
        if not filepath.lower().endswith(".csv"):
            return False
        if self.src.filename_pattern:
            return re.search(self.src.filename_pattern, Path(filepath).name) is not None
        try:
            read_rows(filepath, self.src)
            return True
        except (ParseError, UnicodeDecodeError, KeyError):
            return False

    def account(self, filepath: str) -> str:
        return self.src.account

    def extract(self, filepath: str, existing: data.Entries) -> data.Entries:
        entries = []
        for r in read_rows(filepath, self.src):
            meta = data.new_metadata(filepath, r.lineno)
            posting = data.Posting(
                r.source_account, amount.Amount(r.amount, r.currency), None, None, None, None
            )
            entries.append(
                data.Transaction(
                    meta, r.date, flags.FLAG_OKAY, r.payee or None, r.narration,
                    data.EMPTY_SET, data.EMPTY_SET, [posting],
                )
            )
        return entries
