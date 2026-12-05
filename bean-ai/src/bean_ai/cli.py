"""bean-ai command line: index / import / eval / check."""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import sys
from collections import Counter
from pathlib import Path

from .classifier import Classifier
from .config import Config, ConfigError, load_config
from .csv_importer import read_rows
from .evaluate import run_eval
from .index import HistoryIndex
from .ledger import load_ledger
from .ollama import OllamaClient, OllamaError
from .render import check_with_ledger, render


def info(msg: str) -> None:
    print(msg, file=sys.stderr)


def _need_ledger(cfg: Config) -> Path:
    if cfg.ledger is None:
        raise ConfigError("config has no `ledger:` path")
    return cfg.ledger


def _load_index(cfg: Config) -> HistoryIndex:
    if not (cfg.index_dir / "meta.json").exists():
        raise ConfigError(f"no index in {cfg.index_dir}; run `bean-ai index` first")
    return HistoryIndex.load(cfg.index_dir)


def cmd_index(cfg: Config, args) -> int:
    ledger = load_ledger(_need_ledger(cfg))
    if ledger.errors:
        info(f"warning: ledger has {len(ledger.errors)} bean-check error(s)")
    client = None if args.no_embed else OllamaClient(cfg.ollama)
    cache = None
    if (cfg.index_dir / "meta.json").exists():
        try:
            cache = HistoryIndex.load(cfg.index_dir)
        except Exception:  # noqa: BLE001 - stale/corrupt cache is just rebuilt
            cache = None
    idx = HistoryIndex.build(
        ledger, client, None if args.no_embed else cfg.ollama.embed_model,
        cfg.ollama.embed_fallback, cache, info,
    )
    idx.save(cfg.index_dir)
    info(f"indexed {len(idx.records)} transactions, {len(idx.texts)} unique texts, "
         f"{len(idx.accounts)} open accounts, embed model: {idx.embed_model} -> {cfg.index_dir}")
    return 0


def cmd_import(cfg: Config, args) -> int:
    if args.source not in cfg.sources:
        raise ConfigError(f"unknown source {args.source!r}; configured: {sorted(cfg.sources)}")
    src = cfg.sources[args.source]
    idx = _load_index(cfg)
    if src.account not in idx.accounts:
        raise ConfigError(f"source account {src.account} is not an open account in the ledger")
    txns = [t for f in args.files for t in read_rows(f, src)]
    llm = None if args.no_llm else OllamaClient(cfg.ollama)
    clf = Classifier(idx, cfg.classify, llm, args.model or cfg.ollama.model)
    results = clf.classify(txns)

    out = Path(args.output) if args.output else Path(
        f"{args.source}-{dt.date.today().isoformat()}.draft.bean")
    out.write_text(render(results), encoding="utf-8")
    m = Counter(r.method for r in results)
    flagged = sum(r.flagged for r in results)
    info(f"{len(results)} transactions -> {out}: rule {m['rule']}, llm {m['llm']}, "
         f"fallback {m['fallback']}, flagged '!' {flagged}")
    if args.no_check:
        return 0
    errors = check_with_ledger(out, cfg.ledger)
    if errors:
        info(f"bean-check: {len(errors)} error(s) with ledger + draft:")
        for e in errors[:20]:
            info(f"  {e.source.get('filename')}:{e.source.get('lineno')}: {e.message}")
        return 1
    info("bean-check: OK (ledger + draft)")
    return 0


def cmd_eval(cfg: Config, args) -> int:
    idx = _load_index(cfg)
    llm = None if args.no_llm else OllamaClient(cfg.ollama)
    unknown = set(args.source or []) - set(cfg.sources)
    if unknown:
        raise ConfigError(f"unknown source(s) {sorted(unknown)}; configured: {sorted(cfg.sources)}")
    sources = {cfg.sources[s].account for s in args.source} if args.source else None
    details = Path(args.details) if args.details else (
        cfg.index_dir / f"eval-{dt.datetime.now():%Y%m%d-%H%M%S}.csv")
    model = args.model or cfg.ollama.model
    if args.no_rules:
        cfg.classify.rule_min_count = 10**9  # send everything to the model
    s = run_eval(idx, cfg.classify, llm, model, args.weeks, details, sources)
    print(f"model:                 {model if llm else '(rules only)'}")
    print("\n".join(s.lines()))
    print(f"details:               {details}")
    return 0


def cmd_check(cfg: Config, args) -> int:
    errors = check_with_ledger(Path(args.draft), cfg.ledger)
    for e in errors:
        info(f"{e.source.get('filename')}:{e.source.get('lineno')}: {e.message}")
    info("OK" if not errors else f"{len(errors)} error(s)")
    return 1 if errors else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bean-ai", description=__doc__)
    p.add_argument("-c", "--config", default="bean-ai.yaml", help="YAML config (default: bean-ai.yaml)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("index", help="parse the ledger and build the history index")
    s.add_argument("--no-embed", action="store_true", help="skip embeddings (rules only)")
    s.set_defaults(func=cmd_index)

    s = sub.add_parser("import", help="CSV -> classified .bean draft")
    s.add_argument("--source", "-s", required=True, help="source name from config `sources:`")
    s.add_argument("files", nargs="+")
    s.add_argument("-o", "--output")
    s.add_argument("--model", help="override ollama.model")
    s.add_argument("--no-llm", action="store_true", help="rules + fallback only")
    s.add_argument("--no-check", action="store_true", help="skip bean-check of ledger + draft")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("eval", help="back-test on the last N weeks of the ledger")
    s.add_argument("--weeks", type=int, default=4)
    s.add_argument("--source", "-s", action="append", help="limit to source(s) from config")
    s.add_argument("--model", help="override ollama.model")
    s.add_argument("--no-llm", action="store_true", help="rules + fallback only")
    s.add_argument("--no-rules", action="store_true", help="skip rules to measure the model alone")
    s.add_argument("--details", help="CSV path for per-transaction results")
    s.set_defaults(func=cmd_eval)

    s = sub.add_parser("check", help="bean-check a draft together with the ledger")
    s.add_argument("draft")
    s.set_defaults(func=cmd_check)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(message)s")
    try:
        cfg = load_config(args.config)
        return args.func(cfg, args)
    except (ConfigError, OllamaError, FileNotFoundError) as e:
        info(f"error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
