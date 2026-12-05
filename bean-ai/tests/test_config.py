import pytest

from bean_ai.config import ConfigError, check_local_host, load_config


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:11434", "http://localhost:11434", "http://192.168.1.20:11434",
    "http://10.0.0.5:11434", "http://[::1]:11434", "http://172.16.3.4:11434",
])
def test_local_hosts_allowed(url):
    check_local_host(url)


@pytest.mark.parametrize("url", [
    "http://8.8.8.8:11434", "https://1.1.1.1", "ftp://127.0.0.1", "127.0.0.1:11434",
    "http://[2001:4860:4860::8888]:11434",
])
def test_public_hosts_rejected(url):
    with pytest.raises(ConfigError):
        check_local_host(url)


def test_public_hostname_rejected(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("93.184.216.34", 0))])
    with pytest.raises(ConfigError):
        check_local_host("http://api.example.com")


def test_load_fixture_config(cfg, fixdir):
    assert cfg.ledger == fixdir / "ledger.bean"
    assert cfg.ollama.model == "qwen3.6:27b"
    assert cfg.ollama.embed_model == "bge-m3"
    assert cfg.ollama.num_ctx >= 8192
    assert set(cfg.sources) == {"demo_cc", "demo_bank"}


def test_small_num_ctx_rejected(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("ollama: {num_ctx: 2048}\n")
    with pytest.raises(ConfigError):
        load_config(p)


def test_public_ollama_in_config_rejected(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("ollama: {host: 'http://8.8.8.8:11434'}\n")
    with pytest.raises(ConfigError):
        load_config(p)


def test_source_needs_date_and_amount(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("sources: {x: {account: Assets:A, columns: {date: d}}}\n")
    with pytest.raises(ConfigError):
        load_config(p)
