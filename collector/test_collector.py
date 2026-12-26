"""Standard-library-only tests for the SFT1 FLASH collector."""

from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from dataclasses import dataclass
from pathlib import Path
from unittest import mock


HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import server as collector  # noqa: E402


UNSET = object()
SERVER_PATH = HERE / "server.py"


def make_sft(
    count: int = 3,
    *,
    magic: int = collector.SFT_MAGIC,
    version: int = 1,
    header_size: int = 80,
    row_size: int = 32,
    flags: int = 0,
    options: int = 0,
    rows: bytes | None = None,
    crc_delta: int = 0,
    session: int = 0x12345678,
    tag: int = 2,
    mapping: int = 1,
    pace_ms: int = 250,
) -> bytes:
    if rows is None:
        rows = b"".join(
            struct.pack(
                "<8I",
                1000 + i * 10,
                2000 + i,
                i % 4,
                100 + i,
                200 + i,
                300 + i,
                1000 + i,
                2,
            )
            for i in range(count)
        )
    header = struct.pack(
        "<20I",
        magic,
        version,
        header_size,
        row_size,
        session,
        tag,
        mapping,
        pace_ms,
        100,
        200,
        300,
        400,
        count,
        flags,
        0,
        1000,
        0x00010001,
        0x00020005,
        options,
        0,
    )
    covered = header + rows
    crc = (zlib.crc32(covered) & 0xFFFFFFFF) ^ crc_delta
    return covered + struct.pack("<I", crc)


def meta_header(value: object, *, padded: bool = False) -> str:
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw)
    if not padded:
        encoded = encoded.rstrip(b"=")
    return encoded.decode("ascii")


def raw_b64(data: bytes, *, padded: bool = True) -> str:
    encoded = base64.urlsafe_b64encode(data)
    if not padded:
        encoded = encoded.rstrip(b"=")
    return encoded.decode("ascii")


