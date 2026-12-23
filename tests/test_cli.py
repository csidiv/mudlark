import json
import os
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import yaml


def cli(*args, env=None):
    return subprocess.run(
        [sys.executable, "-m", "mudlark.cli", *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=15,
    )


def test_usage():
    result = cli("collect")

    assert result.returncode == 2
    assert not result.stdout
    assert result.stderr


def test_private_errors(tmp_path):
    path = tmp_path / "secret.yaml"
    path.write_text("url: https://example.org/?token=veryprivate\n")

    result = cli("collect", "--config", str(path), "--json")

    assert result.returncode == 1
    assert not result.stdout
    assert "veryprivate" not in result.stderr
    assert str(tmp_path) not in result.stderr


def test_failed_audit(tmp_path):
    result = cli(
        "verify",
        "--archive-root",
        str(tmp_path / "absent"),
        "--case",
        "demo",
        "--json",
    )

    assert result.returncode == 1
    assert not json.loads(result.stdout)["ok"]


def test_missing_input(job, tmp_path):
    data = job.model_dump(mode="json")
    data["source"] = {"transport": "file", "path": str(tmp_path / "missing")}

    path = tmp_path / "job.yaml"
    path.write_text(yaml.safe_dump(data))

    result = cli("collect", "--config", str(path), "--json")

    assert result.returncode == 1
    assert not result.stdout
    assert str(tmp_path) not in result.stderr


def test_interrupt(job, tmp_path):
    started = threading.Event()
    release = threading.Event()

    class Waiting(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            started.set()
            release.wait(10)

        def log_message(self, format, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Waiting) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        data = job.model_dump(mode="json")
        data["source"]["url"] = f"http://127.0.0.1:{server.server_port}/"

        path = tmp_path / "job.yaml"
        path.write_text(yaml.safe_dump(data))

        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "mudlark.cli",
                "collect",
                "--config",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "NO_PROXY": "127.0.0.1"},
        )

        try:
            assert started.wait(8)

            process.send_signal(signal.SIGINT)
            stdout, stderr = process.communicate(timeout=8)

            assert process.returncode == 130
            assert b"Traceback" not in stderr
            assert not stdout

        finally:
            release.set()
            server.shutdown()
            thread.join(timeout=5)

            if process.poll() is None:
                process.kill()
                process.wait()


def test_closed_pipe(tmp_path):
    reader, writer = os.pipe()
    os.close(reader)

    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "mudlark.cli",
                "verify",
                "--archive-root",
                str(tmp_path),
                "--case",
                "demo",
                "--json",
            ],
            stdout=writer,
            stderr=subprocess.PIPE,
            check=False,
            timeout=10,
        )

    finally:
        os.close(writer)

    assert result.returncode == 1
    assert b"Traceback" not in result.stderr
