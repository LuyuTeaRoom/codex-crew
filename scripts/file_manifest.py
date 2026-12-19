"""Create a regular-file manifest or compare a tree with an accepted manifest."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

from policy_contract import _unique_object, file_version


def inventory(root: Path) -> dict:
    def fail(error):
        raise error

    records = {}
    for parent, dirs, files in os.walk(root, onerror=fail, followlinks=False):
        dirs[:] = [name for name in dirs if not (Path(parent) / name).is_symlink()]
        for name in files:
            path = Path(parent) / name
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode):
                continue
            digest = file_version(path).removeprefix("sha256:")
            after = path.lstat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError(f"file changed during inventory: {path}")
            records[path.relative_to(root).as_posix()] = [before.st_size, digest]
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", required=True, type=Path, help="new JSON file outside root")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--sha256", help="SHA-256 of the baseline accepted by the coordinator")
    args = parser.parse_args()
    if (args.baseline is None) != (args.sha256 is None):
        parser.error("--baseline and --sha256 must be supplied together")
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir() or args.output.resolve().is_relative_to(root):
            raise ValueError("expected a directory and a new output file outside it")
        old = None
        if args.baseline is not None:
            raw = args.baseline.read_bytes()
            if hashlib.sha256(raw).hexdigest() != args.sha256.removeprefix("sha256:").lower():
                raise ValueError("accepted baseline SHA-256 mismatch")
            old = json.loads(raw, object_pairs_hook=_unique_object)
            if not isinstance(old, dict) or not all(
                isinstance(row, list) and len(row) == 2 and type(row[0]) is int and row[0] >= 0
                and isinstance(row[1], str) and re.fullmatch("[0-9a-f]{64}", row[1]) for row in old.values()
            ):
                raise ValueError("invalid baseline file records")
        current = inventory(root)
        result = current
        summary = {"files": len(current), "output": str(args.output)}
        if old is not None:
            result = {"added": sorted(current.keys() - old.keys()), "removed": sorted(old.keys() - current.keys()),
                      "modified": sorted(k for k in old.keys() & current.keys() if old[k] != current[k])}
            summary.update({k: len(v) for k, v in result.items()})
        data = (json.dumps(result, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()
        with args.output.open("xb") as output:
            output.write(data)
        print(json.dumps({**summary, "sha256": hashlib.sha256(data).hexdigest()}, ensure_ascii=False))
        return 0
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
