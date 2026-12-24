#!/usr/bin/env python3
"""Fail when a file declared in `media-redactions.json` is not its redacted result.

The manifest records the hash each redaction produces, so this needs no image
decoder. A file replaced by its original, re-exported, or edited by hand fails here.
So does an entry whose declared digest is missing or no longer matches its fills and crop.
`scripts/redact_media.py` is what brings either back.
"""

import argparse
import hashlib
import json
import pathlib
import sys
from collections.abc import Mapping

REPO = pathlib.Path(__file__).resolve().parent.parent
MANIFEST = REPO / "checks" / "media-redactions.json"


def declared(entry: Mapping[str, object]) -> str:
    """A digest of what an entry asks for, so an edit made without a rerun is caught."""
    spec = {"fill": entry.get("fill", []), "crop": entry.get("crop")}
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.parse_args(argv)
    files = json.loads(MANIFEST.read_text())["files"]
    failures = []
    for name, entry in files.items():
        try:
            data = (REPO / name).read_bytes()
        except FileNotFoundError:
            failures.append(f"{name}: missing")
            continue
        if hashlib.sha256(data).hexdigest() != entry.get("result"):
            failures.append(f"{name}: not its redacted result")
        elif declared(entry) != entry.get("declared"):
            failures.append(
                f"{name}: declared digest missing or stale since the result was recorded"
            )
    for line in failures:
        print(line)
    if failures:
        print(
            f"\n{len(failures)} file(s) fail. Run scripts/redact_media.py"
            " under scripts/requirements.txt, see CONTENT.md."
        )
        return 1
    print(f"redactions: {len(files)} file(s), every one at its redacted result")
    return 0


if __name__ == "__main__":
    sys.exit(main())
