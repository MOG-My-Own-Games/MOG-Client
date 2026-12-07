"""Settings and the local record of installed games (JSON files, stdlib only)."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from mog_client import launchargs


def _xdg(env: str, fallback: str, win_env: str = "APPDATA") -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get(win_env, Path.home())) / "mog-client"
    return Path(os.environ.get(env) or Path.home() / fallback) / "mog-client"


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share", "LOCALAPPDATA")


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, data, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2))
        if private:
            tmp.chmod(0o600)
        tmp.replace(path)
    except OSError:
        tmp.unlink(missing_ok=True)  # a half-written copy would only take the room the disk has left
        raise


def default_install_root() -> Path:
    return data_dir() / "games"


@dataclass
class Settings:
    base: str = ""
    user: str = ""
    password: str = ""
    # Where games are installed, in order of priority: the first that is connected and has room wins.
    # Empty means the default folder inside the client's data directory.
    install_dirs: list[str] = field(default_factory=list)
    # "auto", "faugus", "umu", "wine" (Linux) or "native" (Windows)
    launcher: str = "auto"
    # Look for a newer release at startup (only in builds that can self-update).
    check_updates: bool = True
    # Show the gamepad support the server knows for a game, and give a game with none the Steam Deck's keyboard and mouse template
    # in its Steam shortcut (see steaminput.py).
    controller_support: bool = True
    # The library page's left-hand sidebar (toggled with L2).
    show_sidebar: bool = True
    # Sidebar sections the user folded ("installs", "libraries", "sorts").
    collapsed_sections: list[str] = field(default_factory=list)
    # How the library is ordered (see ordering.py): last played first, installed first, then this order.
    sort_last_played: bool = False
    sort_installed_first: bool = True
    sort_order: str = "newest"
    # Games the server holds an install cache for first (after the installed ones), and the two filters.
    # The library chosen in the sidebar (None is every game), kept for the next visit and the next start.
    library_filter: int | None = None
    sort_cached_first: bool = False
    filter_saves: bool = False
    filter_mods: bool = False
    # The launchers found on this machine, in order of preference, and the MOG version that looked.
    launchers: list[str] = field(default_factory=list)
    launchers_scanned_for: str = ""
    # Short sounds when moving through the menus and when a game starts.
    sounds: bool = True
    # Look over the saves of every game when the client starts (only with sync_saves on).
    sync_on_start: bool = True
    # Back up each game's save files to the server (a game can opt out: InstalledGame.save_sync).
    sync_saves: bool = True
    # Send this device's log to the server when saves are backed up (see logsend.py); off unless the user asks.
    upload_logs: bool = False
    # Show a small "Syncing saves" window when a game that was started outside MOG ends.
    sync_window: bool = True
    # The MOG version that last wrote the games' launch scripts (they hold the client's whereabouts).
    scripts_written_for: str = ""
    # MOG Client as a shortcut of its own in Steam (see selfsteam.py): the record of each entry (one per Steam account), the
    # version the user was last asked about it for, and a request left by an earlier version.
    steam_clients: list[dict] = field(default_factory=list)
    steam_client_pending: str = ""  # only what an earlier version left: a request to add it once Steam was closed
    steam_client_verify: bool = False  # added while Steam ran: check at the next start with it closed that it is still there
    steam_asked_for: str = ""
    # The Steam accounts (their userdata folder names) MOG and its games go into. None is every account found; an empty list
    # turns the integration off. `steam_decided` is whether the user has been asked, here or at the first install.
    steam_accounts: list[str] | None = None
    steam_decided: bool = False
    # Offline by choice, as in Steam: MOG Server is not asked for anything, and nothing looks for a way back online.
    offline_forced: bool = False
    # The version whose changelog was shown (see changelog.py): after an update it is opened once.
    changelog_seen: str = ""
    # The first-start guide has been through (or the client was set up before there was one).
    first_run_done: bool = False
    # The games of an external launcher (Quiver, RecompLauncher: see external/) are listed in one library, External Launchers (`external.LIBRARY_NAME`). Settings are by launcher key.
    # Each has `library` (whether it is on), `asked` (the user was asked once; a "no" is kept: the library is then added only from the
    # Settings) and `dir` (its data folder when the user picked it, a portable install). Read and changed by the methods below.
    external: dict[str, dict] = field(default_factory=dict)

    def external_library(self, key: str) -> bool:
        return bool(self.external.get(key, {}).get("library"))

    def external_asked(self, key: str) -> bool:
        return bool(self.external.get(key, {}).get("asked"))

    def external_dir(self, key: str) -> str:
        return str(self.external.get(key, {}).get("dir") or "")

    def set_external(self, key: str, **fields) -> None:
        self.external[key] = {**self.external.get(key, {}), **fields}

    @property
    def install_roots(self) -> list[Path]:
        return [Path(d) for d in self.install_dirs] or [default_install_root()]

    @property
    def configured(self) -> bool:
        return bool(self.base and self.user and self.password)


def settings_path() -> Path:
    return config_dir() / "config.json"


def load_settings() -> Settings:
    raw = _read_json(settings_path(), {})
    known = Settings.__dataclass_fields__
    if raw.get("games_dir") and not raw.get("install_dirs"):  # the single folder of older versions
        raw["install_dirs"] = [raw["games_dir"]]
    if raw.get("steam_client") and not raw.get("steam_clients"):  # the single entry of older versions
        raw["steam_clients"] = [raw["steam_client"]]
        if raw.get("steam_accounts") is None:
            raw["steam_accounts"] = [Path(raw["steam_client"]["shortcuts_path"]).parent.parent.name]
            raw["steam_decided"] = True
    if raw.get("steam_never_ask") and raw.get("steam_accounts") is None:
        raw["steam_accounts"], raw["steam_decided"] = [], True
    if any(k in raw for k in ("quiver_library", "quiver_asked", "quiver_dir")):  # Quiver's own fields, before there were more launchers
        quiver = {"library": raw.get("quiver_library"), "asked": raw.get("quiver_asked"), "dir": raw.get("quiver_dir")}
        raw["external"] = {"quiver": {k: v for k, v in quiver.items() if v}, **(raw.get("external") or {})}
    return Settings(**{k: v for k, v in raw.items() if k in known})


def save_settings(s: Settings) -> None:
    _write_json(settings_path(), asdict(s), private=True)


def is_native_executable(path: str | Path | None) -> bool:
    """Whether an executable is a Linux program (a script, as GOG's Linux games start with one) that runs as it is,
    not a Windows .exe that needs Proton or Wine."""
    if not path:
        return False
    if str(path).lower().endswith(".sh"):
        return True
    if str(path).lower().endswith(".desktop"):  # an entry runs the Linux program its Exec line names (launcher.desktop_argv)
        return sys.platform != "win32"
    return sys.platform != "win32" and _is_elf(str(path))


def _is_elf(path: str) -> bool:
    """A program of the game's own that Linux runs (itch.io's `Game.x86_64`), not a .exe: told by its first bytes."""
    if path.lower().endswith((".exe", ".lnk", ".bat", ".cmd")):
        return False
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"\x7fELF"
    except OSError:
        return False


EXTERNAL_REGISTRATION = 2
LOCAL_XDG_DIR = "xdg"  # the folder inside a game's own folder that holds its `config`, `data` and `.local/state` (xdg_local)
LOCAL_XDG = "@xdg:"  # what `InstalledGame.in_sandbox` starts with for a game that has them: the rest is the folder that holds them


@dataclass
class InstalledGame:
    game_id: int
    name: str
    install_dir: str
    # Other folders in the install folders that hold the same game (it was copied): `install_dir` is the copy in use, and Play
    # and Uninstall ask which when there are more (see manager.refresh_copies).
    copies: list[str] = field(default_factory=list)
    # "installing" | "awaiting_executable" | "installed"
    state: str = "installing"
    session_id: int | None = None
    executable: str | None = None
    prefix: str | None = None
    desktop_entry: str | None = None
    # The server's folder name for the game when this record was made: what tells it is still the same game.
    server_name: str | None = None
    # The copy of the entry on the user's desktop folder, when asked for.
    desktop_shortcut: str | None = None
    # {"shortcuts_path": str, "appid": int, "artwork": [str]} for each Steam entry created
    steam_entries: list[dict] = field(default_factory=list)
    # The folder the game's own files are in when they were put in a folder of their own inside `install_dir` (they came
    # without one); None when they are in `install_dir` itself.
    files_dir: str | None = None
    # This game's launch engine; "auto" follows the launcher chosen in Settings.
    launcher: str = "auto"
    # Arguments given to the game's executable, as tags (see launchargs.py); every launch and shortcut passes them on.
    launch_args: list[str] = field(default_factory=list)
    # The tags as they last were the same here and on the server (None: never). What differs from them was changed here and
    # not sent yet, and the server's list is merged with ours from them; see launchsettings._sync_args.
    launch_args_synced: list[str] | None = None
    # None follows Settings.sync_saves; True or False overrides it for this game.
    save_sync: bool | None = None
    # The Proton build this game runs under, by name (None: the engine's own). Kept on the server too, see launchsettings.py.
    proton: str | None = None
    # The Wine build this game runs under when its engine is Wine, by name (None: the system's wine). Local to this device.
    wine: str | None = None
    # The winetricks verbs installed in this game's prefix (see winetricks.py); a reinstall starts with none.
    winetricks: list[str] = field(default_factory=list)
    # Entries winetricks could not apply: a start does not try them again (that would show winetricks' window every time) until
    # the list is changed or Done is pressed in the Winetricks page.
    winetricks_failed: list[str] = field(default_factory=list)
    # A digest of the winecfg settings last put into this game's prefix from the server, so they are not applied twice.
    winecfg_applied: str | None = None
    # Whether the server has held launch settings for this game that this device sent or took: when it later holds none, they
    # were deleted there, and the game goes back to the launcher's own (a game that never had any keeps what it has).
    launch_synced: bool = False
    # Chosen when the install began: the game's archive is extracted as it is (it holds a game that needs no
    # installer), so a restarted session does the same.
    extract_only: bool = False
    # The Steam user folders this game has a shortcut in (or should have, while one waits for Steam to close).
    steam_users: list[str] = field(default_factory=list)
    # A change to the shortcut waited for Steam to be closed: it rewrites its shortcuts file when it quits.
    steam_pending: bool = False
    # A game MOG did not install: the user added a folder that was already on this machine to keep its saves in sync (see
    # saves/importer.py). Its folder and prefix stay where they are, MOG's launch files live in the data folder, and removing
    # it from MOG never deletes either.
    imported: bool = False
    # A game that was an imported one and was moved into MOG (manager.move_into_mog): where it was, so "Put it back" can return
    # it. {"dir": its folder, "prefix": its prefix (None: it had none), "prefix_dedicated": bool, "prefix_shared": bool}.
    moved_from: dict | None = None
    # What an imported game is made for: "windows" (a Wine prefix on Linux and macOS, the real profile on Windows) or "linux" or "macos".
    target: str | None = None
    # The prefix was made for this game alone (New Prefix), so everything in it is the game's.
    prefix_dedicated: bool = False
    # The prefix is shared with other programs even though it sits in the game's folder (it was moved there): only the folders
    # the user confirmed are the game's saves.
    prefix_shared: bool = False
    # The prefix of a game MOG installed was moved or pointed elsewhere (Linux Options > Move prefix): `prefix` says where, not the
    # `pfx` folder of the game's folder.
    prefix_custom: bool = False
    # A native game that runs in a Flatpak app (itch's, say) keeps its `xdg-*` saves below `~/.var/app/<id>/`: the app's id.
    sandbox: str | None = None
    # The person can switch it off (Linux Options): the app is remembered, and the real home is used meanwhile.
    sandbox_enabled: bool = True
    # Linux Options > Game's own XDG folders: a Linux game is started with `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME` below
    # `xdg/` in its own folder, so what it writes there stays with the game. Off by default; it wins over the Flatpak sandbox.
    xdg_local: bool = False
    # A game an external launcher (external/) installs and keeps up to date: the launcher's key and the id of its entry there. Its
    # folder changes with every update, so what counts as a save is exactly the list of places the user confirmed (`explicit_saves`)
    # and nothing else in the folder, whatever the launcher writes into it. `external_port` is what the server keeps on its saves
    # (`ExternalGame.port`: the launcher, the port's id, name and version, the version following the launcher's updates).
    external_id: str | None = None
    external_launcher: str | None = None
    external_port: dict | None = None
    # How the server was told what this game is (see `manager.register_external_game`): 0 not at all (a record made before ports were told
    # apart), 1 as a port but matched by the port's own name (the server then found the port itself, not the game: wrong), 2 as now.
    # A record below `EXTERNAL_REGISTRATION` is registered again once, which has the server match its entry as the game. An older file
    # holds `true` for 1.
    external_registered: int = 0
    # What asks the launcher to start this game (`ExternalGame.launch`): the game is started by it and not by its program, so the launcher
    # does it its own way. None when the launcher's program was not found, and the game's program is started as before.
    external_launch: list[str] | None = None
    # The places the launcher names for its saves that were put on the server's whitelist of the game (`manager.send_external_whitelist`),
    # so a change in what the launcher says is only sent once.
    external_whitelisted: list[str] = field(default_factory=list)
    explicit_saves: bool = False
    # A game that runs in the browser, against a server of its own on this machine (see webgame.py): the address it is served at
    # and what its launcher takes to start without opening the person's browser. MOG opens a browser profile of its own for it, in
    # the game's folder, and that profile's storage is what the save sync takes (`explicit_saves` is on for it). `web_browser` is a
    # program the person chose to open it with; `web_asked` is whether the question was answered (or nothing was found to ask about).
    web_origin: str | None = None
    web_no_open_arg: str | None = None
    web_browser: str | None = None
    web_asked: bool = False

    def __post_init__(self) -> None:
        # An earlier version kept the arguments as one text: they become tags the first time the record is read.
        self.launch_args = launchargs.as_tags(self.launch_args)
        if self.launch_args_synced is not None:
            self.launch_args_synced = launchargs.as_tags(self.launch_args_synced)

    @property
    def in_sandbox(self) -> str | None:
        """Where this game's `xdg-*` saves are, when not in the real home: the Flatpak app whose own folders they are in, while that is
        switched on, or, with the game's own XDG folders on, `LOCAL_XDG` and the folder that holds them (see `saves.locations.sandbox_roots`)."""
        if self.xdg_local:
            return LOCAL_XDG + str(Path(self.install_dir) / LOCAL_XDG_DIR)
        return self.sandbox if self.sandbox and self.sandbox_enabled else None

    @property
    def native(self) -> bool:
        """The game runs as it is: no launcher, no Wine prefix. A game added from outside MOG says so itself (`target`); any
        other is known by its executable."""
        if self.target:
            return self.target != "windows"
        return is_native_executable(self.executable)


def library_path() -> Path:
    return data_dir() / "installed.json"


def load_library() -> dict[int, InstalledGame]:
    raw = _read_json(library_path(), {})
    known = InstalledGame.__dataclass_fields__
    out = {}
    for key, rec in raw.items():
        if rec.get("steam_user") and not rec.get("steam_users"):  # the single account of older versions
            rec["steam_users"] = [rec["steam_user"]]
        elif rec.get("steam_entries") and not rec.get("steam_users"):  # made before the account was recorded
            rec["steam_users"] = [str(Path(e["shortcuts_path"]).parent.parent) for e in rec["steam_entries"]]
        if rec.get("quiver_id") and not rec.get("external_id"):  # Quiver's own field, before there were more launchers
            rec["external_id"], rec["external_launcher"] = rec["quiver_id"], "quiver"
        out[int(key)] = InstalledGame(**{k: v for k, v in rec.items() if k in known})
    return out


def save_library(lib: dict[int, InstalledGame]) -> None:
    _write_json(library_path(), {str(k): asdict(v) for k, v in lib.items()})
