"""Install, finish-setup and uninstall workflows used by the GUI."""

from __future__ import annotations

import errno
import os
import shlex
import shutil
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Callable

from mog_client import launchargs, logstore, steam, steaminput, webgame
from mog_client.api import Client, MogClient, safe_dirname
from mog_client.config import EXTERNAL_REGISTRATION, InstalledGame, Settings, load_library, load_settings, save_library
from mog_client.grouping import keyboard_only
from mog_client.installdirs import (
    default_root,
    copy_candidates,
    find_moved,
    folder_names,
    holds_game,
    ignore_folder,
    ignored_folders,
    looks_like,
    mog_names,
    present,
    prune_empty,
    rebase,
    reachable,
)
from mog_client.launcher import (
    PREFIX_DIR,
    create_desktop_entry,
    create_desktop_shortcut,
    desktop_file_path,
    entry_command,
    entries_dir,
    entry_stem,
    icon_path,
    launch_cmd_path,
    launch_script_path,
    pfx_dir,
    remove_entry_files,
    shortcut_lnk_path,
    steam_import_path,
    write_desktop_file,
    write_directory_file,
    write_launch_script,
)
from mog_client.external import ExternalGame, LAUNCHERS
from mog_client.saves import installed as ledger
from mog_client.saves.locations import GAME_KEY, SANDBOX_DIRS
from mog_client.saves.state import forget_game, load_state, save_install_manifest, save_state
from mog_client.scrape import fetch_artwork
from mog_client.transfer import RepairResult, download_all_files, poll_session, verify_and_repair

# What run_install's error starts with when the server cannot choose an installer: the window tells it apart from a
# failure and offers the list of installers instead of sending the person to the server.
NEEDS_PICK = "needs a manual installer pick"

Log = Callable[[str], None]

# The steps after the last byte is downloaded, as `run_install`'s `on_stage` names them.
STAGE_VERIFY = "verify"  # every file is read and its sha1 compared with the server's: minutes on a big game
STAGE_FINISH = "finish"  # the files are put in place and the folder is recorded


def describe_error(error: BaseException) -> str:
    """What to tell the person about a failure; a full disk gets words of its own, since everything after it fails too."""
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        where = f" ({error.filename})" if error.filename else ""
        return f"The disk is full{where}. Free some space and resume the install."
    return str(error)


def make_client(s: Settings) -> MogClient:
    return MogClient(Client(s.base, s.user, s.password))


_library_lock = threading.RLock()


def _update(rec: InstalledGame, **changes) -> None:
    with _library_lock:  # installs run on several threads, and read-modify-write must not interleave
        for k, v in changes.items():
            setattr(rec, k, v)
        lib = load_library()
        lib[rec.game_id] = rec
        save_library(lib)


def _rewrite_launch_script(rec: InstalledGame, preference: str) -> None:
    """The shortcuts run the launch script, which holds the option that keeps a browser game from opening the person's browser."""
    if sys.platform == "win32" or rec.native or rec.state != "installed" or not rec.executable or not present(rec):
        return
    try:
        write_launch_script(rec, preference)
    except (RuntimeError, OSError) as e:
        logstore.warning(f"Could not rewrite the launch script of {rec.name}: {e}")


def enable_web_game(rec: InstalledGame, found: webgame.WebGame, preference: str = "auto") -> None:
    """Make a game a browser game: MOG opens its page in a browser profile of its own, and the saves of the game are the storage
    folders of that profile (nothing else of the game's folder or prefix)."""
    _update(rec, **webgame.apply(rec, found))
    state = load_state(rec.game_id)
    state.includes = sorted({*(state.includes or []), *webgame.STORAGE_KEYS})
    save_state(rec.game_id, state)
    _rewrite_launch_script(rec, preference)


def disable_web_game(rec: InstalledGame, asked: bool = True, preference: str = "auto") -> None:
    """Back to a game that opens its own browser. Its profile and the saves already backed up are left as they are."""
    state = load_state(rec.game_id)
    if state.includes is not None:
        state.includes = [k for k in state.includes if k not in webgame.STORAGE_KEYS]
        save_state(rec.game_id, state)
    _update(rec, web_origin=None, web_no_open_arg=None, web_asked=asked, explicit_saves=bool(rec.external_id))
    _rewrite_launch_script(rec, preference)


ARCHIVE_SOURCE_KINDS = ("disc image", "archive")
QUEUE_RETRY_SECONDS = 15.0  # how often a start an older server refused (its places all taken) is asked again


def holds_nothing(client, game_id: int, session_id: int) -> bool:
    """Whether a finished session's file list has no file with content in it (an installer that stopped at its first
    file leaves an empty one). A list that cannot be read is given the benefit of the doubt."""
    try:
        files = client.list_files(game_id, session_id=session_id).get("files", [])
    except RuntimeError:
        return False
    return all(not e.get("size_bytes") for e in files)


def is_loose(files: list[dict]) -> bool:
    """Whether an install's files are not all inside one folder of their own: some are at the top, or there are
    several folders there."""
    return any("/" not in e["path"] for e in files) or len({e["path"].split("/", 1)[0] for e in files}) > 1


def from_install_dir(rec: InstalledGame, files: list[dict]) -> list[dict]:
    """The server's list of files with their paths from the install folder, which is how the manifest and the save scan name
    them. When the game's own folder sits inside it (`files_dir`), the list the server gives is from that folder."""
    if not rec.files_dir:
        return files
    try:
        prefix = Path(rec.files_dir).relative_to(rec.install_dir).as_posix()
    except ValueError:
        return files
    if prefix in ("", "."):
        return files
    return [{**e, "path": f"{prefix}/{e['path']}"} for e in files]


def tuck_into_folder(root: Path, files: list[dict], name: str) -> tuple[Path, list[dict]]:
    """Move what an install put straight into `root` into a folder of its own, so the game's files do not sit among MOG's
    (the prefix, the launch script, the entries). Returns that folder and the files with their paths from `root`."""
    tops = {e["path"].split("/", 1)[0] for e in files}
    folder = root / name
    if name in tops:  # a game folder of that very name is among the files
        folder = root / f"{name} (game)"
    folder.mkdir(exist_ok=True)
    for top in sorted(tops):
        if (root / top).exists() or (root / top).is_symlink():
            shutil.move(str(root / top), str(folder / top))
    return folder, [{**e, "path": f"{folder.name}/{e['path']}"} for e in files]


