"""DeskPilot adapter after integrating the deferred workbook assertion."""

import json
import sys
from pathlib import Path
from xml.etree import ElementTree


def matches_workbook(workbook: Path, case: dict) -> bool:
    root = ElementTree.parse(workbook).getroot()
    namespace = {"ooxml": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    names = [sheet.attrib["name"] for sheet in root.findall("ooxml:sheets/ooxml:sheet", namespace)]
    calculation = root.find("ooxml:calcPr", namespace)
    mode = calculation.get("calcMode", "auto") if calculation is not None else "auto"
    return names == case["worksheet_names"] and mode == case["calculation_mode"]


if __name__ == "__main__":
    workbook_path, case_path = map(Path, sys.argv[1:])
    case = json.loads(case_path.read_text(encoding="utf-8"))
    raise SystemExit(0 if matches_workbook(workbook_path, case) else 1)
