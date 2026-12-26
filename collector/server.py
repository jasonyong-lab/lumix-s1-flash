#!/usr/bin/env python3
"""Zero-dependency FLASH SFT1 collector (Python 3.12, standard library only).

The service is deliberately write-only: it accepts validated SFT1 sessions,
deduplicates them by SHA-256, and stores them below a content-addressed data
directory. It has no endpoint for listing or downloading stored data.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import itertools
import json
import math
import os
import re
import socket
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import zlib
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.client import HTTPException as HttpClientHTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Iterable, Sequence


HEALTH_PATH = "/api/flash/v1/health"
SESSIONS_PATH = "/api/flash/v1/sessions"

SFT_MAGIC = 0x31544653  # "SFT1" read as a little-endian u32
SFT_VERSION = 1
SFT_HEADER_SIZE = 80
SFT_ROW_SIZE = 32
SFT_MAX_ROWS = 512
SFT_HEADER = struct.Struct("<20I")
SFT_CRC = struct.Struct("<I")
MAX_SFT_BYTES = SFT_HEADER_SIZE + SFT_ROW_SIZE * SFT_MAX_ROWS + 4  # 16,468

MAX_META_BYTES = 4096
MAX_META_B64_CHARS = ((MAX_META_BYTES + 2) // 3) * 4
MAX_META_DEPTH = 4
_B64URL_RE = re.compile(r"[A-Za-z0-9_-]+={0,2}")
_ALLOWED_CONTENT_TYPES = frozenset(
    ("application/vnd.s1.sft", "application/octet-stream")
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
DEFAULT_RATE_LIMIT = 120
DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_CONNECTIONS = 32
DEFAULT_MAX_CONNECTIONS_PER_IP = 32
DEFAULT_MAX_HEADER_LINES = 64
DEFAULT_MAX_HEADER_BYTES = 16384
TOKEN_ENV = "FLASH_COLLECT_TOKEN"
MAX_TOKEN_CHARS = 1024

_CORS_HEADERS = (
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "POST, OPTIONS, GET"),
    ("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Flash-Meta"),
    ("Access-Control-Max-Age", "600"),
)
_LOG_LOCK = threading.Lock()


class ConfigError(ValueError):
    """A startup configuration problem whose text is safe to show to an operator."""


class ApiProblem(Exception):
    """A deliberately client-facing HTTP problem with a static, non-sensitive text."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        headers: Sequence[tuple[str, str]] = (),
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.headers = tuple(headers)


def _positive_int(text: str) -> int:
    try:
        value = int(text, 10)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("expected an integer") from None
    if value < 1:
        raise argparse.ArgumentTypeError("expected an integer greater than zero")
    return value


def _port_number(text: str) -> int:
    try:
        value = int(text, 10)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("expected an integer port from 0 to 65535") from None
    if not 0 <= value <= 65535:
        raise argparse.ArgumentTypeError("expected an integer port from 0 to 65535")
    return value


def _positive_float(text: str) -> float:
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("expected a positive number of seconds") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("expected a positive number of seconds")
    return value


def normalize_token_spec(raw: str) -> tuple[str, ...]:
    """Split a comma-separated token setting and validate it without echoing it."""
    if not isinstance(raw, str):
        raise ConfigError("ingest token configuration must be text")
    tokens: list[str] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            raise ConfigError("ingest token configuration contains an empty entry")
        if len(token) > MAX_TOKEN_CHARS:
            raise ConfigError(
                f"each ingest token must be at most {MAX_TOKEN_CHARS} characters"
            )
        if any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in token):
            raise ConfigError(
                "each ingest token must contain only visible ASCII characters "
                "without whitespace"
            )
        tokens.append(token)
    # Deduplicate while retaining configuration order.
    return tuple(dict.fromkeys(tokens))


def configured_tokens(
    cli_token: str | None, environ: dict[str, str] | os._Environ[str] | None = None
) -> tuple[str, ...]:
    """Use --token when supplied, otherwise FLASH_COLLECT_TOKEN.

    An explicitly empty --token is an error even if the environment has a value.
    """
    if cli_token is not None:
        raw = cli_token
    else:
        env = os.environ if environ is None else environ
        raw = env.get(TOKEN_ENV)
    if raw is None:
        raise ConfigError(
            f"no ingest token configured; pass --token or set {TOKEN_ENV}"
        )
    return normalize_token_spec(raw)


@dataclass(frozen=True)
class CollectorConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    data_dir: str | os.PathLike[str] = "data"
    tokens: tuple[str, ...] = field(default=(), repr=False)
    per_ip_rate_limit: int = DEFAULT_RATE_LIMIT
    global_rate_limit: int = DEFAULT_RATE_LIMIT
    request_timeout: float = DEFAULT_TIMEOUT
    max_connections: int = DEFAULT_MAX_CONNECTIONS
    max_connections_per_ip: int = DEFAULT_MAX_CONNECTIONS_PER_IP
    max_header_lines: int = DEFAULT_MAX_HEADER_LINES
    max_header_bytes: int = DEFAULT_MAX_HEADER_BYTES


def _normalize_config_tokens(tokens: Iterable[str]) -> tuple[str, ...]:
    if isinstance(tokens, (str, bytes)) or tokens is None:
        raise ConfigError("collector configuration needs a sequence of ingest tokens")
    normalized: list[str] = []
    for item in tokens:
        if not isinstance(item, str):
            raise ConfigError("each ingest token must be text")
        normalized.extend(normalize_token_spec(item))
    normalized = list(dict.fromkeys(normalized))
    if not normalized:
        raise ConfigError(
            f"no ingest token configured; pass --token or set {TOKEN_ENV}"
        )
    return tuple(normalized)