def run_install(
    client: MogClient,
    game: dict,
    settings: Settings,
    stop: threading.Event,
    log: Log,
    on_session: Callable[[dict], None],
    on_bytes: Callable[[int, int], None],
    installer: dict | None = None,
    root: Path | None = None,
    extract_only: bool | None = None,
    steps: list[dict] | None = None,
    on_space: Callable[[bool], None] | None = None,
    on_stage: Callable[[str, int, int], None] | None = None,
) -> InstalledGame:
    """Start-or-resume the server-side install and stream it to disk.

    `installer` is one of the server's candidates (path and kind) to run instead of
    the one it would pick itself. `root` is the install folder a new game goes into (the first one
    with room when not given); a game already begun stays where it is. `extract_only` unpacks the game's
    archive as it is into the install cache instead of running an installer from it, and is remembered
    for the game. `steps` is an ordered chain of installers ({"path", "source_path"}) to run in one session instead.

    Blocks until done, failed, stopped or the server needs a manual pick
    (raises RuntimeError with a message in the last two cases)."""
    gid = game["id"]
    lib = load_library()
    rec = lib.get(gid) or InstalledGame(
        game_id=gid, name=game["name"], install_dir=str((root or default_root(settings)) / safe_dirname(game["name"])),
        server_name=game.get("fs_name"),
    )
    _update(rec, state="installing", **({"extract_only": True} if extract_only else {}))
    out_dir = Path(rec.files_dir or rec.install_dir)

    existing = client.get_session(gid)
    session_id = existing.get("id") if existing and existing.get("state") == "done" else None
    if session_id is not None and holds_nothing(client, gid, session_id):
        log("the server's finished install has no file with content in it: running it again")
        session_id = None
    if session_id is None:
        archive = installer is not None and installer.get("kind") in ARCHIVE_SOURCE_KINDS
        while True:
            try:
                session = client.start_session(
                    gid,
                    None if archive or installer is None else installer["path"],
                    None,
                    None,
                    # A disc or archive named as the installer is the source to unpack; an installer picked inside one
                    # carries that source itself, with its own path inside it.
                    source_path=installer["path"] if archive else (installer or {}).get("source_path"),
                    extract_only=True if rec.extract_only else extract_only,  # None leaves it to the server
                    steps=steps,
                )
                break
            except RuntimeError as e:
                # An older server refuses a start while its places are taken, where a newer one queues it: wait and ask again.
                if "429" not in str(e) and "Too many concurrent installs" not in str(e):
                    raise
                on_session({"state": "queued"})
                log("the server is running as many installs as it can: waiting for a place")
                if stop.wait(QUEUE_RETRY_SECONDS):
                    return rec  # cancelled while waiting: not a failure
        session_id = session.get("id")
        if session.get("state") == "queued":
            on_session(session)  # the window shows it waiting at once, not at the first poll
        if session.get("state") == "awaiting_installer":
            raise RuntimeError(f"{NEEDS_PICK}, open {client.c.base}{session.get('vnc_url') or ''}")
    _update(rec, session_id=session_id)

    server_done = threading.Event()
    server_final: dict = {}

    def watch_server() -> None:
        final = poll_session(
            client, gid, timeout=24 * 3600, session_id=session_id, log=log, warn=log, on_session=on_session, stop_event=stop
        )
        server_final.update(final or {})
        if server_final.get("state") == "done":
            server_done.set()
        else:
            # failed, needs a manual pick or paused: nothing more will arrive.
            stop.set()

    watcher = threading.Thread(target=watch_server, daemon=True)
    watcher.start()
    before = ledger.begin(gid, Path(rec.install_dir))  # what was there before this install, to tell it from what it adds
    # The download, not the server's installer, decides when we're finished.
    _, finished = download_all_files(
        client, gid, out_dir, stop, session_id, log=log, warn=log, on_bytes=on_bytes, server_done=server_done,
        on_space=on_space,
    )
    watcher.join(timeout=10)
    if not finished:
        state = server_final.get("state")
        if state == "awaiting_installer":
            raise RuntimeError(f"{NEEDS_PICK}, open {client.c.base}{server_final.get('vnc_url') or ''}")
        if state == "failed":
            raise RuntimeError(f"install failed: {server_final.get('error')}")
        return rec  # paused or cancelled: not a failure, the buttons already say so
    listed: list[dict] = []
    stage = on_stage or (lambda *_: None)  # what the person is told after the download: the bar is not at its end yet
    stage(STAGE_VERIFY, 0, 0)
    checked = verify_and_repair(
        client, gid, out_dir, session_id=session_id, log=log, warn=log, on_manifest=listed.extend,
        on_bytes=lambda done, total: stage(STAGE_VERIFY, done, total), stop=stop,
    )
    if checked.stopped:
        return rec  # paused or cancelled while checking: it stays "installing", and the next start checks again
    stage(STAGE_FINISH, 0, 0)
    if listed and rec.files_dir is None and rec.executable is None and is_loose(listed):
        folder, listed = tuck_into_folder(out_dir, listed, safe_dirname(rec.name))
        log(f"the game came without a folder of its own: its files are in {folder.name}/")
        _update(rec, files_dir=str(folder))
    elif listed:
        listed = from_install_dir(rec, listed)  # a game already in its own folder: the list is from that folder
    if listed:
        save_install_manifest(gid, listed)
    ledger.finish(gid, Path(rec.install_dir), before)  # whatever the server's list missed, the folder itself shows
    _update(rec, state="awaiting_executable")
    return rec


def finish_setup(
    rec: InstalledGame,
    game_meta: dict,
    executable: str,
    steam_users: list[Path],
    desktop: bool = True,
    launcher: str = "auto",
    client: MogClient | None = None,
    on_desktop: bool = False,
) -> bool:
    """Record the chosen executable and bring the game's entries in line with it. The entries run
    the game through its launch script on their own; MOG is not involved when they start.

    Existing entries are edited, never deleted and recreated: a recreated Steam shortcut would
    get a new id and show up as a new game. Only an entry the user no longer wants is removed,
    and one is created only when there was none. Returns True when a Steam shortcut changed or
    was added (Steam sees that after a restart)."""
    rec.executable = executable
    command = entry_command(rec, launcher)
    art = fetch_artwork(game_meta, client)

    # The folder's icon is kept when the server has none now, so a failed download never wipes it.
    picture = art.get("icon") or art.get("portrait")
    if picture:
        icon_path(rec).parent.mkdir(parents=True, exist_ok=True)
        icon_path(rec).write_bytes(picture)
    write_directory_file(rec)

    icon = icon_path(rec) if icon_path(rec).exists() else None
    desktop_path = None
    if desktop:
        desktop_path = create_desktop_entry(rec, icon, launcher)
    elif on_desktop and sys.platform != "win32":  # the desktop's copy is made from the entry file, with no menu link
        write_desktop_file(desktop_file_path(rec), rec, command, icon)
    elif on_desktop:
        create_desktop_entry(rec, icon, launcher)
    if not desktop:  # the menu link goes; the entry file next to the games stays while the desktop's copy needs it
        unwanted = [rec.desktop_entry] if on_desktop else [rec.desktop_entry, desktop_file_path(rec), shortcut_lnk_path(rec)]
        for stale in unwanted:
            if stale:
                Path(stale).unlink(missing_ok=True)

    shortcut = create_desktop_shortcut(rec) if on_desktop else None
    if shortcut is None and rec.desktop_shortcut:
        Path(rec.desktop_shortcut).unlink(missing_ok=True)

    kept, steam_changed, pending = _sync_steam_entries(rec, steam_users, command, art)
    prefix = None if sys.platform == "win32" or rec.native else str(pfx_dir(rec))  # a native game has no prefix
    _update(
        rec,
        executable=executable,
        prefix=prefix,
        state="installed",
        desktop_entry=desktop_path,
        desktop_shortcut=shortcut,
        steam_entries=kept,
        steam_users=[str(d) for d in steam_users],
        steam_pending=pending,
    )
    apply_keyboard_profile(rec, game_meta)
    return steam_changed


def apply_keyboard_profile(rec: InstalledGame, game_meta: dict) -> bool:
    """For a game the server says has no gamepad support, give its Steam shortcuts the Steam Deck's "Keyboard (WASD) and Mouse"
    controller template, so the Deck does not map a pad to a game that cannot use one. A game that already has a choice there is
    left alone (see `steaminput`). Nothing is done while Settings > Gamepad support is off. Returns True when a file of Steam's was written."""
    if not keyboard_only(game_meta) or not load_settings().controller_support:
        return False
    wrote = False
    for entry in rec.steam_entries:
        user_dir = Path(entry["shortcuts_path"]).parent.parent
        try:
            if steaminput.set_template(user_dir, rec.name):
                logstore.info(f"{rec.name} has no gamepad support: Steam Input uses Keyboard and Mouse for it ({user_dir.name})")
                wrote = True
        except OSError as e:
            logstore.warning(f"Could not set the controller template of {rec.name} in Steam: {e}")
    return wrote


def apply_keyboard_profiles(games: dict[int, dict]) -> list[str]:
    """`apply_keyboard_profile` for every installed game with a Steam shortcut, from the server's list (`games`, by id), for a game
    whose gamepad support was learned after its shortcut was made. Returns the names of the games that got the template."""
    done = []
    for rec in load_library().values():
        if rec.state == "installed" and rec.steam_entries and rec.game_id in games and apply_keyboard_profile(rec, games[rec.game_id]):
            done.append(rec.name)
    return done


def _sync_steam_entries(
    rec: InstalledGame, steam_users: list[Path], command: list[str], art: dict
) -> tuple[list[dict], bool, bool]:
    """Bring the game's Steam shortcuts in line, one in each account wanted: (entries to keep, whether one changed,
    whether it has to be looked at again).

    With Steam running, the account signed in to it gets its shortcut through Steam itself (as SteamOS's "Add to
    Steam" does), which shows at once and which Steam keeps. The others are written to their file, which Steam is
    said to undo when it quits, so `pending` asks for the next start with Steam closed to check them."""
    running = steam.steam_running()
    active = steam.active_account() if running else None
    wanted_files = {str(steam.shortcuts_path(d)): d for d in steam_users}
    start_dir, options = str(Path(rec.executable).parent), shlex.join(command[1:])
    kept: list[dict] = []
    changed = wrote_file = False
    for entry in rec.steam_entries:
        if entry["shortcuts_path"] not in wanted_files:
            steam.remove_shortcut(entry)  # the user no longer wanted it there
            continue
        outcome = steam.update_shortcut(entry, command[0], start_dir, options, name=rec.name, artwork=art)
        if outcome is None:  # deleted from Steam by hand: put it back
            continue
        kept.append(entry)
        changed |= outcome
        wrote_file |= bool(outcome)
    have = {e["shortcuts_path"] for e in kept}
    for path, user_dir in wanted_files.items():
        if path in have:
            continue
        entry = _add_through_steam(rec, user_dir, command, art) if running and user_dir.name == active else None
        if entry is None:
            entry = steam.add_shortcut(user_dir, rec.name, command[0], start_dir, options, artwork=art)
            wrote_file = True
        kept.append(entry)
        changed = True
    return kept, changed, wrote_file and running


def _add_through_steam(rec: InstalledGame, user_dir: Path, command: list[str], art: dict) -> dict | None:
    """Have the running Steam add the game for its signed-in account, then give the entry its artwork. None when Steam
    did not take it (it is then written to the file instead)."""
    desktop = steam_import_path(rec)
    try:
        write_desktop_file(desktop, rec, command)
    except OSError as e:
        logstore.warning(f"Could not write {desktop} for Steam: {e}")
        return None
    if not steam.add_through_steam(desktop):
        logstore.warning(f"Steam did not take {rec.name} through its add-a-game request: writing its shortcuts file instead")
        return None
    entry = steam.wait_for_shortcut(user_dir, rec.name)
    if entry is None:
        logstore.warning(f"{rec.name} did not show in Steam's shortcuts: writing its shortcuts file instead")
        return None
    entry["artwork"] = steam.write_artwork(user_dir, entry["appid"], art)
    logstore.info(f"{rec.name} was added to Steam ({user_dir.name}) through Steam itself")
    return entry


def regenerate_entries(
    rec: InstalledGame, game_meta: dict, preference: str = "auto", client: MogClient | None = None
) -> bool:
    """Rebuild the launch script, the desktop entry and the Steam shortcut (with fresh artwork)
    from the game's current settings. The Steam shortcut is edited in place; returns True when
    it changed and needs a Steam restart to show."""
    steam_users = [Path(d) for d in rec.steam_users]
    if not steam_users:  # an entry made before the accounts were recorded
        steam_users = [Path(e["shortcuts_path"]).parent.parent for e in rec.steam_entries]
    return finish_setup(
        rec, game_meta, rec.executable, steam_users, desktop=bool(rec.desktop_entry), launcher=preference, client=client,
        on_desktop=bool(rec.desktop_shortcut),
    )


def refresh_metadata(rec: InstalledGame, client: MogClient, preference: str = "auto") -> tuple[dict, bool]:
    """Fetch the game's metadata and artwork choice from the server again and rebuild what depends on
    them (icons, entries, the folder's icon), editing the Steam shortcut in place. Returns the fresh
    metadata and whether the Steam shortcut changed (Steam sees that after a restart)."""
    game = client.get_game(rec.game_id)
    return game, regenerate_entries(rec, game, preference, client)


def set_launcher(rec: InstalledGame, engine: str, preference: str = "auto") -> bool:
    """Switch the game to another launch engine, updating its entries in place: the launch
    script is rewritten, the desktop entry keeps its file, and a Steam shortcut is edited (never
    deleted and recreated, so its artwork and play time stay). Returns True when a Steam
    shortcut had to change, which Steam only notices after a restart."""
    previous = rec.launcher
    rec.launcher = engine
    try:
        command = entry_command(rec, preference)
    except RuntimeError:
        rec.launcher = previous
        raise
    if rec.desktop_entry:
        icon = Path(rec.install_dir) / ".mog-icon"
        create_desktop_entry(rec, icon if icon.exists() else None, preference)
        if rec.desktop_shortcut:
            create_desktop_shortcut(rec)
    steam_changed = False
    for entry in rec.steam_entries:
        steam_changed |= bool(
            steam.update_shortcut(entry, command[0], str(Path(rec.executable).parent), shlex.join(command[1:]))
        )
    _update(rec, launcher=engine, steam_pending=rec.steam_pending or (steam_changed and steam.steam_running()))
    return steam_changed


def set_proton(rec: InstalledGame, name: str | None, preference: str = "auto") -> None:
    """Make the game run under another Proton build (None: the engine's own). The desktop entry and the Steam shortcut run
    the launch script, so rewriting that is all it takes."""
    previous = rec.proton
    rec.proton = name
    try:
        if sys.platform != "win32":
            write_launch_script(rec, preference)
    except (RuntimeError, OSError):
        rec.proton = previous
        raise
    _update(rec, proton=name)


def set_launch_args(rec: InstalledGame, tags: list[str], preference: str = "auto", agreed: bool = False) -> None:
    """Start the game with other arguments (tags, see launchargs.py) after its executable. They are kept at once (a start from
    here uses them) and the launch script is rewritten, which the desktop entry and the Steam shortcut run (on Windows the
    entries are edited, as `refresh_launch_files` does); a script that cannot be rewritten now is left for the next start.
    `agreed` says the server holds the same. The library is read again first: `rec` can be an older copy of the record."""
    tags = launchargs.as_tags(tags)
    changes: dict = {"launch_args": tags}
    if agreed:
        changes["launch_args_synced"] = list(tags)
    for k, v in changes.items():
        setattr(rec, k, v)
    fresh = load_library().get(rec.game_id)
    _update(fresh if fresh is not None else rec, **changes)
    try:
        if sys.platform == "win32":
            set_launcher(rec, rec.launcher, preference)
        elif rec.state == "installed" and rec.executable and present(rec):
            write_launch_script(rec, preference)
    except (RuntimeError, OSError) as e:
        logstore.warning(f"Could not rewrite the launch script of {rec.name} for its new launch arguments: {e}")


def set_launch_args_agreed(rec: InstalledGame, tags: list[str]) -> None:
    """The server holds these tags too: the next merge starts from them."""
    rec.launch_args_synced = list(tags)
    fresh = load_library().get(rec.game_id)
    _update(fresh if fresh is not None else rec, launch_args_synced=list(tags))


def set_wine(rec: InstalledGame, name: str | None, preference: str = "auto") -> None:
    """Make the game run under another Wine build (None: the system's), as `set_proton` does for Proton."""
    previous = rec.wine
    rec.wine = name
    try:
        if sys.platform != "win32":
            write_launch_script(rec, preference)
    except (RuntimeError, OSError):
        rec.wine = previous
        raise
    _update(rec, wine=name)


def refresh_launch_files(settings: Settings) -> None:
    """Write every installed game's launch script (a batch file on Windows) and entries again, so they
    hold what this version knows. Run once after an update. On Linux the entries already run the script, so
    only it is rewritten; on Windows they pointed at the exe, so they and the Steam shortcuts are edited in place."""
    for rec in load_library().values():
        if not (rec.state == "installed" and rec.executable and present(rec)):
            continue
        try:
            if sys.platform == "win32":
                set_launcher(rec, rec.launcher, settings.launcher)
            else:
                write_launch_script(rec, settings.launcher)
        except (RuntimeError, OSError) as e:
            logstore.warning(f"Could not rewrite the launch files of {rec.name}: {e}")


def relocate_moved(settings: Settings) -> list[str]:
    """Find again the games whose folder is not where it was recorded but is in an install folder now (the games folder was
    moved, or the install folder changed): the record and the save sync's prefix follow it, and the launch script, the entries
    and the folder icon are written again, as they hold the old path. A copy of the game kept in another install folder takes
    the place of a folder that is gone. A game whose folder is there keeps its list of copies up to date (`refresh_copies`).
    Local only, so it also works offline. Returns the names of the games that were found again."""
    found = []
    roots = settings.install_roots
    for rec in load_library().values():
        if rec.imported or rec.state not in ("installed", "awaiting_executable"):
            continue  # a game added from outside MOG is where its owner put it: it is not looked for in the install folders
        if present(rec):
            refresh_copies(rec, roots)
            continue
        new = next((Path(c) for c in rec.copies if looks_like(rec, Path(c))), None) or find_moved(rec, roots)
        if new is None:
            continue
        point_to(rec, new, settings.launcher)
        refresh_copies(rec, roots)
        found.append(rec.name)
    return found


