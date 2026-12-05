import datetime as dt

from bean_ai.index import HistoryIndex
from bean_ai.ollama import ModelNotFound

from conftest import FakeLLM


def test_build_save_load_roundtrip(ledger, tmp_path):
    llm = FakeLLM()
    idx = HistoryIndex.build(ledger, llm, "bge-m3")
    assert idx.embed_model == "bge-m3"
    assert idx.vectors.shape[0] == len(idx.texts) > 0
    idx.save(tmp_path / "ix")
    back = HistoryIndex.load(tmp_path / "ix")
    assert back.records == idx.records
    assert back.texts == idx.texts
    assert back.accounts == idx.accounts
    assert (back.vectors == idx.vectors).all()


def test_reindex_uses_cache(ledger):
    llm = FakeLLM()
    first = HistoryIndex.build(ledger, llm, "bge-m3")
    llm2 = FakeLLM()
    HistoryIndex.build(ledger, llm2, "bge-m3", cache=first)
    # only the availability probe, no texts re-embedded
    assert llm2.embed_calls == [("bge-m3", ["probe"])]


def test_embed_fallback_model(ledger):
    class NoBge(FakeLLM):
        def embed(self, model, texts):
            if model == "bge-m3":
                raise ModelNotFound("model 'bge-m3' not found")
            return super().embed(model, texts)

    msgs = []
    idx = HistoryIndex.build(ledger, NoBge(), "bge-m3", "nomic-embed-text", log=msgs.append)
    assert idx.embed_model == "nomic-embed-text"
    assert any("falling back" in m for m in msgs)


def test_filtered_excludes_future(ledger):
    idx = HistoryIndex.build(ledger, FakeLLM(), "bge-m3")
    cut = dt.date(2024, 3, 1)
    f = idx.filtered(cut)
    assert f.records and all(r.date < cut for r in f.records)
    assert f.vectors.shape[0] == len(f.texts) <= len(idx.texts)


def test_no_embed_mode(ledger):
    idx = HistoryIndex.build(ledger, None, None)
    assert idx.embed_model is None and idx.vectors.size == 0
    assert idx.similar(None, 5) == []
