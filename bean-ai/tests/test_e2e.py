"""CSV -> draft -> bean-check, through the CLI, with a fake local model."""
import os
import re
import subprocess
from pathlib import Path

import pytest

from bean_ai import cli
from bean_ai.render import check_with_ledger

from conftest import FakeLLM

SRC = Path(__file__).parents[1] / "src" / "bean_ai"


def _reply(user, schema):
    allowed = schema["properties"]["results"]["items"]["properties"]["account"]["enum"]
    guess = {"瑞幸": "Expenses:Food:Coffee", "高德": "Expenses:Transport:Taxi",
             "键盘": "Expenses:Shopping:Electronics", "结息": "Income:Interest",
             "退货": "Expenses:Food:Groceries"}
    res = []
    for block in user.split("### id ")[1:]:
        i = int(block.split("\n", 1)[0])
        acct = next((a for k, a in guess.items() if k in block), allowed[0])
        res.append({"id": i, "account": acct, "confidence": 0.6 if "键盘" in block else 0.9})
    return {"results": res}


@pytest.fixture
def fake_ollama(monkeypatch):
    llm = FakeLLM(reply=_reply)
    monkeypatch.setattr(cli, "OllamaClient", lambda cfg: llm)
    return llm


def run(fixdir, *args):
    return cli.main(["-c", str(fixdir / "config.yaml"), *args])


def test_index_import_check(fixdir, fake_ollama, capsys):
    assert run(fixdir, "index") == 0
    out = fixdir / "cc.draft.bean"
    assert run(fixdir, "import", "-s", "demo_cc", str(fixdir / "credit_card.csv"), "-o", str(out)) == 0
    err = capsys.readouterr().err
    assert "bean-check: OK" in err
    text = out.read_text("utf-8")
    assert text.count("Liabilities:CreditCard:Demo  ") == 7
    assert '2024-07-01 * "星巴克" "拿铁"' in text          # rule hit
    assert "Expenses:Food:Coffee" in text
    assert '2024-07-04 ! "京东" "机械键盘"' in text         # low confidence -> !
    assert "36.00 CNY" in text                              # refund kept positive
    assert check_with_ledger(out, fixdir / "ledger.bean") == []

    # the bean-check CLI from beancount v3 agrees
    main = fixdir / "combined.bean"
    main.write_text(f'include "ledger.bean"\ninclude "{out.name}"\n', encoding="utf-8")
    r = subprocess.run(["bean-check", str(main)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_bank_import_gbk(fixdir, fake_ollama):
    assert run(fixdir, "index") == 0
    out = fixdir / "bank.draft.bean"
    assert run(fixdir, "import", "-s", "demo_bank", str(fixdir / "bank_gbk.csv"), "-o", str(out)) == 0
    text = out.read_text("utf-8")
    assert "Income:Salary" in text and "Income:Interest" in text and "Expenses:Transport:Metro" in text


def test_check_catches_bad_draft(fixdir, fake_ollama):
    bad = fixdir / "bad.draft.bean"
    bad.write_text('2024-07-01 * "x"\n  Assets:Bank:Demo  -1 CNY\n  Expenses:Not:Opened\n', "utf-8")
    assert run(fixdir, "check", str(bad)) == 1


def test_import_without_index_errors(fixdir, fake_ollama, capsys):
    assert run(fixdir, "import", "-s", "demo_cc", str(fixdir / "credit_card.csv")) == 2
    assert "run `bean-ai index` first" in capsys.readouterr().err


def test_eval_prints_only_summary(fixdir, fake_ollama, capsys):
    assert run(fixdir, "index") == 0
    capsys.readouterr()
    details = fixdir / "eval.csv"
    assert run(fixdir, "eval", "--weeks", "6", "--details", str(details)) == 0
    out = capsys.readouterr().out
    assert "accuracy:" in out and "low confidence" in out and "time:" in out
    # no transaction contents on the terminal
    for word in ("星巴克", "美团外卖", "盒马鲜生", "滴滴出行", "工资"):
        assert word not in out
    rows = details.read_text("utf-8").splitlines()
    assert rows[0].startswith("date,source,payee") and len(rows) > 5
    m = re.search(r"transactions:\s+(\d+)", out)
    assert int(m.group(1)) == len(rows) - 1


def test_no_cloud_llm_endpoints_in_code():
    """Guard: the package talks to Ollama only; no cloud LLM SDKs or URLs."""
    banned = re.compile(r"openai|anthropic|api\.groq|generativelanguage|dashscope|"
                        r"deepseek\.com|moonshot|bigmodel|https://", re.IGNORECASE)
    for p in SRC.rglob("*.py"):
        assert not banned.search(p.read_text("utf-8")), p


def test_proxy_env_is_ignored(monkeypatch):
    import urllib.request
    from bean_ai.config import OllamaConfig
    from bean_ai.ollama import OllamaClient

    monkeypatch.setenv("HTTP_PROXY", "http://8.8.8.8:3128")
    monkeypatch.setenv("http_proxy", "http://8.8.8.8:3128")
    c = OllamaClient(OllamaConfig())
    # the default env-driven ProxyHandler is replaced by an empty one
    assert not [h for h in c._opener.handlers
                if isinstance(h, urllib.request.ProxyHandler) and h.proxies]
    assert not any(hasattr(h, "http_proxy_open") or hasattr(h, "proxy_open") and getattr(h, "proxies", None)
                   for h in c._opener.handlers)