def refresh_copies(rec: InstalledGame, roots: list[Path]) -> None:
    """Bring the record's list of copies in line with the install folders: the folders that hold the game besides the one in use.
    A folder another game has, or the user took out of MOG, is not a copy."""
    taken = {Path(r.install_dir) for r in load_library().values() if r.game_id != rec.game_id}
    taken |= {Path(c) for r in load_library().values() if r.game_id != rec.game_id for c in r.copies}
    ignored = ignored_folders()
    copies = [str(c) for c in copy_candidates(rec, [Path(r) for r in roots]) if c not in taken and c not in ignored]
    if copies != rec.copies:
        _update(rec, copies=copies)
        if copies:
            logstore.info(f"{rec.name} has {len(copies) + 1} copies: {', '.join([rec.install_dir, *copies])}")


def copy_view(rec: InstalledGame, folder: str | Path) -> InstalledGame:
    """The record as it would be with `folder` as its install folder: what a copy is when it is the one an action is about."""
    old, new = rec.install_dir, str(folder)
    return replace(
        rec,
        install_dir=new,
        copies=[],
        **{k: rebase(getattr(rec, k), old, new) for k in ("files_dir", "executable", "prefix")},
    )


def use_copy(rec: InstalledGame, folder: str | Path, preference: str = "auto") -> None:
    """Make `folder`, one of the game's copies, the one in use: the record, the entries and the Steam shortcut point to it, and
    the folder in use until now becomes a copy."""
    old = rec.install_dir
    if Path(folder) == Path(old):
        return
    point_to(rec, Path(folder), preference)
    _update(rec, copies=[c for c in dict.fromkeys([*rec.copies, old]) if Path(c) != Path(folder)])


def adopt_found_folders(games: list[dict], settings: Settings, busy: frozenset[int] | set[int] = frozenset()) -> list[str]:
    """Take into the library the games that are in an install folder but have no record here (installed by an earlier MOG, or
    by hand): a folder named like the game on the server, with the game in it. A game whose record lost its folder takes the
    one it was renamed to. Nothing is asked: the games wait for their executable, as after an install. Local, apart from the
    list the caller has. Returns the names."""
    library = load_library()
    taken = {Path(r.install_dir) for r in library.values()}
    ignored = ignored_folders()
    roots = [Path(r) for r in settings.install_roots if reachable(Path(r))]
    claims: dict[Path, list[dict]] = {}
    for game in games:
        rec = library.get(game["id"])
        if game["id"] in busy or (rec and (rec.imported or rec.state not in ("installed", "awaiting_executable") or present(rec))):
            continue
        for folder in (root / name for root in roots for name in folder_names(game)):
            if folder in taken or folder in ignored or not folder.is_dir() or (rec and not looks_like(rec, folder)) or not holds_game(folder, game["name"]):
                continue
            claims.setdefault(folder, []).append(game)
            break
    found = []
    for folder, claimants in claims.items():
        if len(claimants) > 1:  # two games for one folder: not for MOG to choose
            logstore.warning(f"{folder} could be {' or '.join(g['name'] for g in claimants)}: left alone")
            continue
        claim_folder(claimants[0], folder, settings.launcher)
        found.append(claimants[0]["name"])
    return found


def found_game(folder: Path, games: list[dict], roots: list[Path]) -> dict | None:
    """The game of the server this folder already is for MOG, when it is one that MOG had made or could have: it sits right in an
    install folder or has MOG's icon in it, is named as a game's folder is, and has no folder of its own here (no record, or one
    whose folder is gone). None for anything else, which is a game from outside MOG."""
    if not (any(Path(r) == folder.parent for r in roots) or (folder / ".mog-icon").is_file()):
        return None
    library = load_library()
    for game in games:
        rec = library.get(game["id"])
        if rec and (rec.imported or present(rec)):
            continue
        if folder.name in folder_names(game) and holds_game(folder, game["name"]) and not (rec and not looks_like(rec, folder)):
            return game
    return None


def point_to(rec: InstalledGame, new: Path, preference: str = "auto") -> None:
    """The game's files are in `new` now (found there, or the user said so): the record and the save sync's prefix follow, and
    what was written with the old path is written again."""
    old = rec.install_dir
    moved = {k: rebase(getattr(rec, k), old, str(new)) for k in ("install_dir", "files_dir", "executable", "prefix")}
    if rec.state == "installed" and moved["executable"] and not Path(moved["executable"]).is_file():
        # The program was deleted or replaced on the way: the folder is the game's, the executable is chosen again (the entries
        # are edited then, not made anew).
        moved |= {"executable": None, "state": "awaiting_executable"}
        logstore.info(f"{rec.name}: {rec.executable} is not in {new}, its executable is to be chosen again")
    _update(rec, **moved)
    state = load_state(rec.game_id)
    if state.prefix and rebase(state.prefix, old, str(new)) != state.prefix:
        state.prefix = rebase(state.prefix, old, str(new))
        save_state(rec.game_id, state)
    logstore.info(f"{rec.name} was found again in {new} (it was in {old})")
    _rewrite_entries(rec, preference)


def claim_folder(game: dict, folder: Path, preference: str = "auto") -> InstalledGame:
    """The game's files are in `folder` (found in an install folder, the game having been renamed on the server or come from another
    disk or machine). A game with no record here gets one, waiting for its executable; one with a record is pointed to the folder,
    and takes the server's name for the game, which is what keeps `identity.reconcile` from setting it aside."""
    name, server_name = game["name"], game.get("fs_name") or game["name"]
    rec = load_library().get(game["id"])
    if rec is None:
        rec = InstalledGame(game_id=game["id"], name=name, install_dir=str(folder), state="awaiting_executable", server_name=server_name)
        _update(rec)
        logstore.info(f"{name} was taken from {folder}")
        return rec
    old_stem = replace(rec, install_dir=str(folder))  # its files as they were named, in the new place
    _update(rec, name=name, server_name=server_name)
    point_to(rec, folder, preference)
    if entry_stem(old_stem) != entry_stem(rec):  # a new name writes new files: the ones of the old name are left over
        for stale in (launch_script_path(old_stem), launch_cmd_path(old_stem), desktop_file_path(old_stem), shortcut_lnk_path(old_stem)):
            stale.unlink(missing_ok=True)
    return rec


def _rewrite_entries(rec: InstalledGame, preference: str) -> None:
    """The launch script, desktop entry, desktop copy, Steam shortcut and folder icon of a game whose folder moved."""
    if rec.state != "installed" or not rec.executable:
        return
    try:
        set_launcher(rec, rec.launcher, preference)  # edits what exists, writes the launch script
        write_directory_file(rec)
        if rec.desktop_shortcut and not rec.desktop_entry and sys.platform != "win32":  # the copy on the desktop alone
            icon = icon_path(rec)
            write_desktop_file(desktop_file_path(rec), rec, entry_command(rec, preference), icon if icon.exists() else None)
            create_desktop_shortcut(rec)
    except (RuntimeError, OSError) as e:
        logstore.warning(f"Could not write the launch files of {rec.name} again after its folder moved: {e}")


def settle_steam_shortcuts(client: MogClient, preference: str = "auto") -> list[str]:
    """With Steam closed, check the shortcuts written while it ran are still there, and write again those it undid.
    Returns the names of the games whose shortcut had to be written again."""
    if steam.steam_running():
        return []
    done = []
    for rec in load_library().values():
        if not (rec.steam_pending and rec.state == "installed" and rec.executable and present(rec)):
            continue
        if rec.steam_entries and all(steam.has_shortcut(e) for e in rec.steam_entries):
            _update(rec, steam_pending=False)
            continue
        try:
            refresh_metadata(rec, client, preference)
        except (RuntimeError, OSError) as e:
            logstore.warning(f"Could not update the Steam shortcut of {rec.name}: {e}")
            continue
        if not load_library()[rec.game_id].steam_pending:
            done.append(rec.name)
    return done


def apply_steam_accounts(accounts: list[Path], client: MogClient, preference: str = "auto") -> list[str]:
    """Make every installed game's Steam shortcuts match the accounts wanted, now. Returns the names of the games
    that changed."""
    wanted = [str(d) for d in accounts]
    wanted_files = {str(steam.shortcuts_path(d)) for d in accounts}
    done = []
    for rec in load_library().values():
        if not (rec.state == "installed" and rec.executable and present(rec)):
            continue
        if wanted_files == {e["shortcuts_path"] for e in rec.steam_entries}:
            continue
        _update(rec, steam_users=wanted)
        try:
            refresh_metadata(rec, client, preference)
        except (RuntimeError, OSError) as e:
            logstore.warning(f"Could not update the Steam shortcut of {rec.name}: {e}")
            continue
        done.append(rec.name)
    return done


def remove_entries(rec: InstalledGame) -> None:
    remove_entry_files(rec)
    for entry in rec.steam_entries:
        steam.remove_shortcut(entry)
    rec.desktop_entry = None
    rec.desktop_shortcut = None
    rec.steam_entries = []


def _rmtree(path: str) -> bool:
    """Remove a file or a tree, retrying read-only entries. Returns True when it is gone."""

    def make_writable(func, p, _exc):
        Path(p).chmod(0o700)
        func(p)

    target = Path(path)
    if target.is_symlink() or target.is_file():
        target.unlink(missing_ok=True)
    elif target.exists():
        shutil.rmtree(path, onerror=make_writable)
    return not target.exists() and not target.is_symlink()


def holds_install(client, game_id: int) -> bool:
    """Whether the server still holds the game's finished install (its cache), which a check of the files is made against."""
    session = client.get_session(game_id)
    return bool(session) and session.get("state") == "done"


def regenerate_cache(rec: InstalledGame, client, stop: threading.Event, log: Log, on_session: Callable[[dict], None] = lambda _s: None) -> bool:
    """Have the server make the game's install again, so that there is a cache to check the files against: it runs the
    installers saved for the game (or picks one, as for a first install) and nothing is downloaded. True when it is done, False
    when `stop` ended the wait; RuntimeError when it failed or needs a manual installer pick."""
    gid = rec.game_id
    while True:
        try:
            session = client.start_session(gid, None, None, None, extract_only=True if rec.extract_only else None)
            break
        except RuntimeError as e:  # an older server refuses a start while its places are taken, where a newer one queues it
            if "429" not in str(e) and "Too many concurrent installs" not in str(e):
                raise
            on_session({"state": "queued"})
            log("the server is running as many installs as it can: waiting for a place")
            if stop.wait(QUEUE_RETRY_SECONDS):
                return False
    final = session
    if session.get("state") != "awaiting_installer":
        final = poll_session(
            client, gid, timeout=24 * 3600, session_id=session.get("id"), log=log, warn=log, on_session=on_session, stop_event=stop
        )
    if stop.is_set():
        return False
    state = (final or {}).get("state")
    if state == "awaiting_installer":
        raise RuntimeError(f"{NEEDS_PICK}, open {client.c.base}{(final or {}).get('vnc_url') or ''}")
    if state != "done":
        raise RuntimeError(f"the server could not make the install again: {(final or {}).get('error') or state or 'no answer'}")
    return True


def repair(
    rec: InstalledGame,
    client,
    stop: threading.Event,
    log: Callable[[str], None],
    on_progress: Callable[[int, int], None] | None = None,
) -> RepairResult:
    """Compare every file the server installed with its own hash and fetch again what is wrong or missing. Needs the
    server to still hold the install (its cache); raises RuntimeError when it does not."""
    session = client.get_session(rec.game_id)
    if not session or session.get("state") != "done":
        raise RuntimeError("the server no longer holds this install, so there is nothing to check the files against")
    tracked = load_state(rec.game_id).tracked  # what the save sync backs up: the game wrote it, so it is never put back
    prefix = from_install_dir(rec, [{"path": ""}])[0]["path"]

    def is_save(path: str) -> bool:
        return f"{GAME_KEY}/{prefix}{path}" in tracked

    result = verify_and_repair(
        client, rec.game_id, Path(rec.files_dir or rec.install_dir), session_id=session.get("id"), log=log, warn=log,
        fetch_missing=True, on_progress=on_progress, stop=stop, keep=is_save,
        on_manifest=lambda files: save_install_manifest(rec.game_id, from_install_dir(rec, files)),
    )
    if not result.listed:
        raise RuntimeError("the server could not list the files of this install")
    return result


def _delete_files(rec: InstalledGame, delete_prefix: bool) -> tuple[list[str], Path]:
    """Delete the game's files in the folder `rec` says (the prefix stays unless `delete_prefix`). Returns the paths that could
    not be deleted and the game's folder."""
    install = Path(rec.install_dir)
    keep = pfx_dir(rec)
    keeping = not delete_prefix and rec.prefix is not None and Path(rec.prefix) == keep and keep.is_dir()
    paths = [str(c) for c in install.iterdir() if c != keep] if keeping and install.is_dir() else [rec.install_dir]
    if delete_prefix and rec.prefix and not Path(rec.prefix).is_relative_to(install):
        paths.append(rec.prefix)
    leftovers = []
    for path in paths:
        try:
            if not _rmtree(path):
                leftovers.append(path)
        except OSError:
            leftovers.append(path)
    return leftovers, install


def uninstall(rec: InstalledGame, delete_prefix: bool = False) -> list[str]:
    """Remove the game files and shortcuts, returning the paths that could not be deleted. Every copy of the game goes with it
    (`uninstall_copy` removes one).

    The prefix lives in the game's folder and may hold save files, so it is only deleted when the
    caller got the user's consent; without it everything else in the folder goes and `pfx` stays."""
    if rec.imported:  # its folder and prefix are not MOG's to delete
        remove_import(rec)
        return []
    remove_entries(rec)
    leftovers, install = _delete_files(rec, delete_prefix)
    others = []
    for folder in rec.copies:
        left, other = _delete_files(copy_view(rec, folder), delete_prefix)
        leftovers += left
        others.append(other)
    if not leftovers:
        with _library_lock:  # a read-modify-write on another thread must not write the record back after this
            lib = load_library()
            lib.pop(rec.game_id, None)
            save_library(lib)
        forget_game(rec.game_id)
        for folder in [install, *others]:
            prune_empty(folder, load_settings().install_roots)  # a prefix kept with nothing in it, or a folder left empty
    return leftovers


def uninstall_copy(rec: InstalledGame, folder: str | Path, delete_prefix: bool = False, preference: str = "auto") -> list[str]:
    """Remove one copy of a game that has several, returning the paths that could not be deleted. The record, the entries and the
    saves stay: when the copy in use is the one that goes, another copy takes its place first (the entries point to it)."""
    folder = Path(folder)
    if folder != Path(rec.install_dir) and str(folder) not in rec.copies:
        return []
    if folder == Path(rec.install_dir):
        if not rec.copies:
            return uninstall(rec, delete_prefix)
        use_copy(rec, rec.copies[0], preference)
    view = copy_view(rec, folder)
    # A prefix kept outside the folders is shared by the copies: it goes only with the game itself.
    own_prefix = bool(view.prefix) and Path(view.prefix).is_relative_to(folder)
    leftovers, install = _delete_files(view, delete_prefix and own_prefix)
    if not leftovers:
        _update(rec, copies=[c for c in rec.copies if Path(c) != folder])
        prune_empty(install, load_settings().install_roots)
    return leftovers


def import_game(
    game: dict,
    folder: Path,
    target: str,
    prefix: Path | None = None,
    new_prefix: bool = False,
    executable: str | None = None,
    sandbox: str | None = None,
) -> InstalledGame:
    """Record a game that is already on this machine, outside MOG, so its saves are synced. `game` is the server's entry
    (an existing game, or the one `MogClient.import_game` made); `folder` stays where it is and so does `prefix`.
    `new_prefix` says the prefix is made for this game alone. Nothing is written into the folder."""
    if game["id"] in load_library():
        raise RuntimeError(f"{game['name']} is already in this library")
    rec = InstalledGame(
        game_id=game["id"],
        name=game["name"],
        install_dir=str(folder),
        state="installed",
        server_name=game.get("fs_name") or game["name"],
        executable=executable,
        prefix=str(prefix) if prefix else None,
        imported=True,
        target=target,
        prefix_dedicated=new_prefix,
        sandbox=sandbox,
    )
    _update(rec)
    logstore.info(f"{rec.name} was added from {folder} to keep its saves in sync")
    return rec


def record_of_external(launcher: str, external_id: str) -> InstalledGame | None:
    """The record a game of an external launcher got when it was first started from here, or None while it is only listed."""
    return next((r for r in load_library().values() if r.external_launcher == launcher and r.external_id == external_id), None)


def register_external_game(client, game: ExternalGame, claim: int | None = None) -> dict:
    """The server's entry for a game of an external launcher (made the first time): its own entry named by the port and found again
    by the launcher's id, called by the game's own name and a version of that game's title. `claim` is the entry this computer
    already had for it, made before ports were told apart: the server takes that one over (its saves stay) and matches it again as
    the real game."""
    return client.import_game(game.port_label, port=game.port_key, title=game.name, igdb_id=game.igdb_id, claim_id=claim)


WHITELIST_CHUNK = 100


def pending_external(games: list[ExternalGame]) -> list[InstalledGame]:
    """The records of games their launcher lists that have still to be registered with the server, or whose save places are not all on
    its whitelist yet."""
    by_id = {(g.launcher, g.id): g for g in games}
    out = []
    for rec in load_library().values():
        game = by_id.get((rec.external_launcher or "", rec.external_id or ""))
        if game is not None and (
            rec.external_registered < EXTERNAL_REGISTRATION or any(k not in rec.external_whitelisted for k in [*game.rules, *game.keys])
        ):
            out.append(rec)
    return out


def send_external_whitelist(client, games: list[ExternalGame]) -> list[InstalledGame]:
    """Put the save places each launcher names for its games on the server's whitelist of the game, as the launcher names them (a
    pattern stays one), so the server and the other computers know them and a backup never leaves them out as a cache or a log. Only
    what is new since last time is sent. Returns the records that changed; a place the server refuses, or a server out of reach, is
    left for the next time."""
    by_id = {(g.launcher, g.id): g for g in games}
    changed = []
    for rec in list(load_library().values()):
        game = by_id.get((rec.external_launcher or "", rec.external_id or ""))
        if game is None:
            continue
        wanted = list(dict.fromkeys([*(game.rules or game.keys), *game.keys]))
        fresh = [k for k in wanted if k not in rec.external_whitelisted]
        if not fresh:
            continue
        try:
            for i in range(0, len(fresh), WHITELIST_CHUNK):
                client.add_save_rules(rec.game_id, "whitelist", fresh[i : i + WHITELIST_CHUNK])
        except RuntimeError as e:
            logstore.warning(f"Could not put the saves of {rec.name} on the whitelist of MOG Server: {e}")
            continue
        _update(rec, external_whitelisted=[*rec.external_whitelisted, *fresh])
        logstore.info(f"{rec.name}: {len(fresh)} save place{'' if len(fresh) == 1 else 's'} of {game.launcher} put on the server's whitelist")
        changed.append(rec)
    return changed


def register_pending_external(client, games: list[ExternalGame]) -> list[InstalledGame]:
    """The records made before ports were told apart (`external_registered` off) whose game its launcher still lists: each is
    registered, so its server entry is the port of the real game, and takes the name the server gives it. Returns the records that
    changed; one the server could not take (it is off, or too old) is left for the next time."""
    by_id = {(g.launcher, g.id): g for g in games}
    changed = []
    for rec in list(load_library().values()):
        game = by_id.get((rec.external_launcher or "", rec.external_id or ""))
        if game is None or rec.external_registered >= EXTERNAL_REGISTRATION:
            continue
        try:
            entry = register_external_game(client, game, claim=rec.game_id)
        except RuntimeError as e:
            logstore.warning(f"Could not register {rec.name} with MOG Server as {game.name}: {e}")
            continue
        if entry.get("id") != rec.game_id or entry.get("port") != game.port_key:
            # The server made another entry (the old one was not its to take) or does not know ports yet (an older one): the record
            # stays as it is, to try again later.
            logstore.warning(f"MOG Server did not take over the entry of {rec.name}: it is not changed here")
            continue
        _update(rec, name=entry.get("name") or rec.name, external_port=game.port, external_registered=EXTERNAL_REGISTRATION)
        changed.append(rec)
    return changed


def adopt_external_game(game: ExternalGame, entry: dict, steam_users: list[Path] | None = None, launcher: str = "auto") -> InstalledGame:
    """Give a game an external launcher (Quiver, RecompLauncher...) installed a record here, the first time it is started from MOG.
    `entry` is the server's entry for it (`register_external_game`). It is an imported game whose folder stays the launcher's, so
    MOG never moves or deletes it, and whose saves are only the places `game.keys` names: the launcher rewrites the folder on every
    update. The prefix, when there is one, is the launcher's own."""
    rec = import_game(entry, game.folder, game.target, game.prefix, executable=str(game.executable) if game.executable else None)
    prefix = game.prefix
    if game.target == "windows" and prefix is None and sys.platform != "win32":
        # A launcher that runs a Windows program with the user's own command and keeps no prefix for it (Quiver 3.x): MOG makes one
        # in its own data folder, never in the launcher's.
        prefix = entries_dir(rec) / PREFIX_DIR
    _update(
        rec, external_id=game.id, external_launcher=game.launcher, external_port=game.port, external_registered=EXTERNAL_REGISTRATION,
        external_launch=game.launch or None, explicit_saves=True, prefix=str(prefix) if prefix else None,
    )
    importer_remember(rec, game.keys, prefix)
    if game.executable:
        meta = {**entry, "cover_path": entry.get("cover_path") or game.cover or None}  # the launcher's own art when the server has none
        finish_setup(rec, meta, str(game.executable), steam_users or [], True, launcher)
    return rec


def importer_remember(rec: InstalledGame, keys: list[str], prefix: Path | None) -> None:
    from mog_client.saves import importer  # the importer reaches into the sync, which reaches back here

    importer.remember(rec, keys, prefix)


def follow_external(games: list[ExternalGame]) -> list[InstalledGame]:
    """A launcher moved or updated its games: the records follow (the folder, the program, the prefix, the version the saves are
    labelled with). A game a launcher no longer has keeps its record, as a folder that is not connected; nothing is removed.
    Returns the records that changed."""
    by_id = {(g.launcher, g.id): g for g in games}
    changed = []
    for rec in list(load_library().values()):
        game = by_id.get((rec.external_launcher or "", rec.external_id or ""))
        if game is None:
            continue
        wanted = {"install_dir": str(game.folder), "external_port": game.port, "external_launch": game.launch or None}
        if game.executable and str(game.executable) != rec.executable:
            wanted["executable"] = str(game.executable)
        if game.prefix and str(game.prefix) != rec.prefix:
            wanted["prefix"] = str(game.prefix)
        if any(getattr(rec, k) != v for k, v in wanted.items()):
            _update(rec, **wanted)
            changed.append(rec)
    return changed


def set_sandbox(rec: InstalledGame, sandbox: str | None) -> None:
    """The Flatpak app a game runs in (its saves are below `~/.var/app/<id>/`), or None for the real home. Found by the saves'
    folders being chosen, so it is on; Linux Options can switch it off (`set_sandbox_enabled`)."""
    if rec.sandbox != sandbox or (sandbox and not rec.sandbox_enabled):
        _update(rec, sandbox=sandbox, sandbox_enabled=True)


def adopt_sandbox(rec: InstalledGame, sandbox: str, keys: list[str], preference: str = "auto") -> None:
    """Tie a game to the Flatpak app it was found saving in: its `xdg-*` folders are taken from the app's, `keys` being the ones found
    there. The folders the game's saves were taken from in the real home are replaced; the others (`game/...`) stay."""
    state = load_state(rec.game_id)
    kept = [k for k in state.includes or [] if k.partition("/")[0] not in SANDBOX_DIRS]
    state.includes = sorted({*kept, *keys})
    save_state(rec.game_id, state)
    _update(rec, sandbox=sandbox, sandbox_enabled=True)
    _rewrite_entries(rec, preference)


def set_sandbox_enabled(rec: InstalledGame, enabled: bool, preference: str = "auto") -> None:
    """Switch the game's Flatpak sandbox on or off: where its `xdg-*` saves are looked for and the folders it is started with. The
    launch script, desktop entry and Steam shortcut are written again, since they carry the folders."""
    if rec.sandbox_enabled == enabled:
        return
    _update(rec, sandbox_enabled=enabled)
    _rewrite_entries(rec, preference)


def set_xdg_local(rec: InstalledGame, enabled: bool, preference: str = "auto") -> None:
    """Switch the game's own XDG folders on or off: `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME` below `xdg/` in its folder
    (where its `xdg-*` saves are looked for, too) or the real ones. Nothing is moved or deleted either way. The launch script,
    desktop entry and Steam shortcut are written again, since they carry the folders."""
    if rec.xdg_local == enabled:
        return
    _update(rec, xdg_local=enabled)
    _rewrite_entries(rec, preference)


