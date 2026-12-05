"""Configuration loading.

Everything runs locally. The Ollama endpoint is validated so that it can only
point at loopback or private-network (LAN) addresses — see ``check_local_host``.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

MIN_NUM_CTX = 8192


class ConfigError(ValueError):
    pass


@dataclass
class OllamaConfig:
    host: str = "http://127.0.0.1:11434"
    model: str = "qwen3.6:27b"
    embed_model: str = "bge-m3"
    embed_fallback: str = "nomic-embed-text"
    num_ctx: int = MIN_NUM_CTX
    timeout: float = 600.0


@dataclass
class ClassifyConfig:
    top_k: int = 15
    batch_size: int = 8
    confidence_threshold: float = 0.8
    rule_min_count: int = 2
    rule_min_ratio: float = 1.0


@dataclass
class SourceConfig:
    """Column mapping for one CSV export (one bank / card / wallet)."""

    name: str
    account: str
    columns: dict[str, str]
    currency: str = "CNY"
    encoding: str = "utf-8"
    delimiter: str = ","
    skip_rows: int = 0
    date_format: str = "%Y-%m-%d"
    # How to read the sign of the amount column:
    #   expense_positive: spending is a positive number (most credit cards)
    #   expense_negative: spending is a negative number (most bank accounts)
    amount_sign: str = "expense_positive"
    # Optional direction column values, e.g. {"expense": ["支出"], "income": ["收入"]}.
    # When present it overrides amount_sign; rows matching neither list are skipped.
    direction_values: dict[str, list[str]] = field(default_factory=dict)
    # Rows whose value in `filter_column` is in `skip_values` are dropped
    # (e.g. "交易关闭", "退款中").
    filter_column: str | None = None
    skip_values: list[str] = field(default_factory=list)
    filename_pattern: str | None = None


@dataclass
class Config:
    ledger: Path | None = None
    index_dir: Path = Path(".bean-ai")
    ollama: OllamaConfig = field(default_factory=OllamaConfig)
    classify: ClassifyConfig = field(default_factory=ClassifyConfig)
    sources: dict[str, SourceConfig] = field(default_factory=dict)


def _expand(path: str | os.PathLike, base: Path) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(str(path))))
    return p if p.is_absolute() else (base / p)


def _build(cls, data: dict[str, Any] | None, **extra):
    data = dict(data or {})
    known = set(cls.__dataclass_fields__)
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f"unknown {cls.__name__} keys: {sorted(unknown)}")
    return cls(**extra, **data)


REQUIRED_COLUMNS = ("date", "amount")


def load_config(path: str | os.PathLike) -> Config:
    path = Path(path)
    base = path.resolve().parent
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = Config()
    if raw.get("ledger"):
        cfg.ledger = _expand(raw["ledger"], base)
    if raw.get("index_dir"):
        cfg.index_dir = _expand(raw["index_dir"], base)
    else:
        cfg.index_dir = base / ".bean-ai"
    cfg.ollama = _build(OllamaConfig, raw.get("ollama"))
    cfg.classify = _build(ClassifyConfig, raw.get("classify"))
    for name, src in (raw.get("sources") or {}).items():
        sc = _build(SourceConfig, src, name=name)
        missing = [c for c in REQUIRED_COLUMNS if c not in sc.columns]
        if missing:
            raise ConfigError(f"source {name!r}: columns missing {missing}")
        if sc.amount_sign not in ("expense_positive", "expense_negative"):
            raise ConfigError(f"source {name!r}: bad amount_sign {sc.amount_sign!r}")
        cfg.sources[name] = sc
    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    if cfg.ollama.num_ctx < MIN_NUM_CTX:
        raise ConfigError(f"ollama.num_ctx must be >= {MIN_NUM_CTX}")
    check_local_host(cfg.ollama.host)


def _is_local_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_loopback or addr.is_private or addr.is_link_local


def check_local_host(url: str) -> None:
    """Refuse any Ollama endpoint that is not loopback / LAN.

    Hostnames are resolved and *every* resolved address must be local, so a
    public DNS name cannot be used to smuggle data off the machine.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ConfigError(f"ollama.host must be an http(s) URL, got {url!r}")
    host = parsed.hostname
    try:
        ips = [host] if _looks_like_ip(host) else sorted(
            {info[4][0] for info in socket.getaddrinfo(host, None)}
        )
    except socket.gaierror as e:
        raise ConfigError(f"cannot resolve ollama host {host!r}: {e}") from e
    bad = [ip for ip in ips if not _is_local_ip(ip.split("%")[0])]
    if not ips or bad:
        raise ConfigError(
            f"ollama.host {url!r} resolves to non-local address(es) {bad}; "
            "only localhost / private LAN addresses are allowed"
        )


def _looks_like_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.split("%")[0])
        return True
    except ValueError:
        return False
