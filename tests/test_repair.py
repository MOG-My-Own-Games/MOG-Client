import hashlib
import threading
from types import SimpleNamespace

import pytest

from mog_client import manager
from mog_client.config import InstalledGame
from mog_client import transfer
from mog_client.transfer import verify_and_repair


def sha(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


class Server:
    """Holds a finished install whose files are `files`; `download_file` hands them out."""

    def __init__(self, files: dict[str, bytes], state: str = "done"):
        self.files, self.state, self.downloaded = files, state, []

    def get_session(self, gid):
        return {"id": 7, "state": self.state} if self.state else {}

    def list_files(self, gid, session_id=None):
        return {"files": [{"path": p, "size_bytes": len(d), "sha1": sha(d)} for p, d in self.files.items()]}

    def download_file_to(self, gid, path, part, session_id=None, on_progress=None, timeout=30.0):
        """What the real one does: a half file is continued (a Range request), and the answer is the size of the file."""
        data = self.files[path]
        have = part.stat().st_size if part.is_file() else 0
        self.downloaded.append((path, have))
        with open(part, "ab" if have else "wb") as out:
            out.write(data[have:])
        if on_progress:
            on_progress(len(data), len(data))
        return len(data)


def test_a_wrong_and_a_missing_file_are_fetched_again_and_a_right_one_is_left(tmp_path):
    server = Server({"a.bin": b"right", "sub/b.bin": b"wanted", "c.bin": b"fine"})
    (tmp_path / "a.bin").write_bytes(b"broken")
    (tmp_path / "c.bin").write_bytes(b"fine")

    result = verify_and_repair(server, 1, tmp_path, 7, log=lambda t: None, warn=lambda t: None, fetch_missing=True)

    assert (result.checked, result.repaired, result.failed) == (3, 2, [])
    assert sorted(p for p, _ in server.downloaded) == ["a.bin", "sub/b.bin"]
    assert (tmp_path / "a.bin").read_bytes() == b"right" and (tmp_path / "sub/b.bin").read_bytes() == b"wanted"
    assert not list(tmp_path.rglob("*.mog-part"))


def test_a_missing_file_is_only_fetched_when_asked(tmp_path):
    server = Server({"a.bin": b"x"})
    result = verify_and_repair(server, 1, tmp_path, 7, log=lambda t: None, warn=lambda t: None)
    assert result.checked == 0 and server.downloaded == []


def test_a_file_that_stays_wrong_is_reported(tmp_path):
    server = Server({"a.bin": b"right"})
    server.download_file_to = lambda gid, path, part, session_id=None, on_progress=None, timeout=30.0: part.write_bytes(b"still wrong")
    result = verify_and_repair(server, 1, tmp_path, 7, log=lambda t: None, warn=lambda t: None, fetch_missing=True)
    assert result.failed == ["a.bin"] and result.repaired == 0


def test_progress_is_reported_and_a_stop_ends_the_check(tmp_path):
    server = Server({"a": b"1", "b": b"2", "c": b"3"})
    seen, stop = [], threading.Event()

    def progress(done, total):
        seen.append((done, total))
        if done == 1:
            stop.set()

    result = verify_and_repair(
        server, 1, tmp_path, 7, log=lambda t: None, warn=lambda t: None, fetch_missing=True, on_progress=progress, stop=stop
    )
    assert result.stopped and seen == [(0, 3), (1, 3)] and [p for p, _ in server.downloaded] == ["a", "b"]


def rec(tmp_path, **kw):
    return InstalledGame(game_id=4, name="G", install_dir=str(tmp_path), **kw)


def test_repair_checks_the_games_own_folder(tmp_path):
    (tmp_path / "G").mkdir()
    server = Server({"x.bin": b"data"})
    result = manager.repair(rec(tmp_path, files_dir=str(tmp_path / "G")), server, threading.Event(), lambda t: None)
    assert result.repaired == 1 and (tmp_path / "G" / "x.bin").read_bytes() == b"data"


@pytest.mark.parametrize("state", ["", "failed", "expired"])
def test_repair_needs_the_server_to_still_hold_the_install(tmp_path, state):
    with pytest.raises(RuntimeError, match="no longer holds"):
        manager.repair(rec(tmp_path), Server({}, state), threading.Event(), lambda t: None)


def test_repair_says_when_the_list_is_not_to_be_had(tmp_path):
    server = Server({})

    def refuse(gid, session_id=None):
        raise RuntimeError("HTTP 500")

    server.list_files = refuse
    with pytest.raises(RuntimeError, match="could not list"):
        manager.repair(rec(tmp_path), server, threading.Event(), lambda t: None)


class Regenerating(Server):
    """A server whose cache is gone; `start_session` makes it again, in the states `states` (the last one ends the wait)."""

    def __init__(self, states, refuse_first=0, error=None):
        super().__init__({}, "")
        self.states, self.started, self.refuse, self.error = list(states), [], refuse_first, error
        self.c = SimpleNamespace(base="http://server")

    def start_session(self, gid, installer_path, proton, ttl, **kw):
        if self.refuse:
            self.refuse -= 1
            raise RuntimeError("HTTP 429: Too many concurrent installs")
        self.started.append((gid, installer_path, kw))
        self.state = self.states[0]
        return {"id": 7, "state": self.states[0], "vnc_url": "/vnc"}

    def get_session(self, gid, session_id=None):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        self.state = state
        return {"id": 7, "state": state, "error": self.error} if state else {}


def test_the_install_is_said_to_be_held_only_while_a_finished_session_is(tmp_path):
    assert manager.holds_install(Server({}, "done"), 1) is True
    assert manager.holds_install(Server({}, "failed"), 1) is False and manager.holds_install(Server({}, ""), 1) is False


def test_the_cache_is_made_again_with_the_installers_the_server_has_saved_and_nothing_is_downloaded(tmp_path, monkeypatch):
    monkeypatch.setattr("mog_client.transfer.POLL_INTERVAL", 0)
    server = Regenerating(["installing", "streaming", "done"])

    assert manager.regenerate_cache(rec(tmp_path), server, threading.Event(), lambda t: None) is True

    assert server.started == [(4, None, {"extract_only": None})] and server.downloaded == []  # no installer named: the saved order is used


def test_a_busy_server_is_asked_again_and_a_stop_ends_the_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(manager, "QUEUE_RETRY_SECONDS", 0)
    server = Regenerating(["done"], refuse_first=1)
    seen = []
    assert manager.regenerate_cache(rec(tmp_path), server, threading.Event(), lambda t: None, seen.append) is True
    assert seen[0] == {"state": "queued"}

    stop = threading.Event()
    stop.set()
    assert manager.regenerate_cache(rec(tmp_path), Regenerating(["done"], refuse_first=5), stop, lambda t: None) is False


def test_an_install_that_needs_a_hand_or_fails_is_an_error_not_a_check(tmp_path, monkeypatch):
    monkeypatch.setattr("mog_client.transfer.POLL_INTERVAL", 0)
    with pytest.raises(RuntimeError, match="manual installer pick, open http://server/vnc"):
        manager.regenerate_cache(rec(tmp_path), Regenerating(["awaiting_installer"]), threading.Event(), lambda t: None)
    with pytest.raises(RuntimeError, match="could not make the install again: wine crashed"):
        manager.regenerate_cache(rec(tmp_path), Regenerating(["installing", "failed"], error="wine crashed"), threading.Event(), lambda t: None)


def test_a_save_the_game_wrote_over_an_installer_file_is_not_put_back(tmp_path):
    server = Server({"a.bin": b"right", "save.dat": b"empty"})
    (tmp_path / "a.bin").write_bytes(b"broken")
    (tmp_path / "save.dat").write_bytes(b"progress")

    result = verify_and_repair(
        server, 1, tmp_path, 7, log=lambda t: None, warn=lambda t: None, fetch_missing=True, keep=lambda p: p == "save.dat"
    )

    assert (result.repaired, result.kept, server.downloaded) == (1, ["save.dat"], [("a.bin", 0)])
    assert (tmp_path / "save.dat").read_bytes() == b"progress"


def test_repair_leaves_the_files_the_save_sync_tracks(tmp_path, monkeypatch):
    (tmp_path / "G").mkdir()
    (tmp_path / "G" / "save.dat").write_bytes(b"progress")
    state = SimpleNamespace(tracked={"game/G/save.dat": object()})
    monkeypatch.setattr(manager, "load_state", lambda gid: state)
    monkeypatch.setattr(manager, "save_install_manifest", lambda gid, files: None)
    server = Server({"save.dat": b"empty"})

    result = manager.repair(rec(tmp_path, files_dir=str(tmp_path / "G")), server, threading.Event(), lambda t: None)

    assert result.kept == ["save.dat"] and server.downloaded == []
    assert (tmp_path / "G" / "save.dat").read_bytes() == b"progress"


def test_the_check_tells_how_many_bytes_it_has_read_so_the_bar_can_move(tmp_path):
    files = {"a.bin": b"a" * 5_000_000, "b.bin": b"b" * 3_000_000, "gone.bin": b"c" * 700}
    for name in ("a.bin", "b.bin"):
        (tmp_path / name).write_bytes(files[name])  # gone.bin is not there: fetch_missing is off, it is passed over
    seen = []

    result = verify_and_repair(
        Server(files), 1, tmp_path, 7, log=lambda t: None, warn=lambda t: None, on_bytes=lambda done, total: seen.append((done, total))
    )

    total = sum(len(d) for d in files.values())
    assert result.checked == 2
    assert all(t == total for _, t in seen)
    assert [d for d, _ in seen] == sorted(d for d, _ in seen)  # never backwards
    assert seen[-1] == (total, total)  # and it ends at the end
    assert any(0 < d < 5_000_000 for d, _ in seen)  # inside a big file too, not only between files


def test_the_check_can_be_stopped_in_the_middle_of_a_big_file_without_calling_it_wrong(tmp_path):
    data = {"big.bin": b"x" * 20_000_000, "next.bin": b"y"}
    (tmp_path / "big.bin").write_bytes(data["big.bin"])
    server = Server(data)
    stop = threading.Event()

    result = verify_and_repair(
        server, 1, tmp_path, 7, log=lambda t: None, warn=lambda t: None, fetch_missing=True,
        stop=stop, on_bytes=lambda done, total: stop.set() if done >= 4_000_000 else None,
    )

    assert result.stopped
    assert result.checked == 0 and result.failed == [] and result.repaired == 0
    assert server.downloaded == []  # a half-read file is not a corrupt one: nothing is fetched again


# --- a big file fetched again: from a half file, with tries, and nothing held in memory ---


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(transfer.time, "sleep", lambda s: None)


def repair(server, tmp_path, **kw):
    lines = []
    result = verify_and_repair(server, 1, tmp_path, 7, log=lines.append, warn=lines.append, fetch_missing=True, **kw)
    return result, lines


def test_a_half_file_from_an_earlier_run_is_continued_and_not_fetched_again(tmp_path):
    data = b"0123456789" * 100
    server = Server({"big.bin": data})
    (tmp_path / "big.bin.mog-part").write_bytes(data[:400])

    result, lines = repair(server, tmp_path)

    assert result.repaired == 1 and server.downloaded == [("big.bin", 400)]
    assert (tmp_path / "big.bin").read_bytes() == data and not list(tmp_path.glob("*.mog-part"))
    assert any("continuing from 400 B" in line for line in lines)


def test_a_cut_connection_is_tried_again_from_where_it_got_to(tmp_path):
    data = b"abcdefghij" * 50
    server = Server({"big.bin": data})
    real, calls = server.download_file_to, []

    def cut_once(gid, path, part, session_id=None, on_progress=None, timeout=30.0):
        calls.append(1)
        if len(calls) == 1:
            part.write_bytes(data[:200])  # what came in before the cable was pulled
            raise RuntimeError("the download was cut short at 200 B of 500 B")
        return real(gid, path, part, session_id, on_progress, timeout)

    server.download_file_to = cut_once
    result, lines = repair(server, tmp_path)

    assert result.repaired == 1 and (tmp_path / "big.bin").read_bytes() == data
    assert server.downloaded == [("big.bin", 200)]  # the second try went on from the 200 bytes
    assert any("trying again (1/3)" in line for line in lines)


def test_a_file_that_never_comes_is_given_up_on_after_the_tries_and_its_half_is_kept(tmp_path):
    server = Server({"big.bin": b"x" * 100})
    attempts = []

    def never(gid, path, part, session_id=None, on_progress=None, timeout=30.0):
        attempts.append(1)
        part.write_bytes(b"x" * len(attempts))
        raise RuntimeError("too slow: 0 B in 45s")

    server.download_file_to = never
    result, lines = repair(server, tmp_path)

    assert result.failed == ["big.bin"] and len(attempts) == transfer.REPAIR_TRIES
    assert (tmp_path / "big.bin.mog-part").is_file() and not (tmp_path / "big.bin").exists()  # for the next run to go on from
    assert any("repair failed after 4 tries" in line for line in lines)


def test_a_half_file_that_is_not_a_piece_of_the_file_is_thrown_away_and_the_file_fetched_whole(tmp_path):
    data = b"the right file"
    server = Server({"big.bin": data})
    (tmp_path / "big.bin.mog-part").write_bytes(b"XXXXX")  # a piece of an older version of it

    result, lines = repair(server, tmp_path)

    assert result.repaired == 1 and (tmp_path / "big.bin").read_bytes() == data
    assert [have for _, have in server.downloaded] == [5, 0]  # continued, wrong, then from nothing
    assert any("not the server's file" in line for line in lines)


def test_a_half_file_longer_than_the_file_is_not_continued(tmp_path):
    server = Server({"a.bin": b"short"})
    (tmp_path / "a.bin.mog-part").write_bytes(b"much longer than the file can be")

    result, _ = repair(server, tmp_path)

    assert result.repaired == 1 and server.downloaded == [("a.bin", 0)]


def test_a_stop_in_the_middle_of_a_file_leaves_the_half_for_next_time(tmp_path):
    data = b"z" * 300
    server = Server({"big.bin": data})
    stop = threading.Event()

    def pieces(gid, path, part, session_id=None, on_progress=None, timeout=30.0):
        part.write_bytes(data[:100])
        stop.set()
        on_progress(100, 300)  # the check hears it and ends
        raise AssertionError("not reached")

    server.download_file_to = pieces
    result, _ = repair(server, tmp_path, stop=stop)

    assert result.stopped and (tmp_path / "big.bin.mog-part").read_bytes() == data[:100]


def test_a_big_file_says_how_far_it_has_come(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "REPAIR_LOG_EVERY", 0.0)
    data = b"y" * 2048
    server = Server({"big.bin": data})

    _, lines = repair(server, tmp_path)

    assert any("big.bin: 2.0 KiB of 2.0 KiB" in line or "big.bin: 2048 B of 2048 B" in line for line in lines)