def set_prefix(rec: InstalledGame, dest: Path, move: bool = False, preference: str = "auto") -> None:
    """Make `dest` the game's prefix. With `move` the prefix it has now is moved there first (never one other programs use, never
    onto a folder with something in it, never into itself); without, the game is only pointed at `dest`, which is another prefix
    or an empty place for the launcher to make one. The launch script, entries and Steam shortcut are written again."""
    dest, old = Path(dest), pfx_dir(rec)
    if dest == old:
        return
    if move and old.is_dir():
        if rec.imported:
            raise MoveError("a prefix from outside MOG is moved only by Move into MOG")
        if rec.prefix_shared:
            raise MoveError("other programs use this prefix, so it is not moved")
        if dest.is_relative_to(old):
            raise MoveError(f"{dest} is inside the prefix it would be moved from")
        if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
            raise MoveError(f"{dest} is already there with something in it")
        _move_tree(old, dest)
    _update(rec, prefix=str(dest), prefix_custom=dest != Path(rec.install_dir) / PREFIX_DIR)
    logstore.info(f"{rec.name}: the prefix is {dest} now ({'moved from' if move else 'it was'} {old})")
    _rewrite_entries(rec, preference)


def remove_import(rec: InstalledGame) -> None:
    """Take a game added from outside MOG out of MOG: its launch files, shortcuts and what is remembered about its saves go.
    Its folder and prefix are never touched, and the server keeps its entry and saves."""
    remove_entries(rec)
    shutil.rmtree(entries_dir(rec), ignore_errors=True)
    if any(Path(r) == Path(rec.install_dir).parent for r in load_settings().install_roots):
        ignore_folder(Path(rec.install_dir))  # in an install folder: it is not taken for a MOG game the next time
    with _library_lock:
        lib = load_library()
        lib.pop(rec.game_id, None)
        save_library(lib)
    forget_game(rec.game_id)


class MoveError(RuntimeError):
    pass


def _tree_stats(path: Path) -> tuple[int, int]:
    """(files, bytes) under a path, symbolic links counted as the links they are."""
    files = size = 0
    for dirpath, _dirs, names in os.walk(path, followlinks=False):
        for name in names:
            files += 1
            try:
                size += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return files, size


def _move_tree(src: Path, dst: Path) -> None:
    """Move a folder. On the same disk it is a rename; across disks it is copied (links kept as links), checked against the
    original by file count and size, and only then deleted. Raises MoveError and leaves `src` whole when it cannot."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise MoveError(f"could not move {src} to {dst}: {e}") from e
    try:
        shutil.copytree(src, dst, symlinks=True)
        if _tree_stats(src) != _tree_stats(dst):
            raise MoveError(f"the copy of {src} in {dst} is not the same as the original: nothing was deleted")
    except (OSError, shutil.Error) as e:
        shutil.rmtree(dst, ignore_errors=True)
        raise MoveError(f"could not copy {src} to {dst}: {e}") from e
    except MoveError:
        shutil.rmtree(dst, ignore_errors=True)
        raise
    if not _rmtree(str(src)):
        raise MoveError(f"{dst} is complete, but {src} could not be deleted: remove it by hand")


def move_target(rec: InstalledGame, settings: Settings) -> Path:
    """Where `move_into_mog` would put the game: its name, in the first install folder with room."""
    return default_root(settings) / safe_dirname(rec.name)


def tuck_game_into_folder(rec: InstalledGame) -> Path | None:
    """Put the game's own files, loose in its install folder among MOG's (the prefix, the launch files, the icon), into a
    folder named for the game, as an install does (`tuck_into_folder`), and let the record follow (`files_dir`, the executable,
    a prefix that was among them). Does nothing when the record has such a folder or the files are all in one folder already.
    Returns the folder, or None when nothing was moved."""
    root = Path(rec.install_dir)
    if rec.files_dir or not root.is_dir():
        return None
    mine = mog_names(rec.name)
    tops = sorted(p.name for p in root.iterdir() if p.name not in mine)
    if not tops or (len(tops) == 1 and (root / tops[0]).is_dir() and not (root / tops[0]).is_symlink()):
        return None
    folder, _ = tuck_into_folder(root, [{"path": t} for t in tops], safe_dirname(rec.name))

    def follow(path: str | None) -> str | None:
        """Where a path that was in the install folder is now."""
        if not path:
            return path
        try:
            relative = Path(path).relative_to(root)
        except ValueError:
            return path
        return str(folder / relative) if relative.parts and relative.parts[0] in tops else path

    _update(rec, files_dir=str(folder), executable=follow(rec.executable), prefix=follow(rec.prefix))
    return folder


def move_target_is_free(rec: InstalledGame, dest: Path) -> bool:
    """True when `dest` holds no game: it is not there, or it is empty, or all it has is the prefix this game already keeps
    there (what an earlier, half-done move leaves behind). A folder with anything else in it is somebody's."""
    if not dest.exists() and not dest.is_symlink():
        return True
    if dest.is_symlink() or not dest.is_dir():
        return False
    names = [p.name for p in dest.iterdir()]
    return not names or (names == [PREFIX_DIR] and bool(rec.prefix) and Path(rec.prefix) == dest / PREFIX_DIR)


def move_into_mog(
    rec: InstalledGame, settings: Settings, move_prefix: bool = True, preference: str = "auto", link_back: bool = False
) -> list[str]:
    """Move a game added from outside MOG, and its prefix, into the install folder, and make it an ordinary MOG game. This
    deletes them from where they were. The prefix goes to `<game>/pfx`; one that sits inside the game's folder goes with it;
    with `move_prefix` False an outside one stays where it is. With `link_back` a symbolic link is left where the folder (and
    the prefix, when it came from outside) was, so what started the game from there still finds it. Returns notes for the person (what could not be done).
    Raises MoveError, with the record as it was, when the game's folder cannot be moved."""
    if not rec.imported:
        raise MoveError(f"{rec.name} is already a MOG game")
    if rec.external_id:
        name = LAUNCHERS[rec.external_launcher].name if rec.external_launcher in LAUNCHERS else "its launcher"
        raise MoveError(f"{rec.name} is kept up to date by {name}, so its folder stays where {name} put it")
    old_dir = Path(rec.install_dir)
    dest = move_target(rec, settings)
    was = {"dir": str(old_dir), "prefix": rec.prefix, "prefix_dedicated": rec.prefix_dedicated, "prefix_shared": rec.prefix_shared}
    if not old_dir.is_dir():
        raise MoveError(f"{old_dir} is not there")
    if not move_target_is_free(rec, dest):
        raise MoveError(f"{dest} already exists and has other things in it: nothing was moved")
    if dest == old_dir or old_dir in dest.parents or dest in old_dir.parents:
        raise MoveError(f"{dest} and {old_dir} are inside each other: nothing was moved")
    old_prefix = Path(rec.prefix) if rec.prefix else None
    inside = old_prefix is not None and old_prefix.is_relative_to(old_dir)
    in_place = old_prefix is not None and old_prefix == dest / PREFIX_DIR  # the prefix is already where it would go
    shared = bool(old_prefix) and not inside and not in_place and not rec.prefix_dedicated
    notes: list[str] = []
    prefix_left_at: Path | None = None  # where an outside prefix was, once it has been moved

    aside: Path | None = None
    if in_place and os.path.lexists(dest / PREFIX_DIR):
        if os.path.lexists(old_dir / PREFIX_DIR):
            raise MoveError(f"{old_dir} has a {PREFIX_DIR} folder of its own, and so has {dest}: nothing was moved")
        aside = dest.with_name(f".{dest.name}.mog-prefix")  # same folder, so a rename; the game's folder takes dest's place
        if os.path.lexists(aside):
            raise MoveError(f"{aside} is in the way: remove it by hand, then try again")
    try:
        if aside is not None:
            os.rename(dest / PREFIX_DIR, aside)
        if dest.is_dir():
            dest.rmdir()  # only an empty folder is here to be replaced
    except OSError as e:
        if aside is not None and os.path.lexists(aside) and not os.path.lexists(dest / PREFIX_DIR):
            os.rename(aside, dest / PREFIX_DIR)
        raise MoveError(f"could not clear {dest}: {e}") from e

    def put_the_prefix_back() -> None:
        if aside is not None:
            dest.mkdir(parents=True, exist_ok=True)
            os.rename(aside, dest / PREFIX_DIR)

    try:
        _move_tree(old_dir, dest)  # a failure here leaves everything as it was
    except MoveError:
        put_the_prefix_back()
        raise
    if aside is not None:
        try:
            os.rename(aside, dest / PREFIX_DIR)
        except OSError as e:
            notes.append(f"The prefix is in {aside}, not in {dest / PREFIX_DIR}: {e}")
    old_prefix_text = rec.prefix
    old_entries = entries_dir(rec)
    # From here the folder is in its new place: the record follows it at once, so a failure later cannot lose the game.
    changes = {k: rebase(getattr(rec, k), str(old_dir), str(dest)) for k in ("install_dir", "files_dir", "executable", "prefix")}
    _update(rec, **changes)
    try:
        if tuck_game_into_folder(rec) is not None:  # the game's files do not sit among MOG's, as in any MOG game
            changes["executable"], changes["prefix"] = rec.executable, rec.prefix
    except OSError as e:
        notes.append(f"The game's files could not be put in a folder of their own, they are in {dest}: {e}")
    if old_prefix is not None and not inside and not in_place and move_prefix:
        new_prefix = dest / PREFIX_DIR
        try:
            if new_prefix.exists():
                raise MoveError(f"{new_prefix} already exists")
            _move_tree(old_prefix, new_prefix)
            changes["prefix"] = str(new_prefix)
            prefix_left_at = old_prefix
        except MoveError as e:
            notes.append(f"The prefix stays where it was: {e}")
    state = load_state(rec.game_id)
    if state.prefix:
        state.prefix = changes["prefix"] if state.prefix == old_prefix_text else rebase(state.prefix, str(old_dir), str(dest))
        save_state(rec.game_id, state)
    still_outside = bool(changes["prefix"]) and not Path(changes["prefix"]).is_relative_to(dest)
    # A prefix other programs use stays "shared" even in the game's folder: only the folders the user confirmed are its saves.
    _update(
        rec, prefix=changes["prefix"], imported=False, prefix_dedicated=False, prefix_shared=shared and not still_outside,
        moved_from=was,
    )
    if (old_icon := old_entries / ".mog-icon").is_file():
        shutil.copy2(old_icon, icon_path(rec))  # an ordinary MOG game keeps its icon in its folder
    _rewrite_entries(rec, preference)
    shutil.rmtree(old_entries, ignore_errors=True)
    if link_back:
        # What was in the old folder is the game's own files: that is what the link points to, not the folder MOG keeps its files in.
        for was, now in ((old_dir, Path(rec.files_dir) if rec.files_dir else dest), (prefix_left_at, Path(changes["prefix"]) if changes["prefix"] else None)):
            if was is not None and now is not None:
                try:
                    os.symlink(now, was, target_is_directory=True)
                except OSError as e:
                    notes.append(f"Could not leave a link in {was}: {e}")
    logstore.info(f"{rec.name} was moved from {old_dir} into {dest}")
    return notes


