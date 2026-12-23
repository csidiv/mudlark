import argparse
import hashlib
from pathlib import Path

from mudlark.main import STREAM_CHUNK_BYTES, Verified, check_object


def whole(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def incremental(path: Path) -> str:
    h = hashlib.sha256()

    with path.open("rb") as f:
        while chunk := f.read(STREAM_CHUNK_BYTES):
            h.update(chunk)

    return h.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "mode",
        choices=("whole", "incremental", "verify"),
    )

    parser.add_argument("path", type=Path)
    parser.add_argument("--digest")

    opts = parser.parse_args()

    match opts.mode:
        case "whole":
            actual = whole(opts.path)

        case "incremental":
            actual = incremental(opts.path)

        case "verify":
            if not opts.digest:
                parser.error("--digest required for verify")

            result = check_object(opts.path, opts.digest)

            if not isinstance(result, Verified):
                return 1

            actual = result.digest

    print(actual)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
