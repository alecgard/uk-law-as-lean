"""Command-line interface for uk-law-as-lean stages."""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="uk-law-as-lean")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("fetch-sample", help="Download one doc XML and one effects feed, report sizes")
    sub.add_parser("stage1", help="Stage 1: structure extraction (no LLM)")
    sub.add_parser("stage2", help="Stage 2: Lean 4 formalisation (no LLM)")

    args = parser.parse_args(argv)
    if args.command == "fetch-sample":
        from .fetch_sample import run

        return run()
    if args.command == "stage1":
        from .stage1 import run

        return run()
    if args.command == "stage2":
        from .stage2 import run

        return run()
    return 0


if __name__ == "__main__":
    sys.exit(main())