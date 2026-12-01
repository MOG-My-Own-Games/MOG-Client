"""RecompLauncher's games: read from its library.json and catalog, and their saves limited to the places named."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import FakeServer

from mog_client import external, manager
from mog_client.config import EXTERNAL_REGISTRATION, Settings, load_library
from mog_client.external import base, recomp
from mog_client.saves import importer, sync
from mog_client.saves.devices import DeviceRecord
from mog_client.saves.state import load_state


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    for variable in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(recomp.sys, "platform", "linux")
    recomp._cache.clear()
    data = home / ".local/share/com.recomplauncher.app"
    (data / "cache").mkdir(parents=True)
    return SimpleNamespace(home=home, data=data, tmp=tmp_path)


def put(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def write(world, installed: dict, catalog: list | None = None) -> None:
    (world.data / "library.json").write_text(json.dumps({"format": 4, "installed": installed, "settings": {}}))
    (world.data / "cache" / "pc-catalog.json").write_text(json.dumps({"apps": catalog or [], "platform": "pc"}))
    recomp._cache.clear()


def game_folder(world, name="recompia", exe="usr/bin/recompia") -> Path:
    folder = world.tmp / "Recomp Library" / name
    put(folder / exe, b"\x7fELF....").chmod(0o755)
    return folder


def record(folder: Path, **extra) -> dict:
    return {"id": "recompia", "name": "Recompia", "version": "0.21.0", "tag": "v0.21.0", "path": str(folder), "exe": "usr/bin/recompia", "proton": False, **extra}


CATALOG = [
    {
        "id": "recompia", "name": "Recompia", "blurb": "Pokopia, native.", "description": "", "cover": "https://example.test/cover.jpg",
        "game": "Pokemon Pokopia", "about": {"igdb": 4242, "summary": "The original."},
        "launcher": {"saves": ["{install}/save", "{local}/Recompia/saves", "{config}/Recompia", "{documents}/Recompia", "{pad}/x", "{appdata}/y"]},
    }
]


def test_the_data_folder_is_found_where_recomplauncher_keeps_it_or_where_the_user_pointed(world, tmp_path):
    assert recomp.find() is None
    write(world, {})
    assert recomp.find() == world.data
    other = tmp_path / "portable"
    (other).mkdir()
    (other / "library.json").write_text(json.dumps({"installed": {}}))
    assert recomp.find(str(other)) == other
    # a library.json that is not its own is not it
    (world.data / "library.json").write_text(json.dumps({"apps": []}))
    assert recomp.find() is None


def test_the_flatpak_build_keeps_its_data_below_its_own_folder(world):
    flatpak = world.home / ".var/app/com.recomplauncher.RecompLauncher/data/com.recomplauncher.app"
    flatpak.mkdir(parents=True)
    (flatpak / "library.json").write_text(json.dumps({"installed": {}}))
    assert recomp.find() == flatpak


def test_a_game_is_listed_with_its_names_art_program_and_the_game_it_is_a_port_of(world):
    write(world, {"recompia": record(game_folder(world))}, CATALOG)

    (game,) = recomp.installed(world.data)

    # shown under the game's own name; the port's is kept apart
    assert (game.launcher, game.id, game.name, game.port_name, game.version, game.target) == ("recomp", "recompia", "Pokemon Pokopia", "Recompia", "0.21.0", "linux")
    assert game.executable == game.folder / "usr/bin/recompia"
    assert (game.cover, game.description) == ("https://example.test/cover.jpg", "Pokopia, native.")
    assert game.igdb_id == 4242
    assert game.port == {"launcher": "recomp", "port_id": "recompia", "port_name": "Recompia", "version": "0.21.0"}
    assert game.port_key == "recomp:recompia"


def test_a_game_the_catalog_does_not_know_is_listed_by_what_the_library_says(world):
    write(world, {"recompia": record(game_folder(world))}, [])

    (game,) = recomp.installed(world.data)

    assert (game.name, game.port_name, game.cover, game.igdb_id) == ("Recompia", "Recompia", "", None)  # nothing says it is a port of another game


def test_a_game_with_no_folder_on_disk_is_left_out(world):
    write(world, {"recompia": record(world.tmp / "gone")}, CATALOG)
    assert recomp.installed(world.data) == []


def test_the_saves_are_the_places_the_game_names_as_keys_and_nothing_it_cannot_name(world):
    write(world, {"recompia": record(game_folder(world))}, CATALOG)

    (game,) = recomp.installed(world.data)

    # {pad} and {appdata} are not places MOG can name, so they are left out
    assert game.keys == ["game/save", "xdg-data/Recompia/saves", "xdg-config/Recompia", "home/Documents/Recompia"]


def test_the_games_own_file_is_read_before_the_catalog_and_the_players_own_places_are_added(world):
    folder = game_folder(world)
    (folder / "recomplauncher.json").write_text(json.dumps({"saves": ["{data}/saves", "../outside"]}))
    write(world, {"recompia": record(folder, more_save_places=["{home}/Games/Recompia"])}, CATALOG)

    (game,) = recomp.installed(world.data)

    assert game.keys == ["game/recompdata/saves", "home/Games/Recompia"]


def test_a_place_the_player_chose_replaces_the_one_the_launcher_set(world):
    folder = game_folder(world)
    mine = world.home / "mysaves"
    write(world, {"recompia": record(folder, save_place="{install}/save", save_override=str(mine))}, CATALOG)

    (game,) = recomp.installed(world.data)

    assert game.keys == ["home/mysaves"]


def test_a_pattern_is_the_files_it_names_today(world):
    folder = game_folder(world)
    put(folder / "data/MemoryCard0.raw")
    put(folder / "data/MemoryCard1.raw")
    put(folder / "data/other.bin")
    write(world, {"recompia": record(folder, save_place="{install}/data/MemoryCard*.raw")}, [])

    (game,) = recomp.installed(world.data)

    assert game.keys == ["game/data/MemoryCard0.raw", "game/data/MemoryCard1.raw"]


def test_a_windows_build_keeps_its_saves_in_the_shared_prefix_of_the_launcher(world):
    folder = game_folder(world, exe="Recompia.exe")
    write(world, {"recompia": record(folder, exe="Recompia.exe", proton=True)}, CATALOG)

    (game,) = recomp.installed(world.data)

    assert (game.target, game.prefix) == ("windows", world.data / "proton" / "pfx")
    assert game.keys[:3] == ["game/save", "users/USER/AppData/Local/Recompia/saves", "users/USER/AppData/Roaming/Recompia"]


def test_a_change_in_the_files_is_read_again(world):
    write(world, {"recompia": record(game_folder(world))}, CATALOG)
    assert recomp.installed(world.data)[0].version == "0.21.0"
    library = json.loads((world.data / "library.json").read_text())
    library["installed"]["recompia"].update(version="0.22.0", tag="v0.22.0")
    (world.data / "library.json").write_text(json.dumps(library) + " ")  # the size changes with it

    assert recomp.installed(world.data)[0].version == "0.22.0"


def test_a_game_in_a_folder_mog_keeps_is_not_listed_again(world):
    folder = game_folder(world)
    write(world, {"recompia": record(folder)}, CATALOG)
    (game,) = recomp.installed(world.data)
    imports = world.tmp / "data" / "imports"

    assert external.managed_by_mog(game, [str(folder)], imports) is True  # MOG has its own record of this folder
    assert external.managed_by_mog(game, [], imports) is False
    inside = base.ExternalGame(launcher="recomp", id="x", name="X", folder=imports / "218", executable=None)
    assert external.managed_by_mog(inside, [], imports) is True  # a folder MOG made for a game added from outside


def test_the_launchers_have_their_own_keys_libraries_and_ids():
    keys = list(external.LAUNCHERS)
    assert keys == ["quiver", "recomp"]
    assert external.LIBRARY_ID < 0 and external.LIBRARY_NAME == "External Launchers"  # one library for all of them
    # the same name in two launchers is two games
    assert base.virtual_id("quiver", "x") != base.virtual_id("recomp", "x")


# --- the server's entry and the saves ---


def adopt(world, **extra):
    write(world, {"recompia": record(game_folder(world), **extra)}, CATALOG)
    (game,) = recomp.installed(world.data)
    game.executable = None  # no launch files are written in a test
    return game


def test_the_first_start_asks_the_server_for_an_entry_of_the_port_under_the_original_game(world):
    game = adopt(world)
    asked = []
    client = SimpleNamespace(import_game=lambda name, **kw: asked.append((name, kw)) or {"id": 61, "name": "Pokemon Pokopia"})

    entry = manager.register_external_game(client, game)

    assert entry["id"] == 61
    assert asked == [("Recompia", {"port": "recomp:recompia", "title": "Pokemon Pokopia", "igdb_id": 4242, "claim_id": None})]


def test_a_record_of_a_port_keeps_what_the_server_is_told_of_its_saves(world):
    game = adopt(world)

    rec = manager.adopt_external_game(game, {"id": 61, "name": "Pokemon Pokopia"})

    assert (rec.external_launcher, rec.external_id, rec.explicit_saves, rec.imported) == ("recomp", "recompia", True, True)
    assert rec.external_port["port_name"] == "Recompia"
    assert load_state(61).includes == sorted(["game/save", "xdg-data/Recompia/saves", "xdg-config/Recompia", "home/Documents/Recompia"])
    assert manager.record_of_external("recomp", "recompia").game_id == 61 and manager.record_of_external("quiver", "recompia") is None


def test_an_update_of_the_port_changes_the_version_its_saves_are_labelled_with(world):
    game = adopt(world)
    manager.adopt_external_game(game, {"id": 61, "name": "Pokemon Pokopia"})
    game.version = "0.22.0"

    changed = manager.follow_external([game])

    assert [r.external_port["version"] for r in changed] == ["0.22.0"]
    assert load_library()[61].external_port["version"] == "0.22.0"


def test_a_save_sent_from_a_port_says_which_port_made_it(world):
    game = adopt(world)
    rec = manager.adopt_external_game(game, {"id": 61, "name": "Pokemon Pokopia"})
    put(world.home / ".local/share/Recompia/saves/slot1.sav", b"progress")
    server = FakeServer()
    ctx = sync.Context(rec, Settings(), server, DeviceRecord("uid-aaaaaaaa", 1, "deck"), engine="auto")

    importer.first_sync(ctx)

    assert server.versions and server.versions[-1]["source"] == rec.external_port


def test_a_record_made_before_ports_were_told_apart_is_registered_once_and_takes_the_servers_name(world):
    game = adopt(world)
    rec = manager.adopt_external_game(game, {"id": 61, "name": "Recompia", "fs_name": "Recompia"})
    manager._update(rec, external_registered=0, name="Recompia")  # what a record of an older version looks like
    asked = []

    class Server:
        def import_game(self, name, **kw):
            asked.append((name, kw))
            return {"id": kw["claim_id"], "name": "Pokemon Pokopia", "port": kw["port"]}

    changed = manager.register_pending_external(Server(), [game])
    again = manager.register_pending_external(Server(), [game])

    assert [r.game_id for r in changed] == [61] and again == []  # once
    assert asked == [("Recompia", {"port": "recomp:recompia", "title": "Pokemon Pokopia", "igdb_id": 4242, "claim_id": 61})]
    assert (load_library()[61].name, load_library()[61].external_registered) == ("Pokemon Pokopia", EXTERNAL_REGISTRATION)


def test_a_server_that_does_not_take_the_old_entry_over_leaves_the_record_for_the_next_time(world):
    game = adopt(world)
    rec = manager.adopt_external_game(game, {"id": 61, "name": "Recompia"})
    manager._update(rec, external_registered=0)

    class Older:  # does not know ports: gives the entry back as it was
        def import_game(self, name, **kw):
            return {"id": 61, "name": "Recompia"}

    class Off:
        def import_game(self, name, **kw):
            raise RuntimeError("out of reach")

    class Other:  # made another entry
        def import_game(self, name, **kw):
            return {"id": 99, "name": "Pokemon Pokopia", "port": kw["port"]}

    for server in (Older(), Off(), Other()):
        assert manager.register_pending_external(server, [game]) == []
    assert load_library()[61].external_registered == 0 and load_library()[61].name == "Recompia"


def test_a_game_no_longer_listed_by_its_launcher_is_not_registered(world):
    game = adopt(world)
    rec = manager.adopt_external_game(game, {"id": 61, "name": "Recompia"})
    manager._update(rec, external_registered=0)

    assert manager.register_pending_external(SimpleNamespace(), []) == []


def test_a_game_only_in_the_catalogs_second_list_is_named_by_it_too(world):
    folder = game_folder(world, name="longshot")
    write(world, {"longshot": record(folder, id="longshot", name="Longshot")}, [])
    catalog = json.loads((world.data / "cache" / "pc-catalog.json").read_text())
    catalog["apps_min"] = [{"apps": [{"id": "longshot", "name": "Longshot", "game": "The Legend of Zelda: Ocarina of Time", "cover": "https://example.test/l.jpg"}], "min": 1}]
    (world.data / "cache" / "pc-catalog.json").write_text(json.dumps(catalog))
    recomp._cache.clear()

    (game,) = recomp.installed(world.data)

    assert (game.name, game.port_name, game.cover) == ("The Legend of Zelda: Ocarina of Time", "Longshot", "https://example.test/l.jpg")


def menu_entry(world, program: Path, name="appimagekit_abc-RecompLauncher.desktop"):
    put(world.home / ".local/share/applications" / name, f"[Desktop Entry]\nName=RecompLauncher\nExec={program} %u\n".encode())


def test_the_game_is_started_by_asking_the_launcher_with_play_and_its_id(world):
    app = put(world.home / "Applications/RecompLauncher_0.90.0_amd64.AppImage", b"\x7fELF")
    menu_entry(world, app)
    write(world, {"recompia": record(game_folder(world))}, CATALOG)

    (game,) = recomp.installed(world.data)

    assert game.launch == [str(app), "--play", "recompia"]


def test_a_game_is_started_from_its_program_when_the_launchers_own_is_not_found(world, monkeypatch):
    monkeypatch.setattr(recomp.shutil, "which", lambda name: None)
    write(world, {"recompia": record(game_folder(world))}, CATALOG)

    (game,) = recomp.installed(world.data)

    assert game.launch == []


def test_a_record_keeps_the_launch_command_and_launch_command_uses_it_while_the_launcher_is_there(world):
    from mog_client import launcher

    app = put(world.home / "Applications/RecompLauncher.AppImage", b"\x7fELF")
    menu_entry(world, app)
    game = adopt(world)
    rec = manager.adopt_external_game(game, {"id": 61, "name": "Pokemon Pokopia"})

    assert rec.external_launch == [str(app), "--play", "recompia"]
    assert launcher.launch_command(rec) == ([str(app), "--play", "recompia"], {})  # not the game's own program, not through an engine
    app.unlink()
    with pytest.raises(RuntimeError, match="no executable"):
        launcher.launch_command(rec)  # the launcher is gone: the game's program is the way back (this one has none in the test)


def test_the_record_follows_the_launchers_program_when_it_moves(world):
    app = put(world.home / "Applications/RecompLauncher_1.AppImage", b"\x7fELF")
    menu_entry(world, app)
    game = adopt(world)
    manager.adopt_external_game(game, {"id": 61, "name": "Pokemon Pokopia"})
    moved = put(world.home / "Applications/RecompLauncher_2.AppImage", b"\x7fELF")
    menu_entry(world, moved)
    game = adopt(world)

    manager.follow_external([game])

    assert load_library()[61].external_launch == [str(moved), "--play", "recompia"]


def test_a_record_registered_when_the_server_matched_by_the_ports_own_name_is_registered_again(world):
    game = adopt(world)
    rec = manager.adopt_external_game(game, {"id": 61, "name": "Pokopia Recomp"})
    manager._update(rec, external_registered=1)  # what an older file holds as `true`
    asked = []

    class Server:
        def import_game(self, name, **kw):
            asked.append(kw["claim_id"])
            return {"id": 61, "name": "Pokemon Pokopia", "port": kw["port"]}

    assert [r.game_id for r in manager.register_pending_external(Server(), [game])] == [61]
    assert asked == [61] and load_library()[61].external_registered == EXTERNAL_REGISTRATION
    assert manager.register_pending_external(Server(), [game]) == []  # once


# --- the places with an `if`, the project's profile and the server's whitelist ---


def with_folders(world, folders, **extra):
    """A game whose own recomplauncher.json lists `folders.saves`."""
    folder = game_folder(world)
    (folder / "recomplauncher.json").write_text(json.dumps({"format": 1, "folders": {"saves": folders}}))
    write(world, {"recompia": record(folder, **extra)}, [])
    return folder


def stamp(path: Path, when: int) -> Path:
    os.utime(path, (when, when))
    return path


def test_of_the_places_that_exist_the_one_written_last_is_the_game_s_not_the_first(world):
    old = stamp(put(world.home / ".config/Longshot/saves/save/old.sav"), 1_000_000_000)
    new = stamp(put(world.home / ".local/share/longshot/save/new.sav"), 1_700_000_000)
    for p in (old, new):
        stamp(p.parent, p.stat().st_mtime)
    with_folders(world, [
        {"if": "{config}/Longshot/saves/save", "path": "{config}/Longshot/saves/save"},
        {"if": "{local}/longshot/save", "path": "{local}/longshot/save"},
        {"path": "{config}/Longshot/saves"},
    ])

    (game,) = recomp.installed(world.data)

    assert game.keys == ["xdg-data/longshot/save"]  # the first by the list is the older one


def test_a_place_that_is_not_there_is_not_chosen_and_the_fallback_is_taken_when_none_is(world):
    put(world.home / ".config/Longshot/saves/save/a.sav")
    with_folders(world, [
        {"if": "{local}/longshot/save", "path": "{local}/longshot/save"},
        {"if": "{config}/Longshot/saves/save", "path": "{config}/Longshot/saves/save"},
        {"path": "{config}/Longshot/saves"},
    ])
    assert recomp.installed(world.data)[0].keys == ["xdg-config/Longshot/saves/save"]

    (world.home / ".config/Longshot/saves/save/a.sav").unlink()
    (world.home / ".config/Longshot/saves/save").rmdir()
    assert recomp.installed(world.data)[0].keys == ["xdg-config/Longshot/saves"]  # none exists: the one with no `if`


def test_a_list_with_no_if_is_every_place_in_it(world):
    with_folders(world, [{"path": "{config}/A"}, {"path": "{local}/b"}])

    assert recomp.installed(world.data)[0].keys == ["xdg-config/A", "xdg-data/b"]


def test_a_folder_inside_another_one_in_the_list_is_not_taken_twice(world):
    with_folders(world, [{"path": "{config}/Longshot/saves"}, {"path": "{config}/Longshot/saves/save"}])

    assert recomp.installed(world.data)[0].keys == ["xdg-config/Longshot/saves"]


def test_a_game_the_catalog_has_no_launcher_for_is_read_from_the_profile_the_launcher_kept(world):
    folder = game_folder(world, name="longshot")
    write(world, {"longshot": record(folder, id="longshot", name="Longshot")}, [])
    catalog = json.loads((world.data / "cache" / "pc-catalog.json").read_text())
    catalog["apps_min"] = [{"apps": [{"id": "longshot", "name": "Longshot", "game": "Ocarina", "host": "forgejo", "repo": "git.example/Owner/Longshot"}]}]
    (world.data / "cache" / "pc-catalog.json").write_text(json.dumps(catalog))
    put(world.data / "cache" / "repo-profiles" / "forgejo_git.example__Owner__Longshot.json", json.dumps({"folders": {"saves": [{"path": "{config}/Longshot/saves"}]}}).encode())
    recomp._cache.clear()

    (game,) = recomp.installed(world.data)

    assert game.keys == ["xdg-config/Longshot/saves"]


def test_a_pattern_stays_one_in_what_goes_on_the_whitelist_and_is_its_files_in_what_is_taken(world):
    folder = game_folder(world)
    put(folder / "data/MemoryCard0.raw")
    put(folder / "data/MemoryCard1.raw")
    write(world, {"recompia": record(folder, save_place="{install}/data/MemoryCard*.raw")}, [])

    (game,) = recomp.installed(world.data)

    assert game.rules == ["game/data/MemoryCard*.raw"]
    assert game.keys == ["game/data/MemoryCard0.raw", "game/data/MemoryCard1.raw"]


class Rules:
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail

    def add_save_rules(self, game_id, kind, paths):
        if self.fail:
            raise RuntimeError(self.fail)
        self.sent.append((game_id, kind, list(paths)))
        return {"blacklist": [], "whitelist": list(paths)}


def test_the_places_a_launcher_names_go_on_the_servers_whitelist_once(world):
    game = adopt(world)
    manager.adopt_external_game(game, {"id": 61, "name": "Pokemon Pokopia"})
    server = Rules()

    changed = manager.send_external_whitelist(server, [game])
    again = manager.send_external_whitelist(server, [game])

    assert [r.game_id for r in changed] == [61] and again == []
    assert server.sent == [(61, "whitelist", game.keys)]
    assert load_library()[61].external_whitelisted == game.keys


def test_only_what_is_new_in_what_the_launcher_names_is_sent_later(world):
    game = adopt(world)
    manager.adopt_external_game(game, {"id": 61, "name": "Pokemon Pokopia"})
    server = Rules()
    manager.send_external_whitelist(server, [game])
    game.keys = [*game.keys, "xdg-data/Recompia/more"]
    game.rules = []

    manager.send_external_whitelist(server, [game])

    assert server.sent[-1] == (61, "whitelist", ["xdg-data/Recompia/more"])


def test_a_server_that_refuses_or_is_out_of_reach_leaves_the_places_to_send_next_time(world):
    game = adopt(world)
    manager.adopt_external_game(game, {"id": 61, "name": "Pokemon Pokopia"})

    assert manager.send_external_whitelist(Rules(fail="this MOG Server is too old for save rules: update it"), [game]) == []
    assert load_library()[61].external_whitelisted == []
    assert [r.game_id for r in manager.pending_external([game])] == [61]
    manager.send_external_whitelist(Rules(), [game])
    assert manager.pending_external([game]) == []
