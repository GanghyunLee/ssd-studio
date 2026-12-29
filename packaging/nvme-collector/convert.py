"""Convert a bounded ssd_capture snapshot from stdin to private Studio trace JSON."""

import argparse
import json
import os
import runpy
import sys
import tempfile
from pathlib import Path

# Run the same pure-Python decoder as Studio without loading the application package.
DECODER = Path(__file__).resolve().parents[2] / "src/ssd_studio/services/nvme_snapshot.py"


def publish(path: Path, document: dict[str, object]) -> None:
    """Link a closed private file at the destination without replacing a concurrent writer."""
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".ssd-trace-", delete=False
        ) as output:
            temporary = Path(output.name)
            json.dump(document, output, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", help="새로 만들 JSON 파일")
    parser.add_argument("--allow-incomplete", action="store_true", help="누락된 세션도 변환")
    args = parser.parse_args()
    try:
        module = runpy.run_path(str(DECODER))
        snapshot = module["decode"](
            sys.stdin.buffer.read(module["MAX_BYTES"] + 1), args.allow_incomplete
        )
        print(
            "read={reads} write={writes} other_io={other_io} captured={captured} "
            "skipped={skipped} dropped={dropped} missed={missed}".format(**snapshot),
            f"observations={len(snapshot['observations'])}",
            file=sys.stderr,
        )
        document: dict[str, object] = {"latest": True, "entries": snapshot["entries"]}
        if snapshot["observations"]:
            document["observations"] = snapshot["observations"]
        if snapshot["dropped"] or snapshot["missed"]:
            document.update(dropped=snapshot["dropped"], missed=snapshot["missed"])
        publish(Path(args.output), document)
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
