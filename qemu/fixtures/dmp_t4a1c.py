"""Use the local T4-A1c receipt or its versioned, byte-verified replay inputs."""

from contextlib import contextmanager
import gzip
from pathlib import Path
import tempfile

import s1_dmp_gpu as dmp


HERE = Path(__file__).resolve().parent
CAPTURE_SHA256 = frozenset((
    "e6bf22525f87158452d956b473110cf3b98157ca82a6c849fa4dba0a785d47a9",  # Trial-04 JSON.
    "f6753cb3049a39b9994e5b780b1987e343ec8a9222e70ad69e39bcf199cb6446",  # Rebuilt JSON.
))


@contextmanager
def capture_path():
    if dmp.DEFAULT_CAPTURE.is_file():
        yield dmp.DEFAULT_CAPTURE
        return

    with tempfile.TemporaryDirectory(prefix="mc892-t4a1c-") as directory:
        capture = Path(directory) / "dmp-commands.json"
        capture.write_bytes(gzip.decompress((HERE / "t4a1c-dmp-commands.json.gz").read_bytes()))
        yield capture


def frame_bytes(capture, name):
    frame = capture.resolve().with_name(name)
    if frame.is_file():
        return frame.read_bytes()
    return gzip.decompress((HERE / "t4a1c-auto-capture.rgba.gz").read_bytes())
