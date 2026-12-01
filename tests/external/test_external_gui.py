"""The games of the external launchers in the window: a library each, started from here for the first time."""

import json
import os
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mog_client import config, launcher, manager  # noqa: E402
from mog_client import external  # noqa: E402
from mog_client.external import quiver  # noqa: E402
from mog_client.config import Settings, load_library  # noqa: E402
from mog_client.gui import app as gui  # noqa: E402

QID = "github:Quest64Recomp/Quest64Recomp"


@pytest.fixture(autouse=True)
def invented_ports(monkeypatch):
    """The known ports' save places, with invented names: the tests check the mechanism, not any one game's table."""
    monkeypatch.setattr(
        quiver,
        "PORTS",
        [
            (
                ("quest64recomp",),
                {
                    "portable": ["game/saves"],
                    "linux": ["xdg-config/Quest64Remixed/saves"],
                    "windows": ["users/USER/AppData/Local/Quest64Remixed/saves"],
                },
            ),
            (("bladearena2-recomp", "bladearenaiirecomp"), {"linux": ["xdg-data/Blade Arena II/saves"]}),
        ],
    )


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(gui.STYLE)
    return app


@pytest.fixture
def quiver_data(tmp_path):
    data = tmp_path / "quiver"
    program = data / "apps" / "Quest64Remixed" / "Quest64Remixed"
    program.parent.mkdir(parents=True)
    program.write_bytes(b"\x7fELF....")
    (data / "library.json").write_text(json.dumps([{"id": QID, "overrides": {"name": "Quest 64: Remixed"}}]))
    (data / "installs.json").write_text(json.dumps({QID: {"folder": "Quest64Remixed", "executables": ["Quest64Remixed"]}}))
    return data


