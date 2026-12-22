import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

import mudlark.main as m
from mudlark.config import HttpSource


class ShortResponse(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "100")
        self.end_headers()
        self.wfile.write(b"mud")
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, format, *args):
        pass


def test_short_response(job, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    with HTTPServer(("127.0.0.1", 0), ShortResponse) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        source = HttpSource(
            transport="http",
            url=f"http://127.0.0.1:{server.server_port}/test",
            timeout_s=3.0,
            max_bytes=1024,
        )

        try:
            with pytest.raises((httpx.HTTPError, ValueError)):
                m.run(job.model_copy(update={"source": source}))

        finally:
            server.shutdown()
            thread.join(timeout=5)

    case = job.archive_root / job.case

    assert not (case / "manifest.jsonl").exists()
    assert not list(case.glob("*/*.blob"))
    assert not list(case.glob("*/.stage-*"))
