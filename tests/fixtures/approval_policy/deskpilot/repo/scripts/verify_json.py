#!/usr/bin/env python3
"""Check the syntax of the case edited by a DeskPilot task."""

import json
import sys
from pathlib import Path


if __name__ == "__main__":
    case_path = Path(sys.argv[1])
    json.loads(case_path.read_text(encoding="utf-8"))
    print(f"JSON syntax OK: {case_path.as_posix()}")
