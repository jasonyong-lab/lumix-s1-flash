"""Record the SHA-256 and ZIP inventory of a LUMIX firmware file."""

import argparse
import hashlib
import json
from lzma import LZMAError
from pathlib import Path
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile
from zlib import error as DeflateError


def file_digest(stream: BinaryIO) -> dict:
    sha256 = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        sha256.update(chunk)
        size += len(chunk)
    return {"size_bytes": size, "sha256": sha256.hexdigest()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, help="Local firmware .zip or .bin")
    path = parser.parse_args().firmware
    suffix = path.suffix.lower()
    if suffix not in {".zip", ".bin"}:
        parser.error("expected a .zip or .bin firmware file")

    try:
        with path.open("rb") as firmware:
            report = {"filename": path.name, **file_digest(firmware)}
            if suffix == ".zip":
                entries = []
                with ZipFile(firmware) as archive:
                    for entry in archive.infolist():
                        if entry.is_dir():
                            continue
                        with archive.open(entry) as member:
                            digest = file_digest(member)
                        if digest["size_bytes"] != entry.file_size:
                            raise BadZipFile(f"size mismatch for {entry.filename!r}")
                        entries.append({"name": entry.filename, **digest})
                report["entries"] = entries
    except (OSError, BadZipFile, EOFError, RuntimeError, DeflateError, LZMAError) as error:
        parser.exit(1, f"{error}\n")

    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
