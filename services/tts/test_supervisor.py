"""`/health` must not say ready when synthesis cannot start.

python -m unittest discover -s services/tts
"""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import supervisor


class Readiness(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for name in supervisor.MODEL_FILES:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).touch()
        (root / "ref.wav").touch()
        self.root = root
        for patcher in (
            mock.patch.object(supervisor, "ROOT", root),
            mock.patch.object(supervisor, "REFERENCE", root / "ref.wav"),
            # Not the real child port: a voice may be running on this host.
            mock.patch.object(supervisor, "CHILD", "http://127.0.0.1:1"),
            mock.patch.object(supervisor, "PYTHON", sys.executable),
            mock.patch.object(supervisor, "FIND_TORCH", "pass"),
            mock.patch.object(supervisor.shutil, "which", return_value="ffmpeg"),
            mock.patch.object(supervisor, "free_commit_gb", return_value=None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.voice = supervisor.Voice()

    def test_ready(self) -> None:
        self.assertIsNone(self.voice.not_ready())

    def test_interpreter_without_torch(self) -> None:
        with mock.patch.object(supervisor, "FIND_TORCH", "raise SystemExit(1)"):
            self.assertEqual(self.voice.not_ready(), "no_torch")

    def test_missing_files(self) -> None:
        (self.root / supervisor.MODEL_FILES[-1]).unlink()
        self.assertEqual(self.voice.not_ready(), "no_model_files")
        (self.root / "ref.wav").unlink()
        self.assertEqual(self.voice.not_ready(), "no_reference_wav")

    def test_missing_interpreter(self) -> None:
        with mock.patch.object(supervisor, "PYTHON", str(self.root / "no-python")):
            self.assertEqual(self.voice.not_ready(), "no_interpreter")

    def test_low_memory(self) -> None:
        with mock.patch.object(supervisor, "free_commit_gb", return_value=0.5):
            self.assertEqual(self.voice.not_ready(), "low_memory")

    def test_failed_start_is_remembered(self) -> None:
        # The cheap checks pass, but the server dies while loading.
        server = self.root / "dies.py"
        server.write_text("raise SystemExit(1)", encoding="utf-8")
        with (
            mock.patch.object(supervisor, "SERVER", server),
            mock.patch.object(supervisor, "port_taken", return_value=False),
        ):
            self.assertEqual(self.voice.start(), "start_failed")
        self.assertEqual(self.voice.not_ready(), "start_failed")

    def test_foreign_server_on_the_child_port(self) -> None:
        with (
            socket.create_server(("127.0.0.1", 0)) as other,
            mock.patch.object(supervisor, "CHILD_PORT", other.getsockname()[1]),
            mock.patch.object(supervisor.subprocess, "Popen") as popen,
        ):
            self.assertEqual(self.voice.start(), "port_taken")
        popen.assert_not_called()
        self.assertEqual(self.voice.not_ready(), "port_taken")

    def test_ready_only_with_our_token(self) -> None:
        answer = {"ready": True, "token": "theirs"}

        class Health(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt: str, *args: object) -> None:
                pass

        other = ThreadingHTTPServer(("127.0.0.1", 0), Health)
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.voice.token = "ours"
        with mock.patch.object(supervisor, "CHILD", f"http://127.0.0.1:{other.server_port}"):
            self.assertFalse(self.voice._ready())
            answer["token"] = "ours"
            self.assertTrue(self.voice._ready())


if __name__ == "__main__":
    unittest.main()
