"""Real call against the local Ollama with FAKE data.

Run with:  BEAN_AI_OLLAMA_SMOKE=1 uv run pytest -m ollama -s
"""
import os
import time

import pytest

from bean_ai import cli

pytestmark = [
    pytest.mark.ollama,
    pytest.mark.skipif(os.environ.get("BEAN_AI_OLLAMA_SMOKE") != "1",
                       reason="set BEAN_AI_OLLAMA_SMOKE=1 to call the local Ollama"),
]


def test_real_model_end_to_end(fixdir, capsys):
    cfg = ["-c", str(fixdir / "config.yaml")]
    t0 = time.monotonic()
    assert cli.main(cfg + ["index"]) == 0
    out = fixdir / "cc.draft.bean"
    assert cli.main(cfg + ["import", "-s", "demo_cc", str(fixdir / "credit_card.csv"),
                           "-o", str(out)]) == 0
    assert cli.main(cfg + ["import", "-s", "demo_bank", str(fixdir / "bank_gbk.csv"),
                           "-o", str(fixdir / "bank.draft.bean")]) == 0
    assert cli.main(cfg + ["eval", "--weeks", "4", "--details", str(fixdir / "eval.csv")]) == 0
    print(f"\nelapsed {time.monotonic() - t0:.1f}s")
    print(out.read_text("utf-8"))
    print((fixdir / "bank.draft.bean").read_text("utf-8"))
    err = capsys.readouterr()
    print(err.err)
    print(err.out)
    assert "bean-check: OK" in err.err
    text = out.read_text("utf-8")
    assert "llm confidence" in text  # at least one transaction went through the model
