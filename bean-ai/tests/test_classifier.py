import datetime as dt
from decimal import Decimal

from bean_ai.classifier import Classifier, build_schema, validate_llm_output
from bean_ai.csv_importer import RawTxn
from bean_ai.index import HistoryIndex

from conftest import FakeLLM

CC = "Liabilities:CreditCard:Demo"


def txn(payee, narration, amount="-10.00", src=CC):
    return RawTxn(dt.date(2024, 7, 1), Decimal(amount), "CNY", payee, narration, src, 1)


def make(ledger, cfg, llm):
    idx = HistoryIndex.build(ledger, llm, "bge-m3" if llm else None)
    return Classifier(idx, cfg.classify, llm, cfg.ollama.model)


# ---- rules -------------------------------------------------------------
def test_rule_hit_skips_llm(ledger, cfg):
    llm = FakeLLM(reply={"results": []})
    clf = make(ledger, cfg, llm)
    [r] = clf.classify([txn("星巴克", "随便")])
    assert (r.account, r.method, r.flagged, r.confidence) == ("Expenses:Food:Coffee", "rule", False, 1.0)
    assert llm.chat_calls == []


def test_rule_is_case_and_space_insensitive(ledger, cfg):
    clf = make(ledger, cfg, None)
    assert clf.rule_match(txn("  apple ", "")) == "Expenses:Digital:Subscriptions"


def test_ambiguous_payee_not_a_rule(ledger, cfg):
    clf = make(ledger, cfg, None)
    assert clf.rule_match(txn("京东", "键盘")) is None  # Electronics x2, Home x1


def test_rule_uses_narration_when_no_payee(ledger, cfg):
    clf = make(ledger, cfg, None)
    # bank-side repayment: counter account is the credit card
    assert clf.rule_match(txn("", "信用卡还款", "-3000", "Assets:Bank:Demo")) == CC


def test_rule_min_count(ledger, cfg):
    cfg.classify.rule_min_count = 1000
    clf = make(ledger, cfg, None)
    assert clf.rule_match(txn("星巴克", "")) is None


# ---- LLM output validation ----------------------------------------------
ALLOWED = {"Expenses:Food:Coffee", "Expenses:Transport:Taxi"}


def test_validate_good():
    out = {"results": [{"id": 3, "account": "Expenses:Food:Coffee", "confidence": 0.93}]}
    assert validate_llm_output(out, [3], ALLOWED) == {3: ("Expenses:Food:Coffee", 0.93)}


def test_validate_drops_invented_account_and_ids():
    out = {"results": [
        {"id": 1, "account": "Expenses:Made:Up", "confidence": 0.99},
        {"id": 9, "account": "Expenses:Food:Coffee", "confidence": 0.9},
        {"id": 2, "account": "Expenses:Transport:Taxi", "confidence": "high"},
        {"id": True, "account": "Expenses:Transport:Taxi", "confidence": 0.9},
        "garbage",
    ]}
    assert validate_llm_output(out, [1, 2], ALLOWED) == {}


def test_validate_clamps_and_dedupes():
    out = {"results": [
        {"id": 1, "account": "Expenses:Food:Coffee", "confidence": 7},
        {"id": 1, "account": "Expenses:Transport:Taxi", "confidence": 0.5},
    ]}
    assert validate_llm_output(out, [1], ALLOWED) == {1: ("Expenses:Food:Coffee", 1.0)}


def test_validate_non_dict():
    assert validate_llm_output(["x"], [1], ALLOWED) == {}
    assert validate_llm_output({"results": "x"}, [1], ALLOWED) == {}


def test_schema_restricts_accounts():
    s = build_schema(["A:B", "C:D"])
    item = s["properties"]["results"]["items"]
    assert item["properties"]["account"]["enum"] == ["A:B", "C:D"]
    assert set(item["required"]) == {"id", "account", "confidence"}


# ---- LLM path -------------------------------------------------------------
def test_llm_path_and_low_confidence_flag(ledger, cfg):
    def reply(user, schema):
        allowed = schema["properties"]["results"]["items"]["properties"]["account"]["enum"]
        assert CC not in allowed  # source account never offered
        assert "Expenses:Misc:Old" not in allowed  # closed accounts never offered
        res = []
        for block in user.split("### id ")[1:]:
            i = int(block.split("\n", 1)[0])
            if "瑞幸" in block:
                res.append({"id": i, "account": "Expenses:Food:Coffee", "confidence": 0.95})
            else:
                res.append({"id": i, "account": "Expenses:Shopping:Electronics", "confidence": 0.55})
        return {"results": res}

    llm = FakeLLM(reply=reply)
    clf = make(ledger, cfg, llm)
    a, b = clf.classify([txn("瑞幸咖啡", "生椰拿铁"), txn("京东", "机械键盘")])
    assert (a.account, a.method, a.flagged) == ("Expenses:Food:Coffee", "llm", False)
    assert (b.account, b.method, b.flagged) == ("Expenses:Shopping:Electronics", "llm", True)
    prompt = llm.chat_calls[0]["user"]
    assert "similar past transactions" in prompt and "booked to:" in prompt
    assert llm.chat_calls[0]["model"] == "qwen3.6:27b"


def test_invalid_llm_output_falls_back_and_flags(ledger, cfg):
    llm = FakeLLM(reply={"results": [{"id": 0, "account": "Expenses:Hallucinated", "confidence": 1}]})
    clf = make(ledger, cfg, llm)
    [r] = clf.classify([txn("京东", "键盘")])
    assert r.method == "fallback" and r.flagged and r.confidence == 0.0
    assert r.account in ledger.open_accounts
    assert len(llm.chat_calls) == 1  # single-item batch: no extra retry


def test_llm_exception_falls_back(ledger, cfg):
    def boom(user, schema):
        raise RuntimeError("model crashed")
    clf = make(ledger, cfg, FakeLLM(reply=boom))
    [r] = clf.classify([txn("全新商户", "未知", "50.00")])  # positive => income-like
    assert r.method == "fallback" and r.flagged
    assert r.account in ledger.open_accounts


def test_batches_and_partial_retry(ledger, cfg):
    cfg.classify.batch_size = 3
    seen = []

    def reply(user, schema):
        ids = [int(b.split("\n", 1)[0]) for b in user.split("### id ")[1:]]
        seen.append(ids)
        # in batch mode, answer only the first id; individually answer all
        pick = ids if len(ids) == 1 else ids[:1]
        return {"results": [{"id": i, "account": "Expenses:Shopping:Home", "confidence": 0.9} for i in pick]}

    clf = make(ledger, cfg, FakeLLM(reply=reply))
    res = clf.classify([txn(f"新店{i}", "x") for i in range(4)])
    assert all(r.method == "llm" for r in res)
    assert seen[0] == [0, 1, 2] and [1] in seen and [2] in seen


def test_circuit_breaker_stops_calling_broken_model(ledger, cfg):
    cfg.classify.batch_size = 1

    def boom(user, schema):
        raise RuntimeError("HTTP 500 cannot load model")
    llm = FakeLLM(reply=boom)
    clf = make(ledger, cfg, llm)
    res = clf.classify([txn(f"新店{i}", "x") for i in range(10)])
    assert len(llm.chat_calls) == 3
    assert all(r.method == "fallback" and r.flagged for r in res)


def test_unknown_model_raises(ledger, cfg):
    import pytest
    from bean_ai.ollama import ModelNotFound

    def missing(user, schema):
        raise ModelNotFound("model 'nope' not found")
    clf = make(ledger, cfg, FakeLLM(reply=missing))
    with pytest.raises(ModelNotFound):
        clf.classify([txn("新店", "x")])
