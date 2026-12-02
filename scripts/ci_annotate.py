"""Turn pytest JUnit failures into GitHub annotations so they show on the run summary page."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def main(path: str = "junit.xml") -> None:
    p = Path(path)
    if not p.exists():
        return
    root = ET.parse(p).getroot()
    shown = 0
    for case in root.iter("testcase"):
        for tag in ("failure", "error"):
            node = case.find(tag)
            if node is None:
                continue
            name = f"{case.get('classname')}.{case.get('name')}"
            text = (node.get("message") or "") + "\n" + (node.text or "")
            body = text.strip().replace("%", "%25").replace("\r", "").replace("\n", "%0A")[:3500]
            print(f"::error title={name}::{body}")
            shown += 1
    if shown:
        print(f"{shown} failing test(s)", file=sys.stderr)


if __name__ == "__main__":
    main(*sys.argv[1:])
