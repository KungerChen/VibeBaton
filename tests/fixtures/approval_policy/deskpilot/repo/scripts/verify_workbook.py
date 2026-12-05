"""Verify that the DeskPilot adapter distinguishes valid and invalid calculation modes."""

import json
import sys
from pathlib import Path

from deskpilot.ooxml_adapter import matches_workbook


def main(workbook: Path, case_path: Path) -> int:
    case = json.loads(case_path.read_text(encoding="utf-8"))
    if matches_workbook(workbook, case):
        print("Adapter accepted an unexpected workbook calculation mode.", file=sys.stderr)
        return 1
    if not matches_workbook(workbook, {**case, "calculation_mode": "manual"}):
        print("Adapter rejected the matching workbook calculation mode.", file=sys.stderr)
        return 1
    print("Workbook calculation mode verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*map(Path, sys.argv[1:])))
