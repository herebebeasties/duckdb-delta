#!/usr/bin/env python3
"""Minimal offline S3 HTTP stub serving a local Delta table for secret-refresh tests.

Virtual buckets encode token-acceptance rules so sqllogictest can drive reactive
and proactive refresh scenarios deterministically without mid-test shell hooks:
  - accept-any:                 accepts any session token
  - require-token-2:            returns 400 ExpiredToken for TOKEN_1; 200 for TOKEN_2+
  - expire-t2-after-parquet:    accepts TOKEN_2 until the first .parquet request,
                                then returns 400 ExpiredToken for TOKEN_2 (tests
                                PIN_SNAPSHOT reactive refresh in GetFileInternal)
  - require-token-4:            returns 400 ExpiredToken for TOKEN_1..TOKEN_3; 200 for TOKEN_4+
  - forbid-token-4:             returns 500 if TOKEN_4 is ever sent (proves proactive
                                refresh replaced TOKEN_4 before any S3 request)
  - always-expired:             returns 400 ExpiredToken for every token
"""

import http.server
import socketserver
import sys
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlparse

EXPIRED_XML = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b"<Error><Code>ExpiredToken</Code>"
    b"<Message>The provided token has expired.</Message></Error>"
)
NOT_FOUND_XML = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b"<Error><Code>NoSuchKey</Code><Message>Not found</Message></Error>"
)


def make_handler(table_dir: Path):
    lock = threading.Lock()
    state = {"t2_revoked": False}

    class StubS3Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send_xml(self, status: int, body: bytes):
            self.send_response(status)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _parse_bucket_and_key(self):
            parsed = urlparse(self.path)
            rel = parsed.path.lstrip("/")
            parts = rel.split("/", 1)
            bucket = parts[0]
            key = parts[1] if len(parts) > 1 else ""
            return bucket, key, parse_qs(parsed.query)

        def _authorize(self, bucket: str, key: str) -> bool:
            tok = self.headers.get("x-amz-security-token", "")
            if bucket == "require-token-2" and tok == "TOKEN_1":
                self._send_xml(400, EXPIRED_XML)
                return False
            if bucket == "expire-t2-after-parquet":
                with lock:
                    if tok == "TOKEN_2" and state["t2_revoked"]:
                        self._send_xml(400, EXPIRED_XML)
                        return False
                    if tok == "TOKEN_2" and key.endswith(".parquet"):
                        state["t2_revoked"] = True
            if bucket == "require-token-4" and tok in {"TOKEN_1", "TOKEN_2", "TOKEN_3"}:
                self._send_xml(400, EXPIRED_XML)
                return False
            if bucket == "forbid-token-4" and tok == "TOKEN_4":
                self._send_xml(
                    500,
                    b'<?xml version="1.0" encoding="UTF-8"?>'
                    b"<Error><Code>InternalError</Code>"
                    b"<Message>TOKEN_4 should have been proactively refreshed</Message></Error>",
                )
                return False
            if bucket == "always-expired":
                self._send_xml(400, EXPIRED_XML)
                return False
            return True

        def _resolve_file(self, key: str) -> Path | None:
            # Map "<table_prefix>/<rel>" onto table_dir/<rel> (strip leading "tbl/")
            rel = key.removeprefix("tbl/")
            fp = (table_dir / rel).resolve()
            if not str(fp).startswith(str(table_dir.resolve())) or not fp.is_file():
                return None
            return fp

        def do_HEAD(self):
            bucket, key, _ = self._parse_bucket_and_key()
            if not self._authorize(bucket, key):
                return
            fp = self._resolve_file(key)
            if fp is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(fp.stat().st_size))
            self.send_header("ETag", '"stub-etag"')
            self.end_headers()

        def do_GET(self):
            bucket, key, qs = self._parse_bucket_and_key()
            if not self._authorize(bucket, key):
                return
            if "list-type" in qs:
                prefix = qs.get("prefix", [""])[0]
                contents = []
                for f in sorted(table_dir.rglob("*")):
                    if f.is_file():
                        obj_key = "tbl/" + str(f.relative_to(table_dir)).replace("\\", "/")
                        if obj_key.startswith(prefix):
                            contents.append(
                                f"<Contents><Key>{obj_key}</Key>"
                                "<LastModified>2026-01-01T00:00:00.000Z</LastModified>"
                                f'<ETag>"stub-etag"</ETag><Size>{f.stat().st_size}</Size></Contents>'
                            )
                xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                    f"<Name>{bucket}</Name><Prefix>{prefix}</Prefix>"
                    f"<KeyCount>{len(contents)}</KeyCount><IsTruncated>false</IsTruncated>"
                    + "".join(contents)
                    + "</ListBucketResult>"
                ).encode()
                self._send_xml(200, xml)
                return

            fp = self._resolve_file(key)
            if fp is None:
                self._send_xml(404, NOT_FOUND_XML)
                return

            data = fp.read_bytes()
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                start_s, end_s = rng[6:].split("-", 1)
                start = int(start_s)
                end = int(end_s) if end_s else len(data) - 1
                chunk = data[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("ETag", '"stub-etag"')
                self.end_headers()
                self.wfile.write(chunk)
                return

            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("ETag", '"stub-etag"')
            self.end_headers()
            self.wfile.write(data)

    return StubS3Handler


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    table_dir = Path(sys.argv[1])
    port_file = Path(sys.argv[2])
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(table_dir))
    port = server.server_address[1]
    port_file.write_text(str(port))
    server.serve_forever()


if __name__ == "__main__":
    main()
