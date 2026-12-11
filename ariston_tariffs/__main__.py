"""Command line: python -m ariston_tariffs [serve|collect|probe|import-json]."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Optional

from . import collector, web
from .config import DEFAULT_PATH, load


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-"):
        if not argv or argv[0] not in ("-h", "--help"):
            argv.insert(0, "serve")  # serve is the default command

    parser = argparse.ArgumentParser(prog="ariston_tariffs")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="web page, API and hourly collector (default)")
    serve.add_argument("--config", type=Path, default=DEFAULT_PATH)
    serve.add_argument("--no-collector", action="store_true", help="do not fetch from Ariston")

    collect = sub.add_parser("collect", help="fetch once and exit")
    collect.add_argument("--config", type=Path, default=DEFAULT_PATH)

    probe = sub.add_parser("probe", help="print what the cloud returns, save nothing")
    probe.add_argument("--config", type=Path, default=DEFAULT_PATH)

    imp = sub.add_parser("import-json", help="store a saved cloud answer")
    imp.add_argument("file", type=Path)
    imp.add_argument("--config", type=Path, default=DEFAULT_PATH)
    imp.add_argument("--now", help="when the file was fetched (ISO)")

    args = parser.parse_args(argv)

    if args.command == "serve":
        logging.basicConfig(
            level=logging.INFO,
            stream=sys.stdout,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        web.serve(load(args.config), run_collector=not args.no_collector)
        return 0

    forwarded = ["--config", str(args.config)]
    if args.command == "probe":
        forwarded.append("--probe")
    elif args.command == "import-json":
        forwarded += ["--from-json", str(args.file)]
    if getattr(args, "now", None):
        forwarded += ["--now", args.now]
    return collector.main(forwarded)


if __name__ == "__main__":
    sys.exit(main())