def wait_for(predicate: object, timeout: float = 3.0, interval: float = 0.01) -> bool:
    """Poll a condition in tests that wait for worker-thread cleanup."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():  # type: ignore[operator]
            return True
        time.sleep(interval)
    return bool(predicate())  # type: ignore[operator]


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> object:
        return json.loads(self.body.decode("utf-8"))


def parse_raw_response(data: bytes) -> Response:
    head, separator, body = data.partition(b"\r\n\r\n")
    if not separator:
        raise AssertionError(f"incomplete HTTP response: {data[:200]!r}")
    lines = head.split(b"\r\n")
    parts = lines[0].decode("ascii", "replace").split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/"):
        raise AssertionError(f"invalid HTTP status line: {lines[0]!r}")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, colon, value = line.partition(b":")
        if not colon:
            raise AssertionError(f"invalid HTTP header line: {line!r}")
        headers[name.decode("ascii").strip().lower()] = value.decode("iso-8859-1").strip()
    return Response(int(parts[1]), headers, body)


class CollectorHTTPCase(unittest.TestCase):
    per_ip_rate_limit = 10000
    global_rate_limit = 10000
    request_timeout = 2.0
    max_connections = collector.DEFAULT_MAX_CONNECTIONS
    max_connections_per_ip = collector.DEFAULT_MAX_CONNECTIONS_PER_IP
    max_header_lines = collector.DEFAULT_MAX_HEADER_LINES
    max_header_bytes = collector.DEFAULT_MAX_HEADER_BYTES

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="s1-collector-test-")
        self.data_dir = Path(self._temp.name) / "private-data"
        self.token = "test-INGEST-" + secrets.token_hex(12)
        self.alt_token = "test-ALT-" + secrets.token_hex(12)
        config = collector.CollectorConfig(
            host="127.0.0.1",
            port=0,
            data_dir=self.data_dir,
            tokens=(self.token, self.alt_token),
            per_ip_rate_limit=self.per_ip_rate_limit,
            global_rate_limit=self.global_rate_limit,
            request_timeout=self.request_timeout,
            max_connections=self.max_connections,
            max_connections_per_ip=self.max_connections_per_ip,
            max_header_lines=self.max_header_lines,
            max_header_bytes=self.max_header_bytes,
        )
        self.server = collector.create_server(config)
        self.host, self.port = self.server.server_address[:2]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())
        self.server.server_close()
        self._temp.cleanup()

    @property
    def sessions_path(self) -> str:
        return collector.SESSIONS_PATH

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        connection = http.client.HTTPConnection(self.host, self.port, timeout=8)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            data = response.read()
            return Response(
                response.status,
                {name.lower(): value for name, value in response.getheaders()},
                data,
            )
        finally:
            connection.close()

    def auth_headers(self, token: object = UNSET) -> dict[str, str]:
        actual = self.token if token is UNSET else token
        headers: dict[str, str] = {}
        if actual is not None:
            headers["Authorization"] = f"Bearer {actual}"
        return headers

    def post_sft(
        self,
        body: bytes,
        *,
        meta: str | object = UNSET,
        token: object = UNSET,
        content_type: str | None = "application/vnd.s1.sft",
    ) -> Response:
        headers = self.auth_headers(token)
        if content_type is not None:
            headers["Content-Type"] = content_type
        if meta is not UNSET:
            headers["X-Flash-Meta"] = str(meta)
        return self.request("POST", self.sessions_path, body=body, headers=headers)

    def raw_exchange(self, request: bytes, *, timeout: float = 5.0) -> Response:
        chunks: list[bytes] = []
        with socket.create_connection((self.host, self.port), timeout=timeout) as sock:
            sock.sendall(request)
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            while True:
                try:
                    chunk = sock.recv(65536)
                except (ConnectionResetError, socket.timeout):
                    break
                if not chunk:
                    break
                chunks.append(chunk)
        return parse_raw_response(b"".join(chunks))

    def raw_post(self, headers: list[str], body: bytes = b"") -> Response:
        lines = [
            f"POST {self.sessions_path} HTTP/1.1",
            f"Host: {self.host}:{self.port}",
            *headers,
            "Connection: close",
            "",
            "",
        ]
        return self.raw_exchange("\r\n".join(lines).encode("ascii") + body)

    def db_rows(self) -> list[dict[str, object]]:
        connection = sqlite3.connect(str(self.data_dir / "collector.sqlite3"), timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT sha256, size, first_seen, last_seen, seen_count, meta_json "
                    "FROM uploads ORDER BY sha256"
                ).fetchall()
            ]
        finally:
            connection.close()

    def stored_files(self) -> list[Path]:
        files_dir = self.data_dir / "files"
        return sorted(path for path in files_dir.rglob("*.sft") if path.is_file())

    def temporary_files(self) -> list[Path]:
        files_dir = self.data_dir / "files"
        return sorted(path for path in files_dir.rglob("*.tmp") if path.is_file())

    def assert_no_uploads(self) -> None:
        self.assertEqual(self.db_rows(), [])
        self.assertEqual(self.stored_files(), [])
        self.assertEqual(self.temporary_files(), [])

    def assert_cors(self, response: Response) -> None:
        headers = response.headers
        self.assertEqual(headers.get("access-control-allow-origin"), "*")
        methods = {
            item.strip().upper()
            for item in headers.get("access-control-allow-methods", "").split(",")
        }
        self.assertTrue({"POST", "OPTIONS", "GET"} <= methods)
        allowed_headers = {
            item.strip().lower()
            for item in headers.get("access-control-allow-headers", "").split(",")
        }
        self.assertTrue(
            {"content-type", "authorization", "x-flash-meta"} <= allowed_headers
        )
        self.assertGreater(int(headers.get("access-control-max-age", "0")), 0)
        self.assertNotIn("access-control-allow-credentials", headers)
        self.assertEqual(headers.get("connection", "").lower(), "close")
        self.assertIn("content-length", headers)
        self.assertGreaterEqual(int(headers["content-length"]), 0)

    def assert_json_error(
        self, response: Response, status: int, error: str | None = None
    ) -> dict[str, object]:
        self.assertEqual(response.status, status, response.body[:300])
        self.assertEqual(
            response.headers.get("content-type", "").split(";", 1)[0],
            "application/json",
        )
        body = response.json()
        self.assertIsInstance(body, dict)
        self.assertIs(body["ok"], False)
        self.assertIsInstance(body["error"], str)
        self.assertTrue(body["error"])
        self.assertIsInstance(body["message"], str)
        if error is not None:
            self.assertEqual(body["error"], error)
        self.assert_cors(response)
        return body  # type: ignore[return-value]

    def assert_success(self, response: Response, status: int, digest: str, size: int) -> dict[str, object]:
        self.assertEqual(response.status, status, response.body[:300])
        self.assert_cors(response)
        self.assertEqual(
            response.headers.get("content-type", "").split(";", 1)[0],
            "application/json",
        )
        self.assertEqual(int(response.headers["content-length"]), len(response.body))
        payload = response.json()
        self.assertEqual(
            set(payload),
            {"ok", "id", "sha256", "size", "duplicate", "received_at"},
        )
        self.assertIs(payload["ok"], True)
        self.assertEqual(payload["id"], digest)
        self.assertEqual(payload["sha256"], digest)
        self.assertEqual(payload["size"], size)
        self.assertIs(payload["duplicate"], status == 200)
        self.assertRegex(
            payload["received_at"],
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$",
        )
        return payload  # type: ignore[return-value]


class ApiAndValidationTests(CollectorHTTPCase):
    def test_health_is_public_minimal_json(self) -> None:
        response = self.request("GET", collector.HEALTH_PATH)
        self.assertEqual(response.status, 200)
        self.assert_cors(response)
        self.assertEqual(
            response.body,
            b'{"ok":true,"service":"s1-flash-collector","api":1}',
        )
        self.assertEqual(int(response.headers["content-length"]), len(response.body))
        self.assertNotIn(self.token.encode(), response.body)
        self.assertEqual(response.headers.get("cache-control"), None)

    def test_options_preflight_for_other_localhost_origin(self) -> None:
        headers = {
            "Origin": "http://127.0.0.1:43123",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": (
                "authorization, content-type, x-flash-meta"
            ),
        }
        response = self.request("OPTIONS", self.sessions_path, headers=headers)
        self.assertEqual(response.status, 204)
        self.assertEqual(response.body, b"")
        self.assertEqual(response.headers.get("content-length"), "0")
        self.assert_cors(response)
        self.assertNotIn("access-control-allow-credentials", response.headers)
        self.assertIn("authorization", response.headers["access-control-allow-headers"].lower())
        self.assertIn("x-flash-meta", response.headers["access-control-allow-headers"].lower())
        self.assertGreater(int(response.headers["access-control-max-age"]), 0)

    def test_preflight_without_origin_still_has_cors_contract_headers(self) -> None:
        response = self.request("OPTIONS", self.sessions_path)
        self.assertEqual(response.status, 204)
        self.assert_cors(response)

    def test_missing_and_bad_tokens_are_401_without_storage(self) -> None:
        body = make_sft()
        cases = [
            ("missing", None, {}),
            ("wrong", "not-the-token", {}),
            ("empty credential", None, {"Authorization": "Bearer "}),
            ("wrong scheme", None, {"Authorization": f"Basic {self.token}"}),
            ("duplicate headers", None, {}),
        ]
        for name, token, extra in cases:
            with self.subTest(name=name):
                if name == "duplicate headers":
                    raw = self.raw_post(
                        [
                            f"Authorization: Bearer {self.token}",
                            "Authorization: Bearer no",
                            "Content-Type: application/vnd.s1.sft",
                            f"Content-Length: {len(body)}",
                        ],
                        body,
                    )
                    response = raw
                else:
                    headers = self.auth_headers(token)
                    headers.update(extra)
                    headers["Content-Type"] = "application/vnd.s1.sft"
                    response = self.request(
                        "POST", self.sessions_path, body=body, headers=headers
                    )
                self.assert_json_error(response, 401, "unauthorized")
                self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
                self.assertNotIn(self.token.encode(), response.body)
        self.assert_no_uploads()

    def test_multiple_configured_tokens_are_accepted(self) -> None:
        first = make_sft(session=111)
        second = make_sft(session=222)
        response = self.post_sft(first, token=self.token)
        self.assert_success(response, 201, hashlib.sha256(first).hexdigest(), len(first))
        response = self.post_sft(second, token=self.alt_token)
        self.assert_success(response, 201, hashlib.sha256(second).hexdigest(), len(second))
        self.assertEqual(len(self.db_rows()), 2)
        self.assertEqual(
            collector.configured_tokens(" alpha , beta,alpha ", {}),
            ("alpha", "beta"),
        )
        self.assertEqual(
            collector.configured_tokens(None, {collector.TOKEN_ENV: "env-a,env-b"}),
            ("env-a", "env-b"),
        )

    def test_valid_new_then_duplicate_is_idempotent(self) -> None:
        body = make_sft(count=3)
        digest = hashlib.sha256(body).hexdigest()
        first = self.post_sft(body, token=self.token)
        payload = self.assert_success(first, 201, digest, len(body))
        first_seen = payload["received_at"]
        self.assertNotIn(self.token.encode(), first.body)
        self.assertNotIn(self.token.encode("utf-8"), first.headers.get("server", "").encode())
        self.assertEqual(first.headers.get("access-control-allow-origin"), "*")

        expected_path = self.data_dir / "files" / digest[:2] / f"{digest}.sft"
        self.assertEqual(self.stored_files(), [expected_path])
        self.assertEqual(expected_path.read_bytes(), body)
        self.assertEqual(self.temporary_files(), [])
        rows = self.db_rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["sha256"], digest)
        self.assertEqual(row["size"], len(body))
        self.assertEqual(row["first_seen"], first_seen)
        self.assertEqual(row["last_seen"], first_seen)
        self.assertEqual(row["seen_count"], 1)
        self.assertIsNone(row["meta_json"])

        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(expected_path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(expected_path.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(self.data_dir.stat().st_mode), 0o700)

        # A duplicate may use the other media type and a different valid token.
        duplicate = self.post_sft(
            body,
            token=self.alt_token,
            content_type="application/octet-stream; charset=binary",
            meta=meta_header({"ignored_on_duplicate": True}),
        )
        second_payload = self.assert_success(duplicate, 200, digest, len(body))
        self.assertEqual(second_payload["received_at"], first_seen)
        self.assertIs(second_payload["duplicate"], True)
        self.assertEqual(self.stored_files(), [expected_path])
        self.assertEqual(expected_path.read_bytes(), body)
        rows = self.db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["seen_count"], 2)
        self.assertEqual(rows[0]["first_seen"], first_seen)
        self.assertGreaterEqual(rows[0]["last_seen"], first_seen)
        # Only the first receipt's metadata is retained in uploads.meta_json.
        self.assertIsNone(rows[0]["meta_json"])
        self.assertEqual(self.temporary_files(), [])

    def test_maximum_size_sft_with_all_known_flag_and_option_bits(self) -> None:
        body = make_sft(count=512, flags=0xFF, options=0x0F)
        self.assertEqual(len(body), collector.MAX_SFT_BYTES)
        response = self.post_sft(body, content_type="application/octet-stream")
        self.assert_success(response, 201, hashlib.sha256(body).hexdigest(), len(body))
        rows = self.db_rows()
        self.assertEqual(rows[0]["size"], len(body))
        self.assertEqual(self.stored_files()[0].read_bytes(), body)

    def test_metadata_is_decoded_validated_and_stored_as_json(self) -> None:
        body = make_sft(session=333)
        meta = {
            "note": "测试 / test",
            "power_w": 200,
            "draft": False,
            "maybe": None,
            "nested": {"arr": [1, 2.5, True]},
        }
        encoded = meta_header(meta, padded=False)
        response = self.post_sft(body, meta=encoded)
        digest = hashlib.sha256(body).hexdigest()
        self.assert_success(response, 201, digest, len(body))
        self.assertNotIn(encoded.encode(), response.body)
        self.assertNotIn(b"power_w", response.body)
        stored = self.db_rows()[0]["meta_json"]
        self.assertIsInstance(stored, str)
        self.assertEqual(json.loads(stored), meta)
        # Canonical storage: sorted, compact, unescaped Unicode.
        self.assertEqual(stored, json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        self.assertIn("测试", stored)

        # Padding is optional; {} is a valid object and is distinct from NULL.
        second = make_sft(session=334)
        response = self.post_sft(second, meta=meta_header({}, padded=True))
        digest2 = hashlib.sha256(second).hexdigest()
        self.assert_success(response, 201, digest2, len(second))
        by_sha = {row["sha256"]: row for row in self.db_rows()}
        self.assertEqual(by_sha[digest2]["meta_json"], "{}")

    def test_metadata_of_exactly_4096_bytes_is_accepted(self) -> None:
        prefix = b'{"note":"'
        suffix = b'"}'
        raw_meta = prefix + b"a" * (collector.MAX_META_BYTES - len(prefix) - len(suffix)) + suffix
        self.assertEqual(len(raw_meta), 4096)
        encoded = raw_b64(raw_meta, padded=True)
        self.assertEqual(len(encoded), collector.MAX_META_B64_CHARS)
        body = make_sft(session=335)
        response = self.post_sft(body, meta=encoded)
        self.assert_success(response, 201, hashlib.sha256(body).hexdigest(), len(body))
        stored = self.db_rows()[0]["meta_json"]
        self.assertEqual(len(stored.encode("utf-8")), 4096)
        self.assertEqual(json.loads(stored)["note"], "a" * (4096 - len(prefix) - len(suffix)))

    def test_invalid_metadata_is_400_without_storage(self) -> None:
        deep: object = {"leaf": 1}
        for _ in range(5):
            deep = {"nested": deep}
        padded_json = raw_b64(b'{"a":1}', padded=True)
        invalid_values: list[tuple[str, str]] = [
            ("empty", ""),
            ("bad alphabet", "not+base64/***"),
            ("bad padding", padded_json + "="),
            ("bad partial padding", raw_b64(b'{"a":1}', padded=False) + "="),
            ("noncanonical trailing bits", "eyJhIjoxfR"),  # valid-ish shape, non-zero pad bits
            ("invalid base64 length", "abcde"),
            ("non-utf8 bytes", raw_b64(b"\xff\xfe")),
            ("invalid json", raw_b64(b"{broken")),
            ("top-level array", raw_b64(b"[1,2,3]")),
            ("top-level string", raw_b64(b'"hello"')),
            ("top-level null", raw_b64(b"null")),
            ("duplicate keys", raw_b64(b'{"x":1,"x":2}')),
            ("NaN constant", raw_b64(b'{"x":NaN}')),
            ("infinite overflow", raw_b64(b'{"x":1e400}')),
            ("lone surrogate", raw_b64(b'{"x":"\\ud800"}')),
            ("nested too deep", raw_b64(json.dumps(deep).encode("utf-8"))),
            ("over 4096 decoded bytes", raw_b64(b'{"x":"' + b"a" * 4100 + b'"}')),
        ]
        for name, encoded in invalid_values:
            with self.subTest(name=name):
                try:
                    decoded = collector.decode_metadata_header(encoded)
                except ValueError:
                    pass
                else:
                    self.fail(f"decoder unexpectedly accepted {name}: {decoded!r}")
                response = self.post_sft(make_sft(), meta=encoded)
                self.assert_json_error(response, 400, "invalid_metadata")
        self.assert_no_uploads()

    def test_multiple_metadata_headers_are_rejected(self) -> None:
        body = make_sft()
        encoded = meta_header({"ok": True})
        response = self.raw_post(
            [
                f"Authorization: Bearer {self.token}",
                "Content-Type: application/vnd.s1.sft",
                f"Content-Length: {len(body)}",
                f"X-Flash-Meta: {encoded}",
                f"X-Flash-Meta: {encoded}",
            ],
            body,
        )
        self.assert_json_error(response, 400, "invalid_metadata")
        self.assert_no_uploads()

    def test_bad_sft_matrix_is_rejected_without_any_storage(self) -> None:
        valid = make_sft(count=2)
        cases: list[tuple[str, bytes, int]] = [
            ("too short 0", b"", 422),
            ("too short 5", b"short", 422),
            ("truncated valid", valid[:-10], 422),
            ("magic", make_sft(magic=0x32544653), 422),
            ("version", make_sft(version=2), 422),
            ("header size", make_sft(header_size=84), 422),
            ("row size", make_sft(row_size=28), 422),
            ("count above 512", make_sft(count=513, rows=b""), 422),
            ("count length mismatch", make_sft(count=2, rows=b"\x00" * 32), 422),
            ("crc", make_sft(crc_delta=1), 422),
            ("flags above 255", make_sft(flags=0x100), 422),
            ("options above 15", make_sft(options=0x10), 422),
            ("body above maximum", b"\x00" * (collector.MAX_SFT_BYTES + 1), 413),
        ]
        for name, body, expected_status in cases:
            with self.subTest(name=name):
                response = self.post_sft(body)
                error = "payload_too_large" if expected_status == 413 else "invalid_sft"
                payload = self.assert_json_error(response, expected_status, error)
                self.assertNotIn("Traceback", payload["message"])
                self.assertNotIn(self.token, payload["message"])
        self.assert_no_uploads()

    def test_content_type_is_required_and_restricted(self) -> None:
        body = make_sft()
        cases = [
            ("missing", None),
            ("plain text", "text/plain"),
            ("json", "application/json"),
            ("lookalike", "application/vnd.s1.sft+json"),
            ("unknown", "application/x-whatever"),
        ]
        for name, content_type in cases:
            with self.subTest(name=name):
                response = self.post_sft(body, content_type=content_type)
                self.assert_json_error(response, 415, "unsupported_media_type")
        # Media type is case-insensitive and parameters are permitted.
        response = self.post_sft(body, content_type="Application/Vnd.S1.Sft; charset=binary")
        self.assert_success(response, 201, hashlib.sha256(body).hexdigest(), len(body))
        self.assertEqual(len(self.db_rows()), 1)

    def test_content_length_raw_edge_cases(self) -> None:
        body = make_sft()
        auth = f"Authorization: Bearer {self.token}"
        ctype = "Content-Type: application/vnd.s1.sft"
        cases: list[tuple[str, list[str], bytes, int, str]] = [
            ("missing", [auth, ctype], b"", 400, "length_required"),
            ("negative", [auth, ctype, "Content-Length: -1"], b"", 400, "invalid_content_length"),
            ("nonnumeric", [auth, ctype, "Content-Length: abc"], b"", 400, "invalid_content_length"),
            ("plus sign", [auth, ctype, f"Content-Length: +{len(body)}"], b"", 400, "invalid_content_length"),
            ("fraction", [auth, ctype, "Content-Length: 1.5"], b"", 400, "invalid_content_length"),
            ("duplicate", [auth, ctype, f"Content-Length: {len(body)}", f"Content-Length: {len(body)}"], body, 400, "invalid_content_length"),
            ("comma combined", [auth, ctype, f"Content-Length: {len(body)}, {len(body)}"], b"", 400, "invalid_content_length"),
            ("transfer encoding chunked", [auth, ctype, "Transfer-Encoding: chunked"], b"5\r\nhello\r\n0\r\n\r\n", 400, "transfer_encoding_not_supported"),
            ("CL plus transfer encoding", [auth, ctype, f"Content-Length: {len(body)}", "Transfer-Encoding: chunked"], body, 400, "transfer_encoding_not_supported"),
            ("CL above limit", [auth, ctype, f"Content-Length: {collector.MAX_SFT_BYTES + 1}"], b"", 413, "payload_too_large"),
            ("huge CL text", [auth, ctype, "Content-Length: " + "9" * 6000], b"", 413, "payload_too_large"),
            ("truncated small body", [auth, ctype, f"Content-Length: {len(body)}"], body[:10], 400, "incomplete_body"),
        ]
        for name, headers, raw_body, expected_status, error in cases:
            with self.subTest(name=name):
                response = self.raw_post(headers, raw_body)
                self.assert_json_error(response, expected_status, error)
        self.assert_no_uploads()

    def test_unknown_routes_and_wrong_methods_are_json_with_cors(self) -> None:
        body = make_sft()
        get_missing = self.request("GET", "/api/flash/v1/nope")
        self.assert_json_error(get_missing, 404, "not_found")
        post_missing = self.request(
            "POST",
            "/api/flash/v1/nope",
            body=body,
            headers={**self.auth_headers(), "Content-Type": "application/vnd.s1.sft"},
        )
        self.assert_json_error(post_missing, 404, "not_found")
        options_missing = self.request("OPTIONS", "/api/flash/v1/nope")
        self.assert_json_error(options_missing, 404, "not_found")
        wrong_get = self.request("GET", self.sessions_path)
        self.assert_json_error(wrong_get, 405, "method_not_allowed")
        self.assertEqual(wrong_get.headers.get("allow"), "POST, OPTIONS")
        wrong_post = self.request("POST", collector.HEALTH_PATH, body=b"", headers=self.auth_headers())
        self.assert_json_error(wrong_post, 405, "method_not_allowed")
        self.assertEqual(wrong_post.headers.get("allow"), "GET")
        wrong_put = self.request(
            "PUT", self.sessions_path, body=b"x", headers=self.auth_headers()
        )
        self.assert_json_error(wrong_put, 405, "method_not_allowed")
        unknown_verb = self.request(
            "BREW", self.sessions_path, headers=self.auth_headers()
        )
        self.assertEqual(unknown_verb.status, 501)
        self.assert_cors(unknown_verb)
        self.assertIs(unknown_verb.json()["ok"], False)
        self.assertEqual(int(unknown_verb.headers["content-length"]), len(unknown_verb.body))
        self.assert_no_uploads()

    def test_malformed_http_parser_errors_are_also_bounded_json_with_cors(self) -> None:
        malformed = self.raw_exchange(b"THIS IS NOT HTTP\r\n\r\n")
        self.assert_json_error(malformed, 400, "http_error")
        bad_version = self.raw_exchange(
            f"GET {collector.HEALTH_PATH} HTTP/9.9\r\nHost: localhost\r\n\r\n".encode("ascii")
        )
        self.assert_json_error(bad_version, 505, "http_error")
        self.assertNotIn(b"THIS IS NOT HTTP", malformed.body)
        self.assertNotIn(b"9.9", bad_version.body)
        self.assert_no_uploads()

    def test_unexpected_handler_exception_is_static_500_without_secret_or_path(self) -> None:
        body = make_sft()
        captured = io.StringIO()
        secret_error = f"{self.token} {self.data_dir} /secret/stack/sentinel"

        def explode(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError(secret_error)

        with contextlib.redirect_stderr(captured):
            with mock.patch.object(self.server.storage, "save", side_effect=explode):
                response = self.post_sft(body)
        self.assert_json_error(response, 500, "internal_error")
        text = response.body.decode("utf-8")
        logs = captured.getvalue()
        for forbidden in (self.token, str(self.data_dir), "secret/stack", "RuntimeError", "Traceback", "explode"):
            self.assertNotIn(forbidden, text)
            self.assertNotIn(forbidden, logs)
        self.assertEqual(logs, "POST /api/flash/v1/sessions 500\n")
        self.assertEqual(int(response.headers["content-length"]), len(response.body))
        self.assert_no_uploads()

    def test_access_logs_are_coarse_and_do_not_reflect_query_or_secrets(self) -> None:
        captured = io.StringIO()
        meta = meta_header({"note": "PRIVATE-META-SENTINEL"})
        body = make_sft()
        with contextlib.redirect_stderr(captured):
            self.request("GET", f"{collector.HEALTH_PATH}?token={self.token}")
            self.post_sft(body, meta=meta)
            self.post_sft(b"bad", meta=meta)
            self.request("GET", f"/unknown/{self.token}")
            self.request("OPTIONS", self.sessions_path, headers={"Origin": f"http://127.0.0.1/{self.token}"})
            self.post_sft(body)
        logs = captured.getvalue()
        self.assertEqual(
            logs.splitlines(),
            [
                "GET /api/flash/v1/health 200",
                "POST /api/flash/v1/sessions 201",
                "POST /api/flash/v1/sessions 422",
                "GET other 404",
                "OPTIONS /api/flash/v1/sessions 204",
                "POST /api/flash/v1/sessions 200",
            ],
        )
        for forbidden in (self.token, "PRIVATE-META-SENTINEL", meta, "bad", "token=", "Origin"):
            self.assertNotIn(forbidden, logs)

    def test_duplicate_repairs_a_missing_or_corrupt_blob(self) -> None:
        body = make_sft(session=444)
        digest = hashlib.sha256(body).hexdigest()
        self.assert_success(self.post_sft(body), 201, digest, len(body))
        blob = self.stored_files()[0]
        blob.unlink()
        repaired = self.post_sft(body)
        self.assert_success(repaired, 200, digest, len(body))
        self.assertEqual(blob.read_bytes(), body)
        blob.write_bytes(b"corrupted, but same length".ljust(len(body), b"x"))
        repaired_again = self.post_sft(body)
        self.assert_success(repaired_again, 200, digest, len(body))
        self.assertEqual(blob.read_bytes(), body)
        rows = self.db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["seen_count"], 3)
        self.assertEqual(len(self.stored_files()), 1)


class RateLimitHTTPTests(CollectorHTTPCase):
    per_ip_rate_limit = 2
    global_rate_limit = 100

    def test_per_ip_limit_returns_429_retry_after_and_rejections_do_not_consume(self) -> None:
        body = make_sft(session=555)
        digest = hashlib.sha256(body).hexdigest()
        self.assert_success(self.post_sft(body), 201, digest, len(body))
        # Health and preflight do not consume upload attempts.
        for _ in range(5):
            self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)
            self.assertEqual(self.request("OPTIONS", self.sessions_path).status, 204)
        self.assert_success(self.post_sft(body), 200, digest, len(body))
        for _ in range(3):
            limited = self.post_sft(body)
            self.assert_json_error(limited, 429, "rate_limited")
            retry = limited.headers.get("retry-after")
            self.assertIsNotNone(retry)
            self.assertRegex(retry or "", r"^[1-9][0-9]*$")
            self.assertLessEqual(int(retry or "999"), 60)
        # Rejected attempts did not increment the counter or create a file.
        rows = self.db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["seen_count"], 2)
        self.assertEqual(len(self.stored_files()), 1)
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)

    def test_rate_limit_is_applied_before_auth_to_slow_token_guessing(self) -> None:
        bad = self.post_sft(make_sft(), token="wrong-1")
        self.assert_json_error(bad, 401, "unauthorized")
        bad = self.post_sft(make_sft(), token="wrong-2")
        self.assert_json_error(bad, 401, "unauthorized")
        limited = self.post_sft(make_sft(), token="wrong-3")
        self.assert_json_error(limited, 429, "rate_limited")
        self.assertIn("retry-after", limited.headers)
        self.assert_no_uploads()


class RateLimitHTTPGlobalTests(CollectorHTTPCase):
    per_ip_rate_limit = 100
    global_rate_limit = 2

    def test_global_limit_returns_429(self) -> None:
        first = self.post_sft(make_sft(session=1))
        second = self.post_sft(make_sft(session=2))
        self.assertEqual(first.status, 201)
        self.assertEqual(second.status, 201)
        third = self.post_sft(make_sft(session=3))
        self.assert_json_error(third, 429, "rate_limited")
        self.assertGreaterEqual(int(third.headers["retry-after"]), 1)
        self.assertEqual(len(self.db_rows()), 2)

    def test_oversize_and_wrong_content_type_attempts_still_use_rate_budget(self) -> None:
        # The limiter is deliberately checked at the start of every sessions POST.
        too_big = self.post_sft(b"x" * (collector.MAX_SFT_BYTES + 1))
        self.assert_json_error(too_big, 413, "payload_too_large")
        wrong_type = self.post_sft(make_sft(), content_type="text/plain")
        self.assert_json_error(wrong_type, 415, "unsupported_media_type")
        third = self.post_sft(make_sft())
        self.assert_json_error(third, 429, "rate_limited")
        self.assert_no_uploads()


class SlidingWindowLimiterUnitTests(unittest.TestCase):
    def test_per_ip_global_retry_and_window_reset_with_fake_clock(self) -> None:
        now = [100.0]
        limiter = collector.SlidingWindowRateLimiter(
            per_ip_limit=2, global_limit=3, window_seconds=60.0, clock=lambda: now[0]
        )
        self.assertEqual(limiter.check("ip-a"), (True, 0))
        self.assertEqual(limiter.check("ip-a"), (True, 0))
        allowed, retry = limiter.check("ip-a")
        self.assertFalse(allowed)
        self.assertEqual(retry, 60)
        self.assertEqual(limiter.check("ip-b"), (True, 0))
        allowed, retry = limiter.check("ip-b")
        self.assertFalse(allowed)
        self.assertEqual(retry, 60)
        # Rejections consumed neither bucket.
        now[0] = 159.2
        allowed, retry = limiter.check("ip-b")
        self.assertFalse(allowed)
        self.assertEqual(retry, 1)
        now[0] = 160.0
        self.assertEqual(limiter.check("ip-b"), (True, 0))
        self.assertEqual(limiter.check("ip-a"), (True, 0))
        self.assertEqual(limiter.check("ip-a"), (True, 0))
        allowed, retry = limiter.check("ip-a")
        self.assertFalse(allowed)
        self.assertEqual(retry, 60)

    def test_invalid_limiter_arguments(self) -> None:
        for args in ((0, 1), (1, 0)):
            with self.assertRaises(ValueError):
                collector.SlidingWindowRateLimiter(*args)


class ConcurrencyTests(CollectorHTTPCase):
    def test_concurrent_same_sha_uploads_yield_one_201_rest_200(self) -> None:
        workers = 16
        body = make_sft(count=7, session=0xCAFEBABE)
        digest = hashlib.sha256(body).hexdigest()
        barrier = threading.Barrier(workers, timeout=10)

        def upload(_index: int) -> Response:
            barrier.wait()
            return self.post_sft(body)

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            responses = list(executor.map(upload, range(workers)))

        statuses = [response.status for response in responses]
        self.assertEqual(statuses.count(201), 1, statuses)
        self.assertEqual(statuses.count(200), workers - 1, statuses)
        self.assertNotIn(500, statuses)
        for response in responses:
            payload = self.assert_success(
                response, response.status, digest, len(body)
            )
            self.assertIs(payload["duplicate"], response.status == 200)
        self.assertEqual(len({response.json()["received_at"] for response in responses}), 1)
        rows = self.db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sha256"], digest)
        self.assertEqual(rows[0]["seen_count"], workers)
        self.assertEqual(rows[0]["size"], len(body))
        files = self.stored_files()
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), body)
        self.assertEqual(self.temporary_files(), [])

    def test_many_distinct_uploads_are_all_consistent(self) -> None:
        workers = 12
        bodies = [make_sft(count=1 + i % 4, session=9000 + i) for i in range(workers)]
        barrier = threading.Barrier(workers, timeout=10)

        def upload(body: bytes) -> Response:
            barrier.wait()
            return self.post_sft(body)

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            responses = list(executor.map(upload, bodies))
        self.assertTrue(all(response.status == 201 for response in responses))
        self.assertEqual(len(self.db_rows()), workers)
        self.assertEqual(len(self.stored_files()), workers)
        for body, response in zip(bodies, responses):
            digest = hashlib.sha256(body).hexdigest()
            self.assert_success(response, 201, digest, len(body))
            path = self.data_dir / "files" / digest[:2] / f"{digest}.sft"
            self.assertEqual(path.read_bytes(), body)
        self.assertEqual(self.temporary_files(), [])


class SocketTimeoutTests(CollectorHTTPCase):
    request_timeout = 0.25

    def test_partial_body_times_out_with_408_and_no_storage(self) -> None:
        body = make_sft()
        head = (
            f"POST {self.sessions_path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            f"Authorization: Bearer {self.token}\r\n"
            "Content-Type: application/vnd.s1.sft\r\n"
            f"Content-Length: {len(body)}\r\n"
            "\r\n"
        ).encode("ascii")
        started = time.monotonic()
        with socket.create_connection((self.host, self.port), timeout=2) as sock:
            sock.sendall(head + body[:7])
            chunks: list[bytes] = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0)
        response = parse_raw_response(b"".join(chunks))
        self.assertEqual(response.status, 408)
        self.assert_cors(response)
        self.assertEqual(int(response.headers["content-length"]), len(response.body))
        self.assertIs(response.json()["ok"], False)
        self.assertEqual(response.json()["error"], "request_timeout")
        self.assert_no_uploads()
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)

    def test_slow_incomplete_headers_are_closed(self) -> None:
        started = time.monotonic()
        with socket.create_connection((self.host, self.port), timeout=2) as sock:
            sock.sendall(b"GET /api/flash/v1/health HTTP/1.1\r\nHost: localhost\r\n")
            sock.settimeout(2)
            try:
                data = sock.recv(1024)
            except (ConnectionResetError, socket.timeout):
                data = b""
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0)
        self.assertEqual(data, b"")
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)


class CliTests(unittest.TestCase):
    assert_cors = CollectorHTTPCase.assert_cors

    def test_missing_token_refuses_to_start_without_creating_data(self) -> None:
        with tempfile.TemporaryDirectory(prefix="s1-collector-cli-") as temp:
            data_dir = Path(temp) / "data"
            env = os.environ.copy()
            env.pop(collector.TOKEN_ENV, None)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SERVER_PATH),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "0",
                    "--data",
                    str(data_dir),
                ],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(collector.TOKEN_ENV, result.stderr)
            self.assertIn("token", result.stderr.lower())
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertFalse(data_dir.exists())

    def test_empty_token_and_invalid_token_text_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="s1-collector-cli-") as temp:
            for value in ("", " , ", "one,,two", "has space", "line\nbreak"):
                with self.subTest(value=repr(value)):
                    env = os.environ.copy()
                    env.pop(collector.TOKEN_ENV, None)
                    result = subprocess.run(
                        [
                            sys.executable,
                            str(SERVER_PATH),
                            "--data",
                            str(Path(temp) / "data"),
                            "--token",
                            value,
                        ],
                        env=env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=10,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("token", result.stderr.lower())
                    if value.strip() and "," not in value:
                        self.assertNotIn(value, result.stderr)

    def test_env_token_real_process_logs_and_responses_never_contain_secrets(self) -> None:
        token = "ENV-INGEST-SECRET-" + secrets.token_hex(12)
        metadata = {"private_marker": "META-SECRET-" + secrets.token_hex(8)}
        encoded_meta = meta_header(metadata)
        body = make_sft(session=0xABCDEF01)
        digest = hashlib.sha256(body).hexdigest()
        env = os.environ.copy()
        env[collector.TOKEN_ENV] = token
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        with tempfile.TemporaryDirectory(prefix="s1-collector-proc-") as temp:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    str(SERVER_PATH),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "0",
                    "--data",
                    str(Path(temp) / "data"),
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            try:
                assert proc.stderr is not None
                assert proc.stdout is not None
                first_line = proc.stderr.readline()
                match = re.search(r"listening on http://127\.0\.0\.1:(\d+)", first_line)
                self.assertIsNotNone(match, first_line)
                port = int(match.group(1))
                responses: list[Response] = []
                for method, path, request_body, headers in [
                    ("GET", collector.HEALTH_PATH, None, {}),
                    (
                        "OPTIONS",
                        collector.SESSIONS_PATH,
                        None,
                        {
                            "Origin": "http://127.0.0.1:45678",
                            "Access-Control-Request-Method": "POST",
                            "Access-Control-Request-Headers": "authorization,content-type,x-flash-meta",
                        },
                    ),
                    (
                        "POST",
                        collector.SESSIONS_PATH,
                        body,
                        {
                            "Authorization": f"Bearer {token}",
                            "Content-Type": "application/vnd.s1.sft",
                            "X-Flash-Meta": encoded_meta,
                        },
                    ),
                    (
                        "POST",
                        collector.SESSIONS_PATH,
                        body,
                        {
                            "Authorization": f"Bearer {token}",
                            "Content-Type": "application/vnd.s1.sft",
                            "X-Flash-Meta": "***not-valid***",
                        },
                    ),
                    ("GET", "/unknown", None, {}),
                ]:
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        connection.request(method, path, body=request_body, headers=headers)
                        raw = connection.getresponse()
                        responses.append(
                            Response(
                                raw.status,
                                {k.lower(): v for k, v in raw.getheaders()},
                                raw.read(),
                            )
                        )
                    finally:
                        connection.close()
                self.assertEqual([r.status for r in responses], [200, 204, 201, 400, 404])
                self.assertEqual(hashlib.sha256(body).hexdigest(), digest)
            finally:
                proc.terminate()
                stdout, rest_stderr = proc.communicate(timeout=10)
            logs = first_line + rest_stderr
            self.assertEqual(stdout, "")
            for response in responses:
                self.assert_cors(response)
                self.assertNotIn(token.encode(), response.body)
                self.assertNotIn(b"META-SECRET", response.body)
                self.assertNotIn(encoded_meta.encode(), response.body)
            for secret in (token, "META-SECRET", encoded_meta, body[:20].hex()):
                self.assertNotIn(secret, logs)
                self.assertNotIn(secret, stdout)
            log_lines = [line for line in logs.splitlines() if line.strip()]
            self.assertTrue(log_lines[0].startswith("s1-flash-collector listening on http://127.0.0.1:"))
            self.assertEqual(
                log_lines[1:],
                [
                    "GET /api/flash/v1/health 200",
                    "OPTIONS /api/flash/v1/sessions 204",
                    "POST /api/flash/v1/sessions 201",
                    "POST /api/flash/v1/sessions 400",
                    "GET other 404",
                ],
            )
            for line in log_lines[1:]:
                self.assertRegex(line, r"^(GET|POST|OPTIONS|OTHER) (/\S+|other) \d{3}$")

    def test_cli_accepts_comma_separated_tokens_without_logging_them(self) -> None:
        token_a = "CLI-A-SECRET-" + secrets.token_hex(8)
        token_b = "CLI-B-SECRET-" + secrets.token_hex(8)
        env = os.environ.copy()
        env.pop(collector.TOKEN_ENV, None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        with tempfile.TemporaryDirectory(prefix="s1-collector-proc-") as temp:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    str(SERVER_PATH),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "0",
                    "--data",
                    str(Path(temp) / "data"),
                    "--token",
                    f"{token_a},{token_b}",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            try:
                assert proc.stderr is not None
                first_line = proc.stderr.readline()
                match = re.search(r"listening on http://127\.0\.0\.1:(\d+)", first_line)
                self.assertIsNotNone(match, first_line)
                port = int(match.group(1))
                statuses = []
                for index, token in enumerate((token_a, token_b)):
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        body = make_sft(session=0x700 + index)
                        connection.request(
                            "POST",
                            collector.SESSIONS_PATH,
                            body=body,
                            headers={
                                "Authorization": f"Bearer {token}",
                                "Content-Type": "application/vnd.s1.sft",
                            },
                        )
                        response = connection.getresponse()
                        statuses.append(response.status)
                        response.read()
                    finally:
                        connection.close()
                self.assertEqual(statuses, [201, 201])
            finally:
                proc.terminate()
                stdout, rest = proc.communicate(timeout=10)
            logs = first_line + rest
            self.assertEqual(stdout, "")
            self.assertNotIn(token_a, logs)
            self.assertNotIn(token_b, logs)
            self.assertIn("POST /api/flash/v1/sessions 201", logs)


class PortBindingTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows SO_EXCLUSIVEADDRUSE regression")
    def test_prebound_port_is_rejected_even_when_rogue_used_so_reuseaddr(self) -> None:
        with tempfile.TemporaryDirectory(prefix="s1-collector-prebind-") as temp:
            for reuse in (False, True):
                with self.subTest(rogue_reuseaddr=reuse):
                    rogue = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    try:
                        if reuse:
                            rogue.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        rogue.bind(("127.0.0.1", 0))
                        rogue.listen(5)
                        port = rogue.getsockname()[1]
                        config = collector.CollectorConfig(
                            host="127.0.0.1",
                            port=port,
                            data_dir=Path(temp) / f"data-{reuse}",
                            tokens=("prebind-probe-token",),
                            request_timeout=1.0,
                        )
                        with self.assertRaises(OSError):
                            collector.create_server(config)
                    finally:
                        rogue.close()

    @unittest.skipUnless(os.name == "nt", "Windows SO_EXCLUSIVEADDRUSE regression")
    def test_collector_bind_blocks_second_reuse_listener_and_keeps_serving(self) -> None:
        with tempfile.TemporaryDirectory(prefix="s1-collector-postbind-") as temp:
            server = collector.create_server(
                collector.CollectorConfig(
                    host="127.0.0.1",
                    port=0,
                    data_dir=Path(temp) / "data",
                    tokens=("postbind-probe-token",),
                    request_timeout=1.0,
                )
            )
            self.assertFalse(server.allow_reuse_address)
            thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.01},
                daemon=True,
            )
            thread.start()
            try:
                port = server.server_address[1]
                for reuse in (False, True):
                    with self.subTest(second_listener_reuseaddr=reuse):
                        rival = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        try:
                            if reuse:
                                rival.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                            with self.assertRaises(OSError):
                                rival.bind(("127.0.0.1", port))
                                rival.listen(5)
                        finally:
                            rival.close()
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    connection.request("GET", collector.HEALTH_PATH)
                    response = connection.getresponse()
                    body = response.read()
                finally:
                    connection.close()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(body)["service"], "s1-flash-collector")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())


class ConnectionLimiterUnitTests(unittest.TestCase):
    def test_global_and_per_ip_caps_release_correctly(self) -> None:
        limiter = collector.ConnectionLimiter(global_limit=2, per_ip_limit=1)
        self.assertTrue(limiter.try_acquire("ip-a"))
        self.assertEqual(limiter.active_global, 1)
        self.assertEqual(limiter.active_for("ip-a"), 1)
        self.assertFalse(limiter.try_acquire("ip-a"))
        self.assertTrue(limiter.try_acquire("ip-b"))
        self.assertFalse(limiter.try_acquire("ip-c"))
        self.assertEqual(limiter.active_global, 2)
        limiter.release("ip-a")
        self.assertEqual(limiter.active_global, 1)
        self.assertEqual(limiter.active_for("ip-a"), 0)
        self.assertTrue(limiter.try_acquire("ip-c"))
        self.assertFalse(limiter.try_acquire("ip-b"))
        limiter.release("ip-b")
        limiter.release("ip-c")
        self.assertEqual(limiter.active_global, 0)
        self.assertEqual(limiter.active_for("ip-b"), 0)
        self.assertEqual(limiter.active_for("ip-c"), 0)
        with self.assertRaises(RuntimeError):
            limiter.release("ip-a")
        for args in ((0, 1), (1, 0)):
            with self.assertRaises(ValueError):
                collector.ConnectionLimiter(*args)


class AbsoluteDeadlineTests(CollectorHTTPCase):
    request_timeout = 0.45

    def _trickle_exchange(
        self, prefix: bytes, tail: bytes, *, delay: float
    ) -> tuple[float, bytes, bool]:
        started = time.monotonic()
        received = bytearray()
        send_failed = False
        with socket.create_connection((self.host, self.port), timeout=2.0) as sock:
            sock.settimeout(1.5)
            try:
                if prefix:
                    sock.sendall(prefix)
                for byte in tail:
                    sock.sendall(bytes((byte,)))
                    time.sleep(delay)
            except (OSError, socket.timeout):
                send_failed = True
            while True:
                try:
                    block = sock.recv(65536)
                except (OSError, socket.timeout):
                    break
                if not block:
                    break
                received.extend(block)
        return time.monotonic() - started, bytes(received), send_failed

    def assert_reclaimed(self) -> None:
        self.assertTrue(
            wait_for(
                lambda: self.server.connection_limiter.active_global == 0
                and self.server.active_worker_count == 0,
                timeout=2.0,
            ),
            "timed-out worker/slot was not reclaimed",
        )

    def test_trickled_request_line_and_headers_are_closed_at_total_deadline(self) -> None:
        request = (
            f"GET {collector.HEALTH_PATH} HTTP/1.1\r\n"
            "Host: 127.0.0.1\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        # Every gap is far below the old per-read idle timer; old code would
        # answer 200 only after roughly 3+ seconds. The absolute budget is 0.45s.
        elapsed, raw, send_failed = self._trickle_exchange(b"", request, delay=0.04)
        self.assertLess(elapsed, 1.6)
        self.assertGreaterEqual(elapsed, 0.25)
        self.assertNotIn(b"200 OK", raw)
        self.assertNotIn(b'"ok":true', raw)
        self.assertIsInstance(send_failed, bool)
        self.assert_reclaimed()
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)

    def test_trickled_body_cannot_extend_deadline_or_commit_partial_upload(self) -> None:
        body = make_sft(count=0, session=0x5151)
        head = (
            f"POST {collector.SESSIONS_PATH} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            f"Authorization: Bearer {self.token}\r\n"
            "Content-Type: application/octet-stream\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        # Headers arrive immediately, then the valid body arrives one byte per
        # 0.04s. The old idle timeout allowed the whole 3.3s upload; one shared
        # deadline must stop it around 0.45s from accept.
        elapsed, raw, _send_failed = self._trickle_exchange(head, body, delay=0.04)
        self.assertLess(elapsed, 1.6)
        self.assertGreaterEqual(elapsed, 0.25)
        self.assertNotIn(b'"ok":true', raw)
        self.assertNotIn(b'"duplicate"', raw)
        if raw:
            parsed = parse_raw_response(raw)
            self.assertNotEqual(parsed.status, 201)
            self.assertNotEqual(parsed.status, 200)
        self.assert_reclaimed()
        self.assert_no_uploads()
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)

    def test_deadline_starts_at_accept_even_before_first_byte(self) -> None:
        started = time.monotonic()
        with socket.create_connection((self.host, self.port), timeout=2.0) as sock:
            sock.settimeout(2.0)
            try:
                data = sock.recv(1024)
            except (ConnectionResetError, ConnectionAbortedError):
                data = b""
        elapsed = time.monotonic() - started
        self.assertEqual(data, b"")
        self.assertLess(elapsed, 1.5)
        self.assertGreaterEqual(elapsed, 0.25)
        self.assert_reclaimed()
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)


class ConnectionLimitHTTPTests(CollectorHTTPCase):
    request_timeout = 3.0
    max_connections = 3
    max_connections_per_ip = 3

    def test_global_connection_cap_returns_immediate_503_and_releases_slots(self) -> None:
        held: list[socket.socket] = []
        try:
            for _ in range(3):
                sock = socket.create_connection((self.host, self.port), timeout=2.0)
                held.append(sock)
            self.assertTrue(
                wait_for(
                    lambda: self.server.connection_limiter.active_global == 3
                    and self.server.active_worker_count == 3
                )
            )
            self.assertEqual(self.server.connection_limiter.active_for("127.0.0.1"), 3)
            started = time.monotonic()
            rejected = self.request("GET", collector.HEALTH_PATH)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.8)
            self.assert_json_error(rejected, 503, "connection_limit")
            self.assertEqual(rejected.headers.get("retry-after"), "1")
            self.assertEqual(
                int(rejected.headers["content-length"]), len(rejected.body)
            )
            self.assertEqual(self.server.connection_limiter.active_global, 3)
            self.assertEqual(self.server.active_worker_count, 3)

            held.pop().close()
            self.assertTrue(
                wait_for(
                    lambda: self.server.connection_limiter.active_global == 2
                    and self.server.active_worker_count == 2
                )
            )
            allowed = self.request("GET", collector.HEALTH_PATH)
            self.assertEqual(allowed.status, 200)
            self.assert_cors(allowed)
        finally:
            for sock in held:
                sock.close()
        self.assertTrue(
            wait_for(
                lambda: self.server.connection_limiter.active_global == 0
                and self.server.active_worker_count == 0
            )
        )


class PerIpConnectionLimitHTTPTests(CollectorHTTPCase):
    request_timeout = 3.0
    max_connections = 5
    max_connections_per_ip = 2

    def test_per_ip_connection_cap_returns_503_before_a_worker_is_spawned(self) -> None:
        held: list[socket.socket] = []
        try:
            for _ in range(2):
                sock = socket.create_connection((self.host, self.port), timeout=2.0)
                held.append(sock)
            self.assertTrue(
                wait_for(
                    lambda: self.server.connection_limiter.active_for("127.0.0.1") == 2
                    and self.server.active_worker_count == 2
                )
            )
            self.assertLess(self.server.connection_limiter.active_global, 5)
            rejected = self.request("GET", collector.HEALTH_PATH)
            self.assert_json_error(rejected, 503, "connection_limit")
            self.assertEqual(self.server.connection_limiter.active_global, 2)
            self.assertEqual(self.server.active_worker_count, 2)
        finally:
            for sock in held:
                sock.close()
        self.assertTrue(
            wait_for(
                lambda: self.server.connection_limiter.active_global == 0
                and self.server.active_worker_count == 0
            )
        )
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)


class SlowTrickleConnectionBoundTests(CollectorHTTPCase):
    request_timeout = 1.5
    max_connections = 4
    max_connections_per_ip = 4

    def test_slow_trickle_workers_are_bounded_and_total_lifetime_is_capped(self) -> None:
        held: list[socket.socket] = []
        worker_prefix = "s1-flash-collector-worker-"
        peak_workers = 0
        peak_slots = 0
        released_at: float | None = None
        started = time.monotonic()
        try:
            partial = (
                b"GET /api/flash/v1/health HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\nX-Trickle: "
            )
            for _ in range(4):
                sock = socket.create_connection((self.host, self.port), timeout=2.0)
                sock.settimeout(1.0)
                sock.sendall(partial)
                held.append(sock)
            self.assertTrue(
                wait_for(
                    lambda: self.server.connection_limiter.active_global == 4
                    and self.server.active_worker_count == 4
                )
            )
            peak_workers = max(
                peak_workers,
                self.server.active_worker_count,
                sum(t.name.startswith(worker_prefix) for t in threading.enumerate()),
            )
            peak_slots = max(peak_slots, self.server.connection_limiter.active_global)

            # Excess accepted sockets are turned away on the accept loop in a
            # non-blocking send; no fifth worker/slot appears.
            for _ in range(4):
                rejected = self.request("GET", collector.HEALTH_PATH)
                self.assert_json_error(rejected, 503, "connection_limit")
                peak_workers = max(
                    peak_workers,
                    self.server.active_worker_count,
                    sum(t.name.startswith(worker_prefix) for t in threading.enumerate()),
                )
                peak_slots = max(
                    peak_slots, self.server.connection_limiter.active_global
                )

            # Keep sending one byte every 50ms for up to 36 ticks (1.8s),
            # longer than the 1.5s absolute deadline. Every individual gap is
            # far below the old idle timeout, so the old implementation would
            # keep all four workers alive for the whole trickle.
            for _ in range(36):
                time.sleep(0.05)
                alive: list[socket.socket] = []
                for sock in held:
                    try:
                        sock.sendall(b"a")
                        alive.append(sock)
                    except OSError:
                        sock.close()
                held = alive
                peak_slots = max(
                    peak_slots, self.server.connection_limiter.active_global
                )
                if (
                    released_at is None
                    and self.server.connection_limiter.active_global == 0
                    and self.server.active_worker_count == 0
                ):
                    released_at = time.monotonic() - started
                    break
            self.assertIsNotNone(released_at, "trickle kept workers alive past absolute deadline")
            assert released_at is not None
            self.assertLess(released_at, 2.3)
            self.assertGreaterEqual(released_at, 1.0)
            self.assertLessEqual(peak_workers, 4)
            self.assertLessEqual(peak_slots, 4)
            self.assertTrue(
                wait_for(
                    lambda: sum(
                        t.name.startswith(worker_prefix) for t in threading.enumerate()
                    )
                    == 0,
                    timeout=1.0,
                )
            )
        finally:
            for sock in held:
                try:
                    sock.close()
                except OSError:
                    pass
        self.assertTrue(
            wait_for(
                lambda: self.server.connection_limiter.active_global == 0
                and self.server.active_worker_count == 0
            )
        )
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)


class HeaderLimitTests(CollectorHTTPCase):
    max_header_lines = 4
    max_header_bytes = 512

    def test_header_line_limit_returns_json_431_and_boundary_is_accepted(self) -> None:
        within = [
            "Host: 127.0.0.1",
            "X-1: a",
            "X-2: b",
            "X-3: c",
        ]
        request = (
            f"GET {collector.HEALTH_PATH} HTTP/1.1\r\n"
            + "\r\n".join(within)
            + "\r\n\r\n"
        ).encode("ascii")
        accepted = self.raw_exchange(request)
        self.assertEqual(accepted.status, 200)
        self.assert_cors(accepted)

        too_many = within + ["X-4: overflow"]
        request = (
            f"GET {collector.HEALTH_PATH} HTTP/1.1\r\n"
            + "\r\n".join(too_many)
            + "\r\n\r\n"
        ).encode("ascii")
        rejected = self.raw_exchange(request)
        self.assert_json_error(rejected, 431, "http_error")
        self.assertEqual(int(rejected.headers["content-length"]), len(rejected.body))
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)

    def test_total_header_byte_limit_returns_json_431_for_large_field(self) -> None:
        request = (
            f"GET {collector.HEALTH_PATH} HTTP/1.1\r\n"
            "Host: 127.0.0.1\r\n"
            "X-Pad: " + "a" * 600 + "\r\n\r\n"
        ).encode("ascii")
        rejected = self.raw_exchange(request)
        self.assert_json_error(rejected, 431, "http_error")
        self.assertLess(len(rejected.body), 300)
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)

    def test_oversize_request_line_is_431_json_and_cors_not_a_traceback(self) -> None:
        request = (
            b"GET /" + b"a" * 600 + b" HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        )
        rejected = self.raw_exchange(request)
        self.assert_json_error(rejected, 431, "http_error")
        self.assertEqual(int(rejected.headers["content-length"]), len(rejected.body))
        self.assertEqual(self.request("GET", collector.HEALTH_PATH).status, 200)


class TimestampMonotonicityTests(CollectorHTTPCase):
    def test_clock_rollback_duplicate_keeps_last_seen_at_least_first_seen(self) -> None:
        body = make_sft(session=0x7171)
        later = "2026-12-26T12:00:00.200000Z"
        earlier = "2026-12-26T12:00:00.100000Z"
        with mock.patch.object(collector, "utc_now", side_effect=[later, earlier]) as clock:
            first = self.post_sft(body)
            duplicate = self.post_sft(body)
            self.assertEqual(clock.call_count, 2)
        digest = hashlib.sha256(body).hexdigest()
        first_payload = self.assert_success(first, 201, digest, len(body))
        second_payload = self.assert_success(duplicate, 200, digest, len(body))
        self.assertEqual(first_payload["received_at"], later)
        self.assertEqual(second_payload["received_at"], later)
        rows = self.db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["first_seen"], later)
        self.assertEqual(rows[0]["last_seen"], later)
        self.assertGreaterEqual(rows[0]["last_seen"], rows[0]["first_seen"])
        self.assertEqual(rows[0]["seen_count"], 2)

    def test_timestamp_is_sampled_after_lock_gate_concurrent_probe(self) -> None:
        body = make_sft(session=0x7272)
        digest = hashlib.sha256(body).hexdigest()
        real_lock = self.server.storage._write_lock
        first_reaches_gate = threading.Event()
        release_first = threading.Event()
        state = {"armed": True}

        class GateLock:
            def __enter__(self) -> object:
                if state["armed"]:
                    state["armed"] = False
                    first_reaches_gate.set()
                    if not release_first.wait(5.0):
                        raise RuntimeError("test gate timed out")
                return real_lock.__enter__()

            def __exit__(self, *args: object) -> object:
                return real_lock.__exit__(*args)

        early = "2026-12-26T12:00:01.100000Z"
        late = "2026-12-26T12:00:01.200000Z"
        result_a: dict[str, Response] = {}

        def upload_a() -> None:
            result_a["response"] = self.post_sft(body)

        self.server.storage._write_lock = GateLock()  # type: ignore[assignment]
        try:
            with mock.patch.object(collector, "utc_now", side_effect=[early, late]):
                thread_a = threading.Thread(target=upload_a, daemon=True)
                thread_a.start()
                self.assertTrue(first_reaches_gate.wait(3.0))
                # B reaches utc_now() and the real lock while A is paused at
                # the lock gate. A must not have sampled its timestamp yet.
                result_b = self.post_sft(body)
                release_first.set()
                thread_a.join(5.0)
                self.assertFalse(thread_a.is_alive())
        finally:
            release_first.set()
            self.server.storage._write_lock = real_lock  # type: ignore[assignment]

        self.assertIn("response", result_a)
        payload_b = self.assert_success(result_b, 201, digest, len(body))
        payload_a = self.assert_success(result_a["response"], 200, digest, len(body))
        self.assertEqual(payload_b["received_at"], early)
        self.assertEqual(payload_a["received_at"], early)
        rows = self.db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["first_seen"], early)
        self.assertEqual(rows[0]["last_seen"], late)
        self.assertGreaterEqual(rows[0]["last_seen"], rows[0]["first_seen"])
        self.assertEqual(rows[0]["seen_count"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