def _make_room_for(target: Path, inside: Path) -> str | None:
    """Clear `target` for what comes back to it: a link left there by the move (it must lead into `inside`) is taken away, an
    empty folder is replaced, anything else is refused. Returns where a link led, to make it again if the move fails."""
    if target.is_symlink():
        if not Path(os.path.realpath(target)).is_relative_to(Path(os.path.realpath(inside))):
            raise MoveError(f"{target} is a link to somewhere else: nothing was moved")
        led_to = os.readlink(target)
        target.unlink()
        return led_to
    if target.exists():
        if not target.is_dir() or any(target.iterdir()):
            raise MoveError(f"{target} already exists and has other things in it: nothing was moved")
        target.rmdir()
    return None


def _link_again(target: Path, led_to: str | None) -> None:
    if led_to is not None and not os.path.lexists(target):
        try:
            os.symlink(led_to, target, target_is_directory=True)
        except OSError:
            pass


def _move_entry(src: Path, dst: Path) -> None:
    """Move a file, a link or a folder (`_move_tree` for a folder)."""
    if src.is_dir() and not src.is_symlink():
        _move_tree(src, dst)
        return
    try:
        shutil.move(str(src), str(dst))
    except (OSError, shutil.Error) as e:
        raise MoveError(f"could not move {src} to {dst}: {e}") from e


def put_back(rec: InstalledGame, preference: str = "auto") -> list[str]:
    """The other way of `move_into_mog`: the game's folder goes back to where it was, and its prefix too when it was moved, and
    the game is one added from outside MOG again (its launch files in MOG's data folder, its folder and prefix not MOG's to
    delete). A link left in the old place is taken away first. Returns notes for the person (what could not be done).
    Raises MoveError, with the game as it was, when its folder cannot be moved back."""
    was = rec.moved_from
    if rec.imported or not was or not was.get("dir"):
        raise MoveError(f"{rec.name} was not moved into MOG from here: there is no place to put it back to")
    old_dir, here = Path(was["dir"]), Path(rec.install_dir)
    if not here.is_dir():
        raise MoveError(f"{here} is not there")
    if old_dir == here or old_dir in here.parents or here in old_dir.parents:
        raise MoveError(f"{old_dir} and {here} are inside each other: nothing was moved")
    game = Path(rec.files_dir) if rec.files_dir else None
    mine = mog_names(rec.name)
    tops = [] if game else sorted(p for p in here.iterdir() if p.name not in mine)
    if game is not None and not game.is_dir():
        raise MoveError(f"{game} is not there")
    notes: list[str] = []
    prefix_before = rec.prefix

    led_to = _make_room_for(old_dir, here)
    done: list[Path] = []
    try:
        if game is not None:
            _move_tree(game, old_dir)
        else:
            old_dir.mkdir(parents=True)
            for top in tops:
                _move_entry(top, old_dir / top.name)
                done.append(top)
    except (MoveError, OSError) as e:
        for top in reversed(done):  # what went over comes back: the game stays whole where it is
            try:
                _move_entry(old_dir / top.name, top)
            except MoveError:
                pass
        if game is None:
            try:
                old_dir.rmdir()
            except OSError:
                pass
        _link_again(old_dir, led_to)
        raise e if isinstance(e, MoveError) else MoveError(f"could not move {here} to {old_dir}: {e}") from e

    launch_files = [here / n for n in mine if n != PREFIX_DIR]
    base = game if game is not None else here
    # The folder is in its old place: the record follows it at once, so a failure later cannot lose the game.
    _update(
        rec, install_dir=str(old_dir), files_dir=None, executable=rebase(rec.executable, str(base), str(old_dir)),
        prefix=rebase(rec.prefix, str(game), str(old_dir)) if game is not None else rec.prefix,
        imported=True, prefix_dedicated=bool(was.get("prefix_dedicated")), prefix_shared=bool(was.get("prefix_shared")),
        moved_from=None,
    )
    original = was.get("prefix")
    if original and rec.prefix != original and rec.prefix and os.path.lexists(rec.prefix):
        target, current = Path(original), Path(rec.prefix)
        try:
            prefix_led_to = _make_room_for(target, here)
            try:
                _move_tree(current, target)
            except MoveError:
                _link_again(target, prefix_led_to)
                raise
            _update(rec, prefix=str(target))
        except MoveError as e:
            notes.append(f"The prefix stays in {current}: {e}")
    elif original and not (rec.prefix and os.path.lexists(rec.prefix)):
        _update(rec, prefix=original)  # it was never made, or is gone: the record says where it was
    elif rec.prefix and not original:
        notes.append(f"The prefix {rec.prefix} was made after the move: it stays there, the game keeps using it.")
    state = load_state(rec.game_id)
    if state.prefix and rec.prefix:
        state.prefix = rec.prefix if state.prefix == prefix_before else rebase(state.prefix, str(base), str(old_dir))
        save_state(rec.game_id, state)
    elif state.prefix:
        state.prefix = rebase(state.prefix, str(base), str(old_dir))
        save_state(rec.game_id, state)

    old_icon = here / ".mog-icon"
    if old_icon.is_file():
        entries_dir(rec).mkdir(parents=True, exist_ok=True)
        shutil.copy2(old_icon, icon_path(rec))  # an imported game keeps its icon in MOG's data folder
    _rewrite_entries(rec, preference)
    for path in launch_files:
        if path.is_file() or path.is_symlink():
            try:
                path.unlink()
            except OSError as e:
                notes.append(f"Could not delete {path}: {e}")
    empty_prefix = here / PREFIX_DIR
    if empty_prefix.is_dir() and not empty_prefix.is_symlink() and not any(empty_prefix.iterdir()) and rec.prefix != str(empty_prefix):
        empty_prefix.rmdir()  # made for a prefix that stayed outside: nothing is in it
    try:
        here.rmdir()
    except OSError:
        if here.exists() and not (rec.prefix and Path(rec.prefix).is_relative_to(here)):
            notes.append(f"{here} was not deleted: there is still something in it.")
    logstore.info(f"{rec.name} was put back from {here} into {old_dir}")
    return notes
