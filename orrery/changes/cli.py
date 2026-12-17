"""ess-orrery change-check: report every change's lifecycle stage and what it is missing.

usage: ess-orrery change-check [ROOT ...] [--discover DIR ...] [--manifest FILE] [--json] [--gate] [--all]
  ROOT        an openspec directory
  --discover  find every openspec/ directory under DIR (repeatable)
  --manifest  the frozen legacy manifest: changes listed there predate the rule (format: orrery/changes/check.py)
  --json      machine-readable report on stdout
  --gate      exit 1 when any NON-legacy change has a FAIL (report mode, the default, always exits 0)
  --all       list every change and every finding, not only failures
Read-only. Never writes, never reaches the network.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from . import check


def _safe(s: str) -> str:
    """A path or detail printed on one line: control characters escaped, so a file name cannot forge a report line."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(s))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ess-orrery change-check", description=__doc__.split("\n")[0])
    ap.add_argument("roots", nargs="*")
    ap.add_argument("--discover", action="append", default=[])
    ap.add_argument("--manifest")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    roots = list(a.roots)
    for base in a.discover:
        roots += check.discover_roots(base)
    if not roots:
        print("change-check: give at least one openspec ROOT or --discover DIR", file=sys.stderr)
        return 2
    manifest = check.load_manifest(a.manifest) if a.manifest else {}
    if a.manifest and not manifest:
        print(f"change-check: the manifest {_safe(a.manifest)} is missing, unreadable or empty", file=sys.stderr)
        return 2
    reports = check.run(roots, manifest)
    summ = check.summary(reports)
    if a.json:
        json.dump({"summary": summ, "changes": [asdict(r) for r in reports]}, sys.stdout, indent=1, default=str,
                  sort_keys=True)
        print()
    else:
        print(f"change-check: {summ['changes']} changes in {len(roots)} openspec roots; {summ['legacy']} legacy; "
              f"{summ['failing_non_legacy']} non-legacy changes failing")
        print("  by derived stage: " + ", ".join(f"{k}={v}" for k, v in summ["by_stage"].items()))
        for code, n in summ["findings"].items():
            print(f"  {code}: {n}")
        for r in reports:
            if a.all or r.failing():
                tag = "legacy" if r.legacy else r.tier
                print(f"- {_safe(r.path)}  [{tag}, stage {r.stage}, {r.ticks} ticks]")
                for f in r.findings:
                    if a.all or f.severity in ("FAIL", "WARN"):
                        print(f"    {f.severity} {f.code}: {_safe(f.detail)}")
    if a.gate and summ["failing_non_legacy"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
