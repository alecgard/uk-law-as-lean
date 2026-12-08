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
    s3 = sub.add_parser("stage3", help="Stage 3: DeepSeek rule extraction")
    s3.add_argument("--full", action="store_true",
                    help="process every in-force provision (default: 20-provision trial)")
    s3.add_argument("--limit", type=int, default=20)
    s3.add_argument("--workers", type=int, default=8)
    jd = sub.add_parser("judge", help="Independent Claude Sonnet review judge")
    jd.add_argument("mode", choices=["rules", "flags"])
    jd.add_argument("--n", type=int, default=200)
    jd.add_argument("--workers", type=int, default=2)
    jd.add_argument("--write-csv", action="store_true",
                    help="also write out/sample.csv from the same sample")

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
    if args.command == "stage3":
        from .stage3 import run

        rest = argv[argv.index("stage3") + 1:] if argv else sys.argv[2:]
        return run(rest)
    if args.command == "judge":
        from .judge import run_flags, run_rules

        if args.mode == "rules":
            return run_rules(args.n, args.workers, args.write_csv)
        return run_flags()
    return 0


if __name__ == "__main__":
    sys.exit(main())