"""CLI: python -m dealer_lead <homepage-url> [more urls...] [--file sites.txt]"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from dataclasses import asdict
from pathlib import Path

from .runner import run_site


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="dealer_lead",
        description="Open a dealership homepage, find a new vehicle, submit a test inquiry, report confirmation.",
    )
    ap.add_argument("urls", nargs="*", help="dealership homepage URL(s)")
    ap.add_argument("--file", help="text file with one homepage URL per line")
    ap.add_argument("--headless", action="store_true",
                    help="start headless (faster, but many dealer sites block it; blocked sites are retried in a visible window)")
    ap.add_argument("--no-auto-headed", action="store_true", help="with --headless: don't retry blocked sites in a visible window")
    ap.add_argument("--dry-run", action="store_true", help="fill the form but do not submit (debugging only)")
    ap.add_argument("--out", default="runs", help="output folder for screenshots/results (default: runs/)")
    args = ap.parse_args()

    urls = list(args.urls)
    if args.file:
        urls += [l.strip() for l in Path(args.file).read_text().splitlines() if l.strip() and not l.startswith("#")]
    if not urls:
        ap.error("give at least one homepage URL")

    out_root = Path(args.out) / time.strftime("%Y%m%d-%H%M%S")
    out_root.mkdir(parents=True, exist_ok=True)
    results = []
    for i, url in enumerate(urls, 1):
        print(f"\n[{i}/{len(urls)}] {url}", flush=True)
        res = asyncio.run(run_site(url, out_root, headed=not args.headless, dry_run=args.dry_run,
                                   auto_headed=not args.no_auto_headed))
        results.append(res)
        print(f"  => {res.status}" + (f" - {res.detail}" if res.detail else ""), flush=True)

    with (out_root / "results.jsonl").open("w") as fh:
        for r in results:
            fh.write(json.dumps(asdict(r)) + "\n")

    confirmed = sum(r.status == "CONFIRMED" for r in results)
    print("\n" + "=" * 78)
    print(f"{'SITE':40} {'STATUS':14} STAGE/EVIDENCE")
    print("-" * 78)
    for r in results:
        ev = r.confirmation_evidence[0] if r.confirmation_evidence else r.detail
        print(f"{r.homepage[:40]:40} {r.status:14} {(ev or '')[:60]}")
    print("-" * 78)
    skipped = sum(r.status == "NOT_A_DEALER" for r in results)
    dealers = len(results) - skipped
    print(f"Confirmed submissions: {confirmed}/{dealers} dealership sites"
          + (f"  ({skipped} skipped: not a dealership website)" if skipped else "")
          + f"   (details: {out_root}/results.jsonl)")


if __name__ == "__main__":
    main()