def _validate_config(config: CollectorConfig) -> tuple[str, ...]:
    if not isinstance(config.host, str) or not config.host.strip():
        raise ConfigError("host must be a non-empty address")
    if (
        isinstance(config.port, bool)
        or not isinstance(config.port, int)
        or not 0 <= config.port <= 65535
    ):
        raise ConfigError("port must be an integer from 0 to 65535")
    for name, value in (
        ("per-IP rate limit", config.per_ip_rate_limit),
        ("global rate limit", config.global_rate_limit),
        ("maximum connections", config.max_connections),
        ("per-IP maximum connections", config.max_connections_per_ip),
        ("maximum header lines", config.max_header_lines),
        ("maximum header bytes", config.max_header_bytes),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ConfigError(f"{name} must be a positive integer")
    if (
        isinstance(config.request_timeout, bool)
        or not isinstance(config.request_timeout, (int, float))
        or not math.isfinite(float(config.request_timeout))
        or float(config.request_timeout) <= 0
    ):
        raise ConfigError("request timeout must be a positive finite number")
    return _normalize_config_tokens(config.tokens)


class SlidingWindowRateLimiter:
    """Thread-safe per-source-IP and global limits over a sliding 60 second window."""

    def __init__(
        self,
        per_ip_limit: int,
        global_limit: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if per_ip_limit < 1 or global_limit < 1 or window_seconds <= 0:
            raise ValueError("rate limit arguments must be positive")
        self.per_ip_limit = per_ip_limit
        self.global_limit = global_limit
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._global: deque[float] = deque()
        self._by_ip: dict[str, deque[float]] = {}

    def _retry_after(self, oldest: float, now: float) -> int:
        remaining = oldest + self.window_seconds - now
        return max(1, int(math.ceil(remaining)))

    def check(self, source_ip: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds); rejected attempts consume nothing."""
        with self._lock:
            now = self._clock()
            cutoff = now - self.window_seconds
            global_bucket = self._global
            while global_bucket and global_bucket[0] <= cutoff:
                global_bucket.popleft()

            bucket = self._by_ip.get(source_ip)
            if bucket is not None:
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
                if not bucket:
                    del self._by_ip[source_ip]
                    bucket = None

            # Only at most global_limit new keys arise in one window, but clean
            # stale keys opportunistically so memory is bounded over long uptimes.
            if len(self._by_ip) > 512:
                for ip, old_bucket in list(self._by_ip.items()):
                    while old_bucket and old_bucket[0] <= cutoff:
                        old_bucket.popleft()
                    if not old_bucket:
                        del self._by_ip[ip]

            retry_after = 0
            if bucket is not None and len(bucket) >= self.per_ip_limit:
                retry_after = max(
                    retry_after, self._retry_after(bucket[0], now)
                )
            if len(global_bucket) >= self.global_limit:
                retry_after = max(
                    retry_after, self._retry_after(global_bucket[0], now)
                )
            if retry_after:
                return False, retry_after

            global_bucket.append(now)
            if bucket is None:
                bucket = deque()
                self._by_ip[source_ip] = bucket
            bucket.append(now)
            return True, 0


class ConnectionLimiter:
    """Non-blocking, thread-safe cap on active connections globally and per IP.

    A slot is held from just after accept until the socket has been shut down.
    Rejected connections never get a worker thread.
    """

    def __init__(self, global_limit: int, per_ip_limit: int) -> None:
        if global_limit < 1 or per_ip_limit < 1:
            raise ValueError("connection limits must be positive")
        self.global_limit = global_limit
        self.per_ip_limit = per_ip_limit
        self._lock = threading.Lock()
        self._global_active = 0
        self._per_ip_active: dict[str, int] = {}

    def try_acquire(self, source_ip: str) -> bool:
        with self._lock:
            ip_active = self._per_ip_active.get(source_ip, 0)
            if (
                self._global_active >= self.global_limit
                or ip_active >= self.per_ip_limit
            ):
                return False
            self._global_active += 1
            self._per_ip_active[source_ip] = ip_active + 1
            return True

    def release(self, source_ip: str) -> None:
        with self._lock:
            if self._global_active <= 0 or self._per_ip_active.get(source_ip, 0) <= 0:
                raise RuntimeError("connection slot released without a matching acquire")
            self._global_active -= 1
            remaining = self._per_ip_active[source_ip] - 1
            if remaining:
                self._per_ip_active[source_ip] = remaining
            else:
                del self._per_ip_active[source_ip]

    @property
    def active_global(self) -> int:
        with self._lock:
            return self._global_active

    def active_for(self, source_ip: str) -> int:
        with self._lock:
            return self._per_ip_active.get(source_ip, 0)


class HeaderLimitExceeded(HttpClientHTTPException):
    """Header line-count or total-byte budget exceeded; maps to HTTP 431."""


class ConnectionDeadlineReader:
    """Small buffered socket reader with one absolute connection deadline.

    A socket timeout alone is only an idle timer: ``BufferedReader.readline``
    can keep making short reads forever as each byte arrives just in time.
    This reader therefore calls ``recv`` itself and recomputes the remaining
    budget immediately before *every* individual recv. The fixed deadline is
    captured at accept and spans the request line, all headers and the body.
    It also enforces header line-count and aggregate byte budgets while bytes
    arrive, without waiting for an overlong line to terminate.
    """

    def __init__(
        self,
        connection: socket.socket,
        deadline: float,
        *,
        max_header_lines: int,
        max_header_bytes: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._connection = connection
        self._deadline = deadline
        self._clock = clock
        self.max_header_lines = max_header_lines
        self.max_header_bytes = max_header_bytes
        self._buffer = bytearray()
        self._eof = False
        self._closed = False
        self._phase = "request_line"
        self._header_lines = 0
        self._header_bytes = 0

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        # The owning server shuts the socket down. Only release this reader's
        # buffer/reference; closing here must not prevent its finally cleanup.
        self._closed = True
        self._buffer.clear()

    def _check_deadline(self) -> None:
        if self._clock() >= self._deadline:
            raise TimeoutError("connection deadline exceeded")

    def _recv_more(self) -> bool:
        if self._eof:
            return False
        self._check_deadline()
        remaining = self._deadline - self._clock()
        if remaining <= 0:
            raise TimeoutError("connection deadline exceeded")
        # Re-armed for each recv, not merely once per readline/read.
        self._connection.settimeout(remaining)
        chunk = self._connection.recv(65536)
        if not chunk:
            self._eof = True
            return False
        self._buffer.extend(chunk)
        self._check_deadline()
        return True

    def _account_header_line(self, line: bytes) -> None:
        self._header_bytes += len(line)
        if self._header_bytes > self.max_header_bytes:
            raise HeaderLimitExceeded("aggregate header bytes exceeded")
        if self._phase == "request_line":
            if line:
                self._phase = "headers"
            return
        if line in (b"\r\n", b"\n", b""):
            # The empty line terminates the header block; its bytes are counted
            # above, but it is not another header field line.
            self._phase = "body"
            return
        self._header_lines += 1
        if self._header_lines > self.max_header_lines:
            raise HeaderLimitExceeded("header line count exceeded")

    def readline(self, limit: int = -1) -> bytes:
        if self._closed:
            raise ValueError("reader is closed")
        header_phase = self._phase in ("request_line", "headers")
        effective_limit = -1 if limit is None or limit < 0 else int(limit)
        if header_phase:
            remaining_budget = self.max_header_bytes - self._header_bytes
            if remaining_budget <= 0:
                # A header terminator/newline still needs at least one byte.
                raise HeaderLimitExceeded("aggregate header bytes exceeded")
            if effective_limit < 0 or effective_limit > remaining_budget:
                effective_limit = remaining_budget
        while True:
            self._check_deadline()
            search_end = len(self._buffer)
            if effective_limit >= 0:
                search_end = min(search_end, effective_limit)
            newline = self._buffer.find(b"\n", 0, search_end)
            if newline != -1:
                end = newline + 1
                line = bytes(self._buffer[:end])
                del self._buffer[:end]
                self._check_deadline()
                if header_phase:
                    self._account_header_line(line)
                return line
            if effective_limit >= 0 and len(self._buffer) >= effective_limit:
                if header_phase:
                    # No newline fits in the remaining header budget, so any
                    # continuation would exceed it. Reject without another recv.
                    raise HeaderLimitExceeded("header line exceeds remaining byte budget")
                line = bytes(self._buffer[:effective_limit])
                del self._buffer[:effective_limit]
                return line
            if self._eof:
                line = bytes(self._buffer[:effective_limit] if effective_limit >= 0 else self._buffer)
                del self._buffer[: len(line)]
                self._check_deadline()
                if header_phase:
                    self._account_header_line(line)
                return line
            self._recv_more()

    def read(self, size: int = -1) -> bytes:
        if self._closed:
            raise ValueError("reader is closed")
        if size == 0:
            return b""
        self._check_deadline()
        if size < 0:
            chunks: list[bytes] = []
            while True:
                if self._buffer:
                    chunks.append(bytes(self._buffer))
                    self._buffer.clear()
                if self._eof:
                    break
                self._recv_more()
            self._check_deadline()
            return b"".join(chunks)
        if not self._buffer and not self._eof:
            self._recv_more()
        take = min(size, len(self._buffer))
        data = bytes(self._buffer[:take])
        del self._buffer[:take]
        self._check_deadline()
        return data


class _InvalidMetadata(ValueError):
    pass


def _reject_json_constant(_value: str) -> None:
    raise _InvalidMetadata()


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise _InvalidMetadata()
        obj[key] = value
    return obj


def _check_utf8_text(value: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _InvalidMetadata() from None


def _validate_meta_value(value: object, depth: int) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str):
        _check_utf8_text(value)
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _InvalidMetadata()
        return
    if isinstance(value, (dict, list)):
        if depth >= MAX_META_DEPTH:
            raise _InvalidMetadata()
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise _InvalidMetadata()
                _check_utf8_text(key)
                _validate_meta_value(item, depth + 1)
        else:
            for item in value:
                _validate_meta_value(item, depth + 1)
        return
    raise _InvalidMetadata()


def decode_metadata_header(raw: str | None) -> str | None:
    """Decode optional X-Flash-Meta to canonical, compact JSON text.

    Missing metadata returns None. Invalid metadata raises ValueError without
    reflecting the supplied text in the exception.
    """
    if raw is None:
        return None
    try:
        if not isinstance(raw, str) or not raw or len(raw) > MAX_META_B64_CHARS:
            raise _InvalidMetadata()
        if _B64URL_RE.fullmatch(raw) is None:
            raise _InvalidMetadata()
        if "=" in raw:
            if len(raw) % 4 != 0:
                raise _InvalidMetadata()
        elif len(raw) % 4 == 1:
            raise _InvalidMetadata()
        padded = raw + "=" * ((-len(raw)) % 4)
        try:
            decoded = base64.b64decode(
                padded.encode("ascii"), altchars=b"-_", validate=True
            )
        except (binascii.Error, ValueError, UnicodeEncodeError):
            raise _InvalidMetadata() from None
        if len(decoded) > MAX_META_BYTES:
            raise _InvalidMetadata()
        # Re-encoding catches non-canonical trailing bits and stray padding.
        canonical_b64 = base64.urlsafe_b64encode(decoded).rstrip(b"=")
        if canonical_b64 != raw.rstrip("=").encode("ascii"):
            raise _InvalidMetadata()
        try:
            text = decoded.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise _InvalidMetadata() from None
        try:
            parsed = json.loads(
                text,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
        except (_InvalidMetadata, ValueError, RecursionError, UnicodeError):
            raise _InvalidMetadata() from None
        if not isinstance(parsed, dict):
            raise _InvalidMetadata()
        _validate_meta_value(parsed, 0)
        try:
            canonical = json.dumps(
                parsed,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            canonical_bytes = canonical.encode("utf-8", errors="strict")
        except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
            raise _InvalidMetadata() from None
        if len(canonical_bytes) > MAX_META_BYTES:
            raise _InvalidMetadata()
        return canonical
    except _InvalidMetadata:
        raise ValueError("invalid metadata") from None


@dataclass(frozen=True)
class SftSummary:
    count: int
    flags: int
    options: int


def _invalid_sft() -> ApiProblem:
    return ApiProblem(
        422, "invalid_sft", "The request body is not a valid SFT1 session."
    )


def validate_sft(body: bytes) -> SftSummary:
    """Validate the complete SFT1 wire format before any storage operation."""
    size = len(body)
    if size > MAX_SFT_BYTES:
        raise ApiProblem(
            413, "payload_too_large", "The request body exceeds the SFT1 size limit."
        )
    if size < SFT_HEADER_SIZE + 4:
        raise _invalid_sft()
    fields = SFT_HEADER.unpack_from(body, 0)
    (
        magic,
        version,
        header_size,
        row_size,
        _session,
        _tag,
        _mapping,
        _pace_ms,
        _begin,
        _begin_ui,
        _end,
        _end_ui,
        count,
        flags,
        _dropped,
        _hz_hint,
        _build,
        _abi,
        options,
        _reserved,
    ) = fields
    if (
        magic != SFT_MAGIC
        or version != SFT_VERSION
        or header_size != SFT_HEADER_SIZE
        or row_size != SFT_ROW_SIZE
    ):
        raise _invalid_sft()
    if count > SFT_MAX_ROWS:
        raise _invalid_sft()
    if size != SFT_HEADER_SIZE + SFT_ROW_SIZE * count + 4:
        raise _invalid_sft()
    if flags > 0xFF or options > 0x0F:
        raise _invalid_sft()
    (stored_crc,) = SFT_CRC.unpack_from(body, size - 4)
    expected_crc = zlib.crc32(memoryview(body)[:-4]) & 0xFFFFFFFF
    if stored_crc != expected_crc:
        raise _invalid_sft()
    return SftSummary(count=count, flags=flags, options=options)


def utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


@dataclass(frozen=True)
class UploadRecord:
    sha256: str
    size: int
    first_seen: str
    last_seen: str
    seen_count: int
    duplicate: bool


class CollectorStorage:
    """SQLite metadata plus immutable SHA-256-addressed raw SFT files."""

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self.data_dir = Path(data_dir)
        self.files_dir = self.data_dir / "files"
        self.db_path = self.data_dir / "collector.sqlite3"
        self._write_lock = threading.Lock()
        self._make_private_dir(self.data_dir)
        self._make_private_dir(self.files_dir)
        self._initialize_database()

    @staticmethod
    def _make_private_dir(path: Path) -> None:
        os.makedirs(path, mode=0o700, exist_ok=True)
        if not os.path.isdir(path):
            raise OSError("data path is not a directory")
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass

    @staticmethod
    def _chmod_private(path: Path) -> None:
        try:
            if path.is_file():
                os.chmod(path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _fsync_dir(path: Path) -> None:
        if os.name == "nt":
            return
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    def _harden_sqlite_permissions(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            self._chmod_private(Path(str(self.db_path) + suffix))

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(self.db_path), timeout=30.0, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _initialize_database(self) -> None:
        connection = sqlite3.connect(str(self.db_path), timeout=30.0)
        try:
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = FULL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS uploads (
                    sha256 TEXT PRIMARY KEY,
                    size INTEGER NOT NULL CHECK (size >= 84 AND size <= 16468),
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    seen_count INTEGER NOT NULL DEFAULT 1 CHECK (seen_count >= 1),
                    meta_json TEXT
                ) STRICT
                """
            )
            connection.execute("PRAGMA user_version = 1")
            connection.commit()
        finally:
            connection.close()
        self._harden_sqlite_permissions()

    def blob_path(self, digest: str) -> Path:
        # digest is produced locally by SHA-256, never taken from a request path.
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise ValueError("invalid content digest")
        return self.files_dir / digest[:2] / f"{digest}.sft"

    def _atomic_write_blob(self, digest: str, payload: bytes) -> None:
        target = self.blob_path(digest)
        self._make_private_dir(target.parent)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".upload-", suffix=".tmp", dir=str(target.parent)
        )
        tmp_path = Path(tmp_name)
        replaced = False
        try:
            try:
                handle = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            with handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, target)
            replaced = True
            self._fsync_dir(target.parent)
        finally:
            if not replaced:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    @staticmethod
    def _blob_matches(path: Path, digest: str) -> bool:
        try:
            if not path.is_file():
                return False
            hasher = hashlib.sha256()
            with path.open("rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    hasher.update(chunk)
            return hmac.compare_digest(hasher.hexdigest(), digest)
        except OSError:
            return False

    def save(self, digest: str, payload: bytes, meta_json: str | None) -> UploadRecord:
        """Store or deduplicate one already-validated upload.

        File data is written and fsynced before the corresponding SQLite commit;
        duplicates discovered by a serialized BEGIN IMMEDIATE only update the
        existing row. Duplicate uploads repair an externally missing/corrupt blob.
        """
        target = self.blob_path(digest)
        with self._write_lock:
            connection = self._connect()
            in_transaction = False
            try:
                connection.execute("BEGIN IMMEDIATE")
                in_transaction = True
                # Sample only after both serialization gates are held. The
                # transaction snapshot and timestamp therefore refer to the
                # same committed state; wall-clock rollback cannot move
                # last_seen behind first_seen.
                now = utc_now()
                row = connection.execute(
                    "SELECT sha256, size, first_seen, last_seen, seen_count "
                    "FROM uploads WHERE sha256 = ?",
                    (digest,),
                ).fetchone()
                if row is not None:
                    if not self._blob_matches(target, digest):
                        self._atomic_write_blob(digest, payload)
                    connection.execute(
                        "UPDATE uploads SET last_seen = MAX(last_seen, ?), "
                        "seen_count = seen_count + 1 WHERE sha256 = ?",
                        (now, digest),
                    )
                    connection.execute("COMMIT")
                    in_transaction = False
                    effective_last_seen = max(str(row["last_seen"]), now)
                    record = UploadRecord(
                        sha256=digest,
                        size=len(payload),
                        first_seen=row["first_seen"],
                        last_seen=effective_last_seen,
                        seen_count=int(row["seen_count"]) + 1,
                        duplicate=True,
                    )
                    self._harden_sqlite_permissions()
                    return record

                self._atomic_write_blob(digest, payload)
                connection.execute(
                    "INSERT INTO uploads "
                    "(sha256, size, first_seen, last_seen, seen_count, meta_json) "
                    "VALUES (?, ?, ?, ?, 1, ?)",
                    (digest, len(payload), now, now, meta_json),
                )
                connection.execute("COMMIT")
                in_transaction = False
                record = UploadRecord(
                    sha256=digest,
                    size=len(payload),
                    first_seen=now,
                    last_seen=now,
                    seen_count=1,
                    duplicate=False,
                )
                self._harden_sqlite_permissions()
                return record
            finally:
                if in_transaction:
                    try:
                        connection.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                connection.close()


def _json_bytes(payload: object) -> bytes:
    return json.dumps(
        payload, ensure_ascii=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _connection_limit_response() -> bytes:
    body = _json_bytes(
        {
            "ok": False,
            "error": "connection_limit",
            "message": "Too many active connections; retry shortly.",
        }
    )
    headers = [
        "HTTP/1.1 503 Service Unavailable",
        "Content-Type: application/json; charset=utf-8",
        f"Content-Length: {len(body)}",
        "Connection: close",
        "Retry-After: 1",
    ]
    headers.extend(f"{name}: {value}" for name, value in _CORS_HEADERS)
    return ("\r\n".join(headers) + "\r\n\r\n").encode("ascii") + body


def _route_label(path: object) -> str:
    if not isinstance(path, str):
        return "other"
    bare = path.split("?", 1)[0]
    if bare == HEALTH_PATH or bare == SESSIONS_PATH:
        return bare
    return "other"


def _safe_method(method: object) -> str:
    if method in {"GET", "POST", "OPTIONS", "HEAD", "PUT", "DELETE", "PATCH"}:
        return str(method)
    return "OTHER"


class FlashCollectorHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "s1-flash-collector"
    sys_version = ""

    def setup(self) -> None:
        now = time.monotonic()
        deadline = getattr(self.server._connection_state, "deadline", None)
        if deadline is None:
            deadline = now + self.server.request_timeout
        self._deadline = float(deadline)
        self.timeout = max(0.001, self._deadline - now)
        self._response_started = False
        # parse_request() normally initializes these. A request-line limit can
        # fire before parse_request() runs, yet error responses still need the
        # BaseHTTPRequestHandler request attributes to write an HTTP status.
        self.request_version = self.default_request_version
        self.command = None
        self.path = None
        self.requestline = ""
        super().setup()
        old_rfile = self.rfile
        self.rfile = ConnectionDeadlineReader(
            self.connection,
            self._deadline,
            max_header_lines=self.server.max_header_lines,
            max_header_bytes=self.server.max_header_bytes,
        )
        # The stdlib setup's BufferedReader has not been read from. Drop its
        # extra file reference; the original socket stays open for wfile and
        # our direct-recv reader.
        old_rfile.close()

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except HeaderLimitExceeded:
            # A too-large request line is raised before parse_request() gets a
            # chance to convert header exceptions into a JSON 431 response.
            self.close_connection = True
            if not self._response_started:
                try:
                    self.send_error(HTTPStatus.REQUEST_HEADER_FIELDS_TOO_LARGE)
                except (OSError, ValueError):
                    pass

    # ---- deliberately minimal, non-reflective access logging -------------
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def log_error(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        try:
            status = int(code)
        except (TypeError, ValueError):
            status = 0
        line = (
            f"{_safe_method(getattr(self, 'command', None))} "
            f"{_route_label(getattr(self, 'path', None))} {status}\n"
        )
        with _LOG_LOCK:
            try:
                sys.stderr.write(line)
                sys.stderr.flush()
            except (OSError, ValueError):
                pass

    # ---- response helpers ------------------------------------------------
    def _start_response(
        self,
        status: int,
        content_type: str | None,
        content_length: int,
        extra_headers: Sequence[tuple[str, str]] = (),
    ) -> None:
        if self._response_started:
            return
        # parse_request() leaves request_version at its default "HTTP/0.9"
        # when the request line itself is malformed. BaseHTTPRequestHandler
        # suppresses all headers for that version, which would strip the HTTP
        # status line and CORS from parser-level errors. Treat such traffic as
        # HTTP/1.1 so even those errors are complete, bounded JSON responses.
        if getattr(self, "request_version", self.default_request_version) == "HTTP/0.9":
            self.request_version = self.protocol_version
        self._response_started = True
        self.close_connection = True
        try:
            self.send_response(status)
            if content_type is not None:
                self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(content_length))
            self.send_header("Connection", "close")
            for name, value in _CORS_HEADERS:
                self.send_header(name, value)
            if status == 401:
                self.send_header("WWW-Authenticate", "Bearer")
            for name, value in extra_headers:
                self.send_header(name, value)
            self.end_headers()
        except (OSError, ValueError):
            self.close_connection = True

    def _send_json(
        self,
        status: int,
        payload: object,
        extra_headers: Sequence[tuple[str, str]] = (),
    ) -> None:
        if self._response_started:
            return
        body = _json_bytes(payload)
        self._start_response(
            status, "application/json; charset=utf-8", len(body), extra_headers
        )
        if getattr(self, "command", None) == "HEAD":
            return
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except (OSError, ValueError):
            self.close_connection = True
            return
        if status >= 400:
            # We may reject before consuming a (bounded-size) request body or
            # an over-limit header block. On Windows, closing with unread
            # kernel input can turn the FIN into RST and discard the JSON error.
            # Discard only already-available bytes, non-blocking and capped;
            # this never waits for a slow sender.
            self._discard_available_input()

    def _discard_available_input(self, max_bytes: int = 65536) -> None:
        try:
            self.connection.setblocking(False)
        except OSError:
            return
        remaining = max_bytes
        while remaining > 0:
            try:
                chunk = self.connection.recv(min(8192, remaining))
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                break
            if not chunk:
                break
            remaining -= len(chunk)

    def _send_empty(self, status: int) -> None:
        if self._response_started:
            return
        self._start_response(status, None, 0)

    def _send_problem(self, problem: ApiProblem) -> None:
        self._send_json(
            problem.status,
            {"ok": False, "error": problem.code, "message": problem.message},
            problem.headers,
        )

    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ) -> None:
        """Replace BaseHTTPRequestHandler's HTML errors with bounded JSON errors."""
        try:
            status = int(code)
        except (TypeError, ValueError):
            status = 500
        if not 400 <= status <= 599:
            status = 500
        try:
            phrase = HTTPStatus(status).phrase
        except ValueError:
            phrase = "Request failed."
        body = {
            "ok": False,
            "error": "http_error",
            "message": phrase,
        }
        # Never include the parser's message/explain: they can reflect request data.
        self._send_json(status, body)

    def _dispatch_safely(self, operation: Callable[[], None]) -> None:
        try:
            operation()
        except ApiProblem as problem:
            self._send_problem(problem)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except TimeoutError:
            self.close_connection = True
        except Exception:
            # Static response only: no exception text, stack, paths, headers or token.
            if not self._response_started:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error": "internal_error",
                        "message": "The request could not be processed.",
                    },
                )
            else:
                self.close_connection = True

    # ---- request validation ---------------------------------------------
    def _path(self) -> str:
        raw = getattr(self, "path", "")
        if not isinstance(raw, str):
            return ""
        return raw.split("?", 1)[0]

    @staticmethod
    def _not_found() -> ApiProblem:
        return ApiProblem(404, "not_found", "Route not found.")

    @staticmethod
    def _method_not_allowed(allowed: str) -> ApiProblem:
        return ApiProblem(
            405,
            "method_not_allowed",
            "Method not allowed for this route.",
            (("Allow", allowed),),
        )

    def _require_auth(self) -> None:
        values = self.headers.get_all("Authorization") or []
        authorized = False
        if len(values) == 1:
            try:
                parts = values[0].strip().split(None, 1)
            except (AttributeError, ValueError):
                parts = []
            if len(parts) == 2 and parts[0].lower() == "bearer":
                credential = parts[1].strip()
                if credential:
                    try:
                        candidate = credential.encode("utf-8")
                    except UnicodeEncodeError:
                        candidate = b""
                    if candidate:
                        # Compare against every configured token; compare_digest
                        # returns only a boolean and is safe for unequal lengths.
                        for expected in self.server._token_bytes:
                            if hmac.compare_digest(candidate, expected):
                                authorized = True
        if not authorized:
            raise ApiProblem(
                401, "unauthorized", "A valid Bearer token is required."
            )

    def _content_type(self) -> str:
        values = self.headers.get_all("Content-Type") or []
        if len(values) != 1:
            raise ApiProblem(
                415,
                "unsupported_media_type",
                "Use application/vnd.s1.sft or application/octet-stream.",
            )
        media_type = values[0].split(";", 1)[0].strip().lower()
        if media_type not in _ALLOWED_CONTENT_TYPES:
            raise ApiProblem(
                415,
                "unsupported_media_type",
                "Use application/vnd.s1.sft or application/octet-stream.",
            )
        return media_type

    def _content_length(self) -> int:
        if self.headers.get_all("Transfer-Encoding") is not None:
            raise ApiProblem(
                400,
                "transfer_encoding_not_supported",
                "Transfer-Encoding is not supported; send a Content-Length.",
            )
        values = self.headers.get_all("Content-Length") or []
        if not values:
            raise ApiProblem(
                400, "length_required", "A valid Content-Length header is required."
            )
        if len(values) != 1:
            raise ApiProblem(
                400, "invalid_content_length", "Content-Length must appear once."
            )
        raw = values[0].strip()
        if not raw or not raw.isascii() or not raw.isdigit():
            raise ApiProblem(
                400,
                "invalid_content_length",
                "Content-Length must be a non-negative decimal integer.",
            )
        normalized = raw.lstrip("0") or "0"
        max_text = str(MAX_SFT_BYTES)
        if len(normalized) > len(max_text) or (
            len(normalized) == len(max_text) and normalized > max_text
        ):
            raise ApiProblem(
                413,
                "payload_too_large",
                "The SFT1 request body may not exceed 16468 bytes.",
            )
        return int(normalized)

    def _read_body(self, length: int) -> bytes:
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            try:
                chunk = self.rfile.read(min(remaining, 65536))
            except TimeoutError:
                raise ApiProblem(
                    408, "request_timeout", "The request body was not received in time."
                ) from None
            except (ConnectionError, OSError):
                raise ApiProblem(
                    400, "incomplete_body", "The request body ended before Content-Length."
                ) from None
            if not chunk:
                raise ApiProblem(
                    400, "incomplete_body", "The request body ended before Content-Length."
                )
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _metadata_from_header(self) -> str | None:
        values = self.headers.get_all("X-Flash-Meta")
        if values is None:
            return None
        if len(values) != 1:
            raise ApiProblem(
                400, "invalid_metadata", "X-Flash-Meta must appear at most once."
            )
        try:
            return decode_metadata_header(values[0])
        except ValueError:
            raise ApiProblem(
                400,
                "invalid_metadata",
                "X-Flash-Meta must be base64url-encoded UTF-8 JSON object text.",
            ) from None

    # ---- routes ----------------------------------------------------------
    def _get(self) -> None:
        path = self._path()
        if path == HEALTH_PATH:
            self._send_json(
                200, {"ok": True, "service": "s1-flash-collector", "api": 1}
            )
        elif path == SESSIONS_PATH:
            raise self._method_not_allowed("POST, OPTIONS")
        else:
            raise self._not_found()

    def _options(self) -> None:
        path = self._path()
        if path == SESSIONS_PATH:
            self._send_empty(204)
        elif path == HEALTH_PATH:
            raise self._method_not_allowed("GET")
        else:
            raise self._not_found()

    def _post(self) -> None:
        path = self._path()
        if path == HEALTH_PATH:
            raise self._method_not_allowed("GET")
        if path != SESSIONS_PATH:
            raise self._not_found()

        allowed, retry_after = self.server.limiter.check(self.client_address[0])
        if not allowed:
            raise ApiProblem(
                429,
                "rate_limited",
                "Too many upload attempts; retry later.",
                (("Retry-After", str(retry_after)),),
            )

        self._require_auth()
        self._content_type()
        length = self._content_length()
        body = self._read_body(length)
        meta_json = self._metadata_from_header()
        validate_sft(body)
        digest = hashlib.sha256(body).hexdigest()
        record = self.server.storage.save(digest, body, meta_json)
        self._send_json(
            200 if record.duplicate else 201,
            {
                "ok": True,
                "id": digest,
                "sha256": digest,
                "size": record.size,
                "duplicate": record.duplicate,
                "received_at": record.first_seen,
            },
        )

    def _other_method(self) -> None:
        path = self._path()
        if path == HEALTH_PATH:
            raise self._method_not_allowed("GET")
        if path == SESSIONS_PATH:
            raise self._method_not_allowed("POST, OPTIONS")
        raise self._not_found()

    def do_GET(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler convention)
        self._dispatch_safely(self._get)

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch_safely(self._post)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._dispatch_safely(self._options)

    # BaseHTTPRequestHandler dispatches do_HEAD, do_PUT, etc. through these names;
    # wrap the shared handler in the same error boundary as the primary verbs.
    def _dispatch_other(self) -> None:
        self._dispatch_safely(self._other_method)

    do_HEAD = _dispatch_other  # type: ignore[assignment]
    do_PUT = _dispatch_other  # type: ignore[assignment]
    do_DELETE = _dispatch_other  # type: ignore[assignment]
    do_PATCH = _dispatch_other  # type: ignore[assignment]


class FlashCollectorServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR permits a second listener on the same address
    # and port, which can steal Bearer credentials. Bind exclusively there.
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False
    request_queue_size = 128

    def __init__(self, config: CollectorConfig, tokens: tuple[str, ...]) -> None:
        self.config = config
        self.request_timeout = float(config.request_timeout)
        self.max_header_lines = config.max_header_lines
        self.max_header_bytes = config.max_header_bytes
        self._token_bytes = tuple(token.encode("ascii") for token in tokens)
        self.storage = CollectorStorage(config.data_dir)
        self.limiter = SlidingWindowRateLimiter(
            config.per_ip_rate_limit, config.global_rate_limit
        )
        self.connection_limiter = ConnectionLimiter(
            config.max_connections, config.max_connections_per_ip
        )
        self._connection_state = threading.local()
        self._busy_response = _connection_limit_response()
        self._worker_sequence = itertools.count(1)
        self._workers_lock = threading.Lock()
        self._workers: set[threading.Thread] = set()
        super().__init__((config.host, config.port), FlashCollectorHandler)

    def server_bind(self) -> None:
        if os.name == "nt":
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is None:
                raise OSError(
                    "SO_EXCLUSIVEADDRUSE is unavailable; refusing to bind on Windows"
                )
            # Must be set before bind and before listen. With the inherited
            # allow_reuse_address disabled, Windows then rejects any second
            # bind/listen on this address and port, including from a process
            # that requests SO_REUSEADDR.
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()

    def _reject_busy_connection(self, request: socket.socket) -> None:
        """Best-effort lock-free 503 on the accept thread, then close at once."""
        try:
            request.setblocking(False)
            request.send(self._busy_response)
        except OSError:
            pass
        finally:
            try:
                self.shutdown_request(request)
            except OSError:
                pass

    def process_request(self, request: socket.socket, client_address: object) -> None:
        accepted_at = time.monotonic()
        source_ip = str(client_address[0])  # type: ignore[index]
        try:
            request.settimeout(self.request_timeout)
        except OSError:
            try:
                self.shutdown_request(request)
            except OSError:
                pass
            return
        if not self.connection_limiter.try_acquire(source_ip):
            self._reject_busy_connection(request)
            return

        worker: threading.Thread | None = None
        try:
            worker = threading.Thread(
                target=self._serve_connection,
                args=(request, client_address, accepted_at, source_ip),
                name=f"s1-flash-collector-worker-{next(self._worker_sequence)}",
                daemon=True,
            )
            with self._workers_lock:
                self._workers.add(worker)
            worker.start()
        except BaseException:
            if worker is not None:
                with self._workers_lock:
                    self._workers.discard(worker)
            self.connection_limiter.release(source_ip)
            try:
                self.shutdown_request(request)
            except OSError:
                pass
            raise

    def _serve_connection(
        self,
        request: socket.socket,
        client_address: object,
        accepted_at: float,
        source_ip: str,
    ) -> None:
        deadline = accepted_at + self.request_timeout
        self._connection_state.deadline = deadline
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            request.settimeout(remaining)
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self._connection_state.deadline = None
            try:
                try:
                    self.shutdown_request(request)
                except OSError:
                    pass
            finally:
                self.connection_limiter.release(source_ip)
                with self._workers_lock:
                    self._workers.discard(threading.current_thread())

    @property
    def active_worker_count(self) -> int:
        with self._workers_lock:
            return len(self._workers)

    def handle_error(self, request: object, client_address: object) -> None:
        # Never emit a default traceback: handler errors are already bounded to
        # static JSON and logs must not acquire unexpected request details.
        return