def make_window(qapp, monkeypatch, tmp_path, **settings):
    monkeypatch.setattr(config, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(launcher, "_known", ["faugus", "umu", "wine"])
    config.save_settings(Settings(base="http://server:5000", user="u", password="p", **settings))
    app = gui.App()
    monkeypatch.setattr(app, "fetch_videos", lambda game_id: None)
    window = gui.MainWindow(app)
    window.resize(1100, 640)
    window.show()
    return window


@pytest.fixture
def win(qapp, monkeypatch, tmp_path, quiver_data):
    window = make_window(qapp, monkeypatch, tmp_path, external={"quiver": {"library": True, "dir": str(quiver_data)}})
    yield window
    window.pad_stop.set()
    window.close()


def pump(qapp):
    for _ in range(4):
        qapp.processEvents()


def wait_for(qapp, condition, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pump(qapp)
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_the_games_quiver_installed_are_a_library_of_their_own_next_to_the_servers(win, qapp):
    win.set_games([{"id": 5, "name": "Other", "fs_name": "Other", "library_id": 1, "igdb_id": None}])
    win.library.set_libraries([{"id": 1, "name": "Games"}])
    pump(qapp)

    names = [win.library.libs.item(i).text() for i in range(win.library.libs.count())]
    assert names == ["All games", "Games", "External Launchers"]
    stand = next(g for g in win.app.games.values() if g.get("external"))
    assert stand["id"] < 0 and stand["library_id"] == external.LIBRARY_ID

    win.library.libs.setCurrentRow(2)
    win.library.libs.itemActivated.emit(win.library.libs.item(2))  # A on it
    pump(qapp)
    assert list(win.library.items) == [stand["id"]]


def test_with_the_library_off_nothing_of_quiver_is_listed(qapp, monkeypatch, tmp_path, quiver_data):
    window = make_window(qapp, monkeypatch, tmp_path, external={"quiver": {"dir": str(quiver_data)}})
    try:
        window.set_games([])
        window.library.set_libraries([{"id": 1, "name": "Games"}])
        assert [window.library.libs.item(i).text() for i in range(window.library.libs.count())] == ["All games", "Games"]
        assert not [g for g in window.app.games.values() if g.get("external")]
    finally:
        window.pad_stop.set()
        window.close()


def test_turning_the_library_on_adds_its_games_and_off_takes_them_away_but_keeps_the_choice(win, qapp):
    win.use_external("quiver", False)
    assert not [g for g in win.app.games.values() if g.get("external")] and config.load_settings().external_library("quiver") is False
    win.use_external("quiver", True)
    assert [g["name"] for g in win.app.games.values() if g.get("external")] == ["Quest 64: Remixed"]
    assert config.load_settings().external_library("quiver") is True


def test_the_first_start_from_here_makes_the_server_entry_and_a_record_and_then_plays(win, qapp, monkeypatch):
    win.set_games([])
    win.library.set_libraries([])
    stand = next(g for g in win.app.games.values() if g.get("external"))
    asked = []

    class Server:
        def import_game(self, name, library_id=None, port=None, title=None, igdb_id=None, claim_id=None):
            asked.append((name, port, title))
            return {"id": 77, "name": name, "fs_name": name, "library_id": None, "igdb_id": None}

        def game_sizes(self, game_id):
            return {"installer": 0, "installed": 0}

        def __getattr__(self, name):  # whatever else the new game's page asks the server for: nothing
            def nothing(*args, **kwargs):
                raise RuntimeError("not in this test")

            return nothing

    monkeypatch.setattr(win.app, "client", lambda: Server())
    monkeypatch.setattr(manager, "finish_setup", lambda *a, **k: False)
    played = []
    monkeypatch.setattr(gui.GamePage, "_launch", lambda self, rec, starting=False: played.append(rec.game_id))
    win.show_game(stand["id"])
    page = win.game_pages[stand["id"]]

    page.play_external()

    assert wait_for(qapp, lambda: played)
    assert asked == [("Quest 64: Remixed", "quiver:" + QID.lower(), "Quest 64: Remixed")]  # no separate port name here: the game's is used for both and played == [77]
    rec = load_library()[77]
    assert (rec.external_id, rec.external_launcher, rec.imported, rec.explicit_saves) == (QID, "quiver", True, True)
    assert 77 in win.app.games and win.app.games[77]["library_id"] == external.LIBRARY_ID
    assert not [g for g in win.app.games.values() if g["id"] < 0]  # the stand-in is gone: the record's entry took its place


def test_a_server_that_cannot_be_reached_leaves_the_game_listed_and_says_why(win, qapp, monkeypatch):
    win.set_games([])
    stand = next(g for g in win.app.games.values() if g.get("external"))

    class Server:
        def import_game(self, name, **kwargs):
            raise RuntimeError("out of reach")

    monkeypatch.setattr(win.app, "client", lambda: Server())
    win.show_game(stand["id"])
    win.game_pages[stand["id"]].play_external()

    assert wait_for(qapp, lambda: win.overlay.showing)
    assert "out of reach" in win.overlay.body.text() and not load_library()
    assert stand["id"] in win.app.games


def test_a_quiver_game_cannot_be_moved_into_mog(win):
    rec = config.InstalledGame(game_id=9, name="Z", install_dir="/x", imported=True, external_id=QID, external_launcher="quiver")
    with pytest.raises(manager.MoveError, match="Quiver"):
        manager.move_into_mog(rec, Settings())


def test_the_library_is_not_listed_while_no_launcher_has_a_game(qapp, monkeypatch, tmp_path):
    empty = tmp_path / "recomp"
    empty.mkdir()
    (empty / "library.json").write_text(json.dumps({"installed": {}}))
    window = make_window(qapp, monkeypatch, tmp_path, external={"recomp": {"library": True, "dir": str(empty)}})
    try:
        window.set_games([])
        window.library.set_libraries([{"id": 1, "name": "Games"}])
        assert [window.library.libs.item(i).text() for i in range(window.library.libs.count())] == ["All games", "Games"]
    finally:
        window.pad_stop.set()
        window.close()


def test_the_data_folder_rows_show_the_folder_in_use_and_who_chose_it(win, quiver_data, monkeypatch, tmp_path):
    win.open_settings()
    page = win.current_page()

    folder = page._external_folder_rows["quiver"].status.text()
    assert folder == f"Using: {quiver_data} (chosen)"  # the one the test fixture points to
    assert page._external_rows["quiver"].status.text() == f"Found: {quiver_data}"
    # one that was not found anywhere says so, instead of leaving the row bare
    nowhere = tmp_path / "nowhere"
    monkeypatch.setattr(page.win.app.settings, "external", {})
    monkeypatch.setattr(external.recomp, "default_dirs", lambda: [nowhere])
    page._external_status("recomp")
    assert "No folder in use" in page._external_folder_rows["recomp"].status.text()


def test_every_launcher_has_a_toggle_in_the_settings_and_they_share_one_library(qapp, monkeypatch, tmp_path, quiver_data):
    recomp_data = tmp_path / "recomp"
    folder = tmp_path / "Recomp Library" / "recompia"
    (folder / "usr/bin").mkdir(parents=True)
    (folder / "usr/bin/recompia").write_bytes(b"\x7fELF....")
    recomp_data.mkdir()
    (recomp_data / "library.json").write_text(
        json.dumps({"installed": {"recompia": {"id": "recompia", "name": "Recompia", "path": str(folder), "exe": "usr/bin/recompia"}}})
    )
    window = make_window(
        qapp, monkeypatch, tmp_path,
        external={"quiver": {"library": True, "dir": str(quiver_data)}, "recomp": {"library": True, "dir": str(recomp_data)}},
    )
    try:
        window.set_games([])
        window.library.set_libraries([])
        pump(qapp)

        names = [window.library.libs.item(i).text() for i in range(window.library.libs.count())]
        assert names == ["All games", "External Launchers"]  # one library for both
        stands = {g["external"]: g for g in window.app.games.values() if g.get("external")}
        assert set(stands) == {"quiver", "recomp"} and {g["library_id"] for g in stands.values()} == {external.LIBRARY_ID}
        # one off, the other stays, and so does the library
        window.use_external("recomp", False)
        assert [g["external"] for g in window.app.games.values() if g.get("external")] == ["quiver"]
        assert config.load_settings().external_library("quiver") is True
        window.library.set_libraries([])
        assert window.library.libs.count() == 2
        window.use_external("quiver", False)
        window.library.set_libraries([])
        assert window.library.libs.count() == 1  # no launcher on: no library
    finally:
        window.pad_stop.set()
        window.close()
