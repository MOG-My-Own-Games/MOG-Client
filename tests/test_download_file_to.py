"""One file of the install fetched in pieces into a half file: continued with a Range request, never held in memory."""

import http.server
import threading

import pytest

from mog_client import api
from mog_client.api import Client, MogClient

DATA = bytes(range(256)) * 400  # 100 KiB


class Handler(http.server.BaseHTTPRequestHandler):
    mode = "range"  # range | whole | cut | stall
    seen: list[str | None] = []

    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802
        Handler.seen.append(self.headers.get("Range"))
        rng = self.headers.get("Range")
        start = int(rng.split("=")[1].split("-")[0]) if rng and Handler.mode != "whole" else 0
        if start >= len(DATA):
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{len(DATA)}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = DATA[start:]
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if Handler.mode == "cut":
            self.wfile.write(body[: len(body) // 2])  # the length said more than comes
            self.wfile.flush()
            return
        self.wfile.write(body)


@pytest.fixture
def server():
    Handler.mode, Handler.seen = "range", []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield MogClient(Client(f"http://127.0.0.1:{httpd.server_address[1]}", "u", "p"))
    httpd.shutdown()


def test_a_file_is_streamed_into_the_half_file_with_its_progress(server, tmp_path):
    part, seen = tmp_path / "f.mog-part", []

    size = server.download_file_to(1, "dir/f.bin", part, session_id=7, on_progress=lambda w, t: seen.append((w, t)))

    assert size == len(DATA) and part.read_bytes() == DATA
    assert seen[-1] == (len(DATA), len(DATA)) and Handler.seen == [None]


def test_a_half_file_is_continued_with_a_range_request(server, tmp_path):
    part = tmp_path / "f.mog-part"
    part.write_bytes(DATA[:30000])

    size = server.download_file_to(1, "f.bin", part)

    assert size == len(DATA) and part.read_bytes() == DATA and Handler.seen == ["bytes=30000-"]


def test_a_server_that_sends_it_all_again_starts_the_half_file_over(server, tmp_path):
    Handler.mode = "whole"
    part = tmp_path / "f.mog-part"
    part.write_bytes(b"not a piece of it")

    server.download_file_to(1, "f.bin", part)

    assert part.read_bytes() == DATA  # not the old bytes with the file after them


def test_a_connection_cut_short_is_an_error_and_what_came_stays(server, tmp_path):
    Handler.mode = "cut"
    part = tmp_path / "f.mog-part"

    with pytest.raises(RuntimeError, match="cut short"):
        server.download_file_to(1, "f.bin", part)

    assert 0 < part.stat().st_size < len(DATA)  # the next try goes on from there


def test_a_half_file_that_is_already_all_of_it_is_left_for_the_hash_to_judge(server, tmp_path):
    part = tmp_path / "f.mog-part"
    part.write_bytes(DATA)

    assert server.download_file_to(1, "f.bin", part) == len(DATA) and part.read_bytes() == DATA


def test_a_link_that_crawls_is_given_up_on(server, tmp_path, monkeypatch):
    monkeypatch.setattr(api, "DOWNLOAD_STALL_SECONDS", 0.0)
    monkeypatch.setattr(api, "DOWNLOAD_STALL_BYTES", 10**9)  # more than any window can bring: too slow

    with pytest.raises(RuntimeError, match="too slow"):
        server.download_file_to(1, "f.bin", tmp_path / "f.mog-part")