def create_server(config: CollectorConfig) -> FlashCollectorServer:
    tokens = _validate_config(config)
    return FlashCollectorServer(config, tokens)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Write-only SFT1 FLASH collector. The default bind address is loopback; "
            "terminate TLS at a reverse proxy before serving remote clients."
        )
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=_port_number, default=DEFAULT_PORT, help="TCP port (default: 8787)")
    parser.add_argument("--data", required=True, help="private data directory for SQLite and raw files")
    parser.add_argument(
        "--token",
        default=None,
        metavar="TOKEN[,TOKEN...]",
        help=(
            f"one or more comma-separated Bearer tokens; if omitted, read {TOKEN_ENV}. "
            "Passing a token on the command line may expose it in process listings."
        ),
    )
    parser.add_argument(
        "--rate-limit",
        dest="rate_limit",
        type=_positive_int,
        default=DEFAULT_RATE_LIMIT,
        metavar="N",
        help="per-source-IP POST attempts in a sliding 60 seconds (default: 120)",
    )
    parser.add_argument(
        "--global-rate-limit",
        type=_positive_int,
        default=DEFAULT_RATE_LIMIT,
        metavar="N",
        help="global POST attempts in a sliding 60 seconds (default: 120)",
    )
    parser.add_argument(
        "--timeout",
        type=_positive_float,
        default=DEFAULT_TIMEOUT,
        metavar="SECONDS",
        help="absolute seconds from accept for the whole request (default: 15)",
    )
    parser.add_argument(
        "--max-connections",
        type=_positive_int,
        default=DEFAULT_MAX_CONNECTIONS,
        metavar="N",
        help="global active connection limit; excess gets 503 (default: 32)",
    )
    parser.add_argument(
        "--max-connections-per-ip",
        type=_positive_int,
        default=DEFAULT_MAX_CONNECTIONS_PER_IP,
        metavar="N",
        help="active connections allowed per source IP (default: 32)",
    )
    parser.add_argument(
        "--max-header-lines",
        type=_positive_int,
        default=DEFAULT_MAX_HEADER_LINES,
        metavar="N",
        help="maximum request header field lines (default: 64)",
    )
    parser.add_argument(
        "--max-header-bytes",
        type=_positive_int,
        default=DEFAULT_MAX_HEADER_BYTES,
        metavar="N",
        help="maximum bytes for request line plus all headers (default: 16384)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        tokens = configured_tokens(args.token)
    except ConfigError as exc:
        print(f"collector: {exc}", file=sys.stderr)
        return 2

    # Best-effort private defaults for SQLite's WAL/SHM and any other new files.
    if hasattr(os, "umask"):
        try:
            os.umask(0o077)
        except OSError:
            pass

    config = CollectorConfig(
        host=args.host,
        port=args.port,
        data_dir=args.data,
        tokens=tokens,
        per_ip_rate_limit=args.rate_limit,
        global_rate_limit=args.global_rate_limit,
        request_timeout=args.timeout,
        max_connections=args.max_connections,
        max_connections_per_ip=args.max_connections_per_ip,
        max_header_lines=args.max_header_lines,
        max_header_bytes=args.max_header_bytes,
    )
    try:
        server = create_server(config)
    except (ConfigError, OSError, sqlite3.Error) as exc:
        print(
            f"collector: startup failed ({type(exc).__name__})", file=sys.stderr
        )
        return 1

    bound_host, bound_port = server.server_address[:2]
    print(
        f"s1-flash-collector listening on http://{bound_host}:{bound_port}",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
