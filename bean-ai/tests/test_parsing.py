import datetime as dt
from decimal import Decimal

import pytest

from bean_ai.csv_importer import GenericCsvImporter, ParseError, parse_amount, read_rows


@pytest.mark.parametrize("text,value", [
    ("35.00", "35.00"), ("-36.00", "-36.00"), ("20,000.00", "20000.00"),
    ("¥ 12.5", "12.5"), ("(8.00)", "-8.00"), ("1.23 CNY", "1.23"),
])
def test_parse_amount(text, value):
    assert parse_amount(text) == Decimal(value)


def test_parse_amount_bad():
    with pytest.raises(ParseError):
        parse_amount("abc")


def test_credit_card_rows(cfg, fixdir):
    rows = read_rows(fixdir / "credit_card.csv", cfg.sources["demo_cc"])
    assert len(rows) == 7  # 交易关闭 row filtered
    first = rows[0]
    assert first.date == dt.date(2024, 7, 1)
    assert first.amount == Decimal("-35.00")  # spending is negative for the card
    assert first.payee == "星巴克" and first.narration == "拿铁"
    assert first.source_account == "Liabilities:CreditCard:Demo"
    refund = [r for r in rows if r.narration == "退货退款"][0]
    assert refund.amount == Decimal("36.00")


def test_bank_gbk_with_direction(cfg, fixdir):
    rows = read_rows(fixdir / "bank_gbk.csv", cfg.sources["demo_bank"])
    assert [r.narration for r in rows] == ["工资", "交通卡充值", "结息"]  # 其他 skipped
    assert rows[0].amount == Decimal("20000.00")
    assert rows[1].amount == Decimal("-100.00")
    assert rows[0].date == dt.date(2024, 7, 10)


def test_missing_column_raises(cfg, fixdir):
    p = fixdir / "bad.csv"
    p.write_text("foo,bar\n1,2\n", encoding="utf-8")
    with pytest.raises(ParseError):
        read_rows(p, cfg.sources["demo_cc"])


def test_beangulp_importer(cfg, fixdir):
    imp = GenericCsvImporter(cfg.sources["demo_cc"])
    path = str(fixdir / "credit_card.csv")
    assert imp.identify(path)
    assert not imp.identify(str(fixdir / "bank_gbk.csv"))
    assert imp.account(path) == "Liabilities:CreditCard:Demo"
    entries = imp.extract(path, [])
    assert len(entries) == 7
    assert entries[0].postings[0].units.number == Decimal("-35.00")


def test_ledger_records_and_accounts(ledger):
    accts = ledger.open_accounts
    assert "Expenses:Food:Coffee" in accts
    assert "Expenses:Misc:Old" not in accts  # closed
    recs = ledger.records()
    assert len(recs) == 113
    salary = next(r for r in recs if r.narration == "工资")
    assert salary.label_for("Assets:Bank:Demo") == "Income:Salary"
    repay = next(r for r in recs if r.narration == "信用卡还款")
    assert repay.label_for("Assets:Bank:Demo") == "Liabilities:CreditCard:Demo"
    assert repay.label_for("Liabilities:CreditCard:Demo") == "Assets:Bank:Demo"
