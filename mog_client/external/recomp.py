"""RecompLauncher (an external launcher, see base.py): its installed games, read from its own files (Qt-free, nothing is written there).

RecompLauncher (https://github.com/elripalda/RecompLauncher, a Tauri app) installs native ports and recompilations, keeps them up to
date and keeps its data in one folder, `com.recomplauncher.app`:

    library.json            {format, installed: {id: {name, repo, tag, version, path, exe, proton, save_place, save_override,
                            more_save_places, cover_file, ...}}, settings: {...}}
    cache/pc-catalog.json   {apps: [{id, name, blurb, description, cover, game, about: {igdb, summary}, launcher: {saves, ...}}]}
    proton/pfx              the one Wine prefix every Windows build shares (Proton or umu; `proton/wine` for plain Wine)

The install record has the folder, the program and the save places the player chose; the catalog has the names, the art and the
game each port is of. A game's own `recomplauncher.json` (in its folder) and the catalog's `launcher` say where the game writes its
saves, with placeholders (`{install}`, `{data}`, `{local}`, `{config}`, `{documents}`, `{home}`) that `saves_places` turns into
archive keys (`saves/locations.py`). What it cannot name safely is left out: a game's saves are only what is named.
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import sys
from pathlib import Path

from mog_client.external.base import ExternalGame, Launcher, desktop_programs, read_json
from mog_client.launcher import _flatpak_has, list_executables
from mog_client.saves import locations
from mog_client.saves import prefix as prefixes

KEY = "recomp"
APP_DIR = "com.recomplauncher.app"
FLATPAK_ID = "com.recomplauncher.RecompLauncher"
NAME = "Recomp Launcher"
LIBRARY_FILE = "library.json"
CATALOG_FILE = Path("cache") / "pc-catalog.json"


def default_dirs() -> list[Path]:
    """Where RecompLauncher's data folder can be: the user's data folder (the Flatpak build has its own below `~/.var/app`)."""
    if sys.platform == "win32":
        return [
            Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_DIR,
            Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / APP_DIR,
        ]
    if sys.platform == "darwin":
        return [Path.home() / "Library" / "Application Support" / APP_DIR]
    base = os.environ.get("XDG_DATA_HOME", "")
    # The variable can point into a sandbox the client was started from; RecompLauncher, started from the menu, uses the real one.
    roots = list(dict.fromkeys([*([Path(base)] if os.path.isabs(base) else []), Path.home() / ".local" / "share"]))
    return [*(r / APP_DIR for r in roots), Path.home() / ".var" / "app" / FLATPAK_ID / "data" / APP_DIR]


@functools.lru_cache(maxsize=1)
def _flatpak_installed() -> bool:
    return _flatpak_has(FLATPAK_ID)  # asks Flatpak when it has to: once is enough


def program(data: Path) -> list[str]:
    """The command that starts RecompLauncher: the program its menu entries name (its AppImage, which is where the package or
    AppImageLauncher say it is), one of the system, its Flatpak (when its data is that one's), or on Windows its install folder.
    Empty when none is found."""
    found = desktop_programs("recomplauncher")
    if found:
        return [str(found[0])]
    if system := shutil.which("recomplauncher"):
        return [system]
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        try:
            exes = [p for p in (base / "RecompLauncher").glob("*.exe") if "uninstall" not in p.name.lower()]
        except OSError:
            exes = []
        return [str(sorted(exes, key=lambda p: p.name.lower() != "recomplauncher.exe")[0])] if exes else []
    if FLATPAK_ID in data.parts and shutil.which("flatpak") and _flatpak_installed():
        return ["flatpak", "run", FLATPAK_ID]
    return []


def _is_recomp_folder(folder: Path) -> bool:
    """Whether a folder holds RecompLauncher's list of games: a `library.json` with the `installed` map."""
    library = read_json(folder / LIBRARY_FILE, None)
    return isinstance(library, dict) and isinstance(library.get("installed"), dict)


def find(chosen: str = "") -> Path | None:
    """RecompLauncher's data folder: the one the user picked, else the first usual place that holds its list of games."""
    for folder in ([Path(chosen)] if chosen else []) + default_dirs():
        if _is_recomp_folder(folder):
            return folder
    return None


# What was read from a file and when it was changed: the library and the catalog are big (megabytes) and read at every refresh.
_cache: dict[Path, tuple[tuple[int, int], object]] = {}


def _read_cached(path: Path, default):
    try:
        stat = path.stat()
    except OSError:
        return default
    stamp = (stat.st_mtime_ns, stat.st_size)
    held = _cache.get(path)
    if held is None or held[0] != stamp:
        held = _cache[path] = (stamp, read_json(path, default))
    return held[1]


def _catalog(data: Path) -> dict[str, dict]:
    """The catalog by id: `apps`, and the newer games it lists apart in `apps_min` (`[{apps: [...]}]`: Longshot is only there)."""
    raw = _read_cached(data / CATALOG_FILE, {})
    if not isinstance(raw, dict):
        return {}
    lists = [raw.get("apps")]
    lists += [part.get("apps") for part in raw.get("apps_min") or [] if isinstance(part, dict)]
    out: dict[str, dict] = {}
    for apps in lists:
        for app in apps if isinstance(apps, list) else []:
            if isinstance(app, dict) and app.get("id"):
                out.setdefault(str(app["id"]), app)  # the main list wins over the other where both have a game
    return out


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _executable(folder: Path, record: dict) -> Path | None:
    name = _text(record.get("exe"))
    if name:
        path = Path(name)
        path = path if path.is_absolute() else folder / path
        if path.is_file():
            return path
    found = list_executables(folder) if folder.is_dir() else []
    return found[0] if found else None


def _prefix(data: Path) -> Path:
    """The Wine prefix the launcher gives its Windows builds: one for all of them (`proton/pfx`; plain Wine has `proton/wine`)."""
    pfx, wine = data / "proton" / "pfx", data / "proton" / "wine"
    return wine if wine.is_dir() and not pfx.is_dir() else pfx


def installed(data: Path) -> list[ExternalGame]:
    """Every game RecompLauncher has installed, in the order it lists them. A record without a folder on disk is left out."""
    library = _read_cached(data / LIBRARY_FILE, {})
    records = library.get("installed") if isinstance(library, dict) else None
    if not isinstance(records, dict):
        return []
    catalog = _catalog(data)
    starter = program(data)
    out = []
    for rid, record in records.items():
        if not isinstance(record, dict) or not _text(record.get("path")):
            continue
        folder = Path(record["path"])
        if not folder.is_dir():
            continue
        entry = catalog.get(str(rid)) or {}
        about = entry.get("about") if isinstance(entry.get("about"), dict) else {}
        exe = _executable(folder, record)
        windows = sys.platform == "win32" or bool(record.get("proton")) or (exe is not None and exe.suffix.lower() in (".exe", ".bat", ".cmd"))
        igdb = about.get("igdb")
        game = ExternalGame(
            launcher=KEY,
            id=str(rid),
            # The game's own name from the catalog; the launcher's name for the port is the record's.
            name=_text(entry.get("game")) or _text(about.get("name")) or _text(record.get("name")) or _text(entry.get("name")) or str(rid),
            port_name=_text(record.get("name")) or _text(entry.get("name")) or str(rid),
            folder=folder,
            executable=exe,
            version=_text(record.get("version")) or _text(record.get("tag")),
            cover=_text(entry.get("cover")) or _text(entry.get("hero")),
            description=_text(entry.get("description")) or _text(entry.get("blurb")) or _text(about.get("summary")),
            target="windows" if windows else "linux",
            prefix=_prefix(data) if windows and sys.platform != "win32" else None,
            igdb_id=igdb if isinstance(igdb, int) and igdb > 0 else None,
        )
        game.keys, game.rules = saves_places(record, entry, game, data)
        # `--play <id>` is what the launcher's own shortcuts run: no window, and the launcher is there for as long as the game is.
        game.launch = [*starter, "--play", str(rid)] if starter else []
        out.append(game)
    return out


# --- where the saves are ---

# `{name}` -> the key it starts, for a game that runs on this system and one that runs in a Windows profile (a Wine prefix, or the
# real one on Windows). `{install}` is the game's folder; `{data}` is `{install}/recompdata` (RecompLauncher's own definition).
_NATIVE_ROOTS = {
    "local": "xdg-data",
    "config": "xdg-config",
    "home": locations.HOME_KEY,
    "documents": f"{locations.HOME_KEY}/Documents",
}
_WINDOWS_ROOTS = {
    "local": f"{locations.USER_KEY}/AppData/Local",
    "config": f"{locations.USER_KEY}/AppData/Roaming",
    "home": locations.USER_KEY,
    "documents": f"{locations.USER_KEY}/Documents",
}
_PLACEHOLDER = re.compile(r"^\{([a-z_]+)\}(?:/(.*))?$")
_PATTERN = re.compile(r"[*?\[]")


def _key_of(place: str, folder: Path, target: str) -> str | None:
    """The archive key of one place, or None when it cannot be named without guessing (an unknown placeholder such as `{pad}` or
    `{appdata}`, a path outside the user's own folders, a way out with `..`)."""
    place = place.strip().replace("\\", "/")
    if not place or ".." in place.split("/"):
        return None
    match = _PLACEHOLDER.match(place)
    if match:
        name, rest = match.group(1), (match.group(2) or "").strip("/")
        if name == "install":
            root = locations.GAME_KEY
        elif name == "data":
            root = f"{locations.GAME_KEY}/recompdata"
        else:
            root = (_WINDOWS_ROOTS if target == "windows" else _NATIVE_ROOTS).get(name)
        if root is None:
            return None
        return f"{root}/{rest}" if rest else root
    if "{" in place:
        return None
    absolute = Path(place)
    if not absolute.is_absolute():
        return None
    # A folder the player picked: only inside the game's folder or the home folder, which is where a key can name it.
    for base, root in ((folder, locations.GAME_KEY), (Path.home(), locations.HOME_KEY if target != "windows" else None)):
        if root is None:
            continue
        try:
            rest = absolute.relative_to(base).as_posix()
        except ValueError:
            continue
        return root if rest == "." else f"{root}/{rest}"
    return None


def _expand(key: str, folder: Path, target: str) -> list[str]:
    """A key with a pattern in its last part (`game/data/MemoryCard*.raw`) as the files it names today; a pattern in a Windows
    profile (a prefix this module does not open) or higher up is left out."""
    if not _PATTERN.search(key):
        return [key]
    parent, _, last = key.rpartition("/")
    if not parent or _PATTERN.search(parent) or target == "windows" and not (parent == locations.GAME_KEY or parent.startswith(f"{locations.GAME_KEY}/")):
        return []
    try:
        base = locations.target_for_key(parent, None, folder)
        return sorted(f"{parent}/{p.name}" for p in base.glob(last) if not p.is_symlink())
    except (locations.UnsafeKey, OSError):
        return []


def _profile(data: Path, entry: dict) -> dict | None:
    """The `recomplauncher.json` the launcher kept of the game's project (`cache/repo-profiles/<host>_<repo>.json`, with the `/` of the
    repo as `__`): what it knows of a game the catalog gives no `launcher` for."""
    host, repo = _text(entry.get("host")), _text(entry.get("repo"))
    if not host or not repo:
        return None
    found = read_json(data / "cache" / "repo-profiles" / f"{host}_{repo.replace('/', '__')}.json", None)
    return found if isinstance(found, dict) else None


def _path_of(place: str, game: ExternalGame) -> Path | None:
    """Where a place is on this computer, or None when it cannot be told (a pattern, a place outside what a key can name)."""
    key = _key_of(place, game.folder, game.target)
    if key is None or _PATTERN.search(key):
        return None
    if game.target == "windows":
        drive_c = locations.WINDOWS_HOST if sys.platform == "win32" else (prefixes.drive_c_of(game.prefix) if game.prefix else None)
    else:
        drive_c = None
    try:
        return locations.target_for_key(key, drive_c, game.folder)
    except (locations.UnsafeKey, OSError):
        return None


NEWEST_LOOK = 2000  # files looked at in a place, so a huge folder does not make the list of games slow


def _newest(path: Path) -> float | None:
    """When the place was last written: the newest file in it (the folder's own time when it is empty); None when it is not there."""
    try:
        if path.is_symlink() or not path.exists():
            return None
        if path.is_file():
            return path.stat().st_mtime
        newest, seen = path.stat().st_mtime, 0
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    newest = max(newest, (Path(root) / name).stat().st_mtime)
                except OSError:
                    continue
                seen += 1
                if seen >= NEWEST_LOOK:
                    return newest
        return newest
    except OSError:
        return None


def _folders_of(listed: list, game: ExternalGame) -> list[str]:
    """The paths of a `folders.saves` list. With `if` in it the launcher keeps one: the first whose `if` exists. Here it is the one written
    last of those that exist, since an old place left by an earlier version of the game would otherwise win by being first (the
    same date takes the first). An entry with no `if` is only the fallback. A list with no `if` is every path in it."""
    entries = [p if isinstance(p, dict) else {"path": p} for p in listed if isinstance(p, (dict, str))]
    if not any("if" in e for e in entries):
        return [e["path"] for e in entries if isinstance(e.get("path"), str)]
    best: tuple[float, str] | None = None
    for e in entries:
        if not (isinstance(e.get("if"), str) and isinstance(e.get("path"), str)):
            continue
        probe = _path_of(e["if"], game)
        if probe is None or not probe.exists():
            continue
        # Its saves are what the date is of; the `if` is only what shows the place is there.
        written = _newest(_path_of(e["path"], game) or probe) or _newest(probe)
        if written is not None and (best is None or written > best[0]):
            best = (written, e["path"])
    if best is not None:
        return [best[1]]
    return [e["path"] for e in entries if "if" not in e and isinstance(e.get("path"), str)][:1]


def _declared(entry: dict, game: ExternalGame, data: Path | None = None) -> list[str]:
    """The places the game's developer lists: in the game's own `recomplauncher.json` (the newer, once the game is installed), else in
    the catalog's `launcher`, else in the project's profile the launcher kept."""
    own = read_json(game.folder / "recomplauncher.json", None)
    sources = [own] if isinstance(own, dict) else []
    sources.append(entry.get("launcher") if isinstance(entry.get("launcher"), dict) else {})
    if data is not None and (profile := _profile(data, entry)):
        sources.append(profile)
    for source in sources:
        places: list = list(source.get("saves") or [])
        folders = source.get("folders")
        if isinstance(folders, dict):
            places += _folders_of(folders.get("saves") or [], game)
        for sub in source.get("games") or []:
            places += (sub.get("saves") or []) if isinstance(sub, dict) else []
        places = [p for p in places if isinstance(p, str)]
        if places:
            return places
    return []


def _outermost(keys: list[str]) -> list[str]:
    """Without the keys a folder in the list already holds (`saves/save` beside `saves`)."""
    return [k for k in keys if not any(k != other and k.startswith(other + "/") for other in keys)]


def saves_places(record: dict, entry: dict, game: ExternalGame, data: Path | None = None) -> tuple[list[str], list[str]]:
    """The save places of a game as archive keys: the folder the player picked (`save_override`) or the one the launcher set
    (`save_place`) with what the game's developer lists, and the player's `more_save_places`. Two lists: the places as named
    (a `*` kept as a pattern: what goes on the server's whitelist) and the files of the patterns today (what is taken)."""
    override = _text(record.get("save_override"))
    places = [override] if override else [_text(record.get("save_place")), *_declared(entry, game, data)]
    places += [p for p in record.get("more_save_places") or [] if isinstance(p, str)]
    named: list[str] = []
    for place in places:
        key = _key_of(place, game.folder, game.target) if place else None
        if key is not None and key not in named:
            named.append(key)
    named = _outermost(named)
    keys: list[str] = []
    for key in named:
        keys += [k for k in _expand(key, game.folder, game.target) if k not in keys]
    return _outermost(keys), named


LAUNCHER = Launcher(
    key=KEY,
    name=NAME,
    find=find,
    installed=installed,
    toggle_help=(
        "List the games Recomp Launcher installed in the External Launchers library. Recomp Launcher keeps installing and updating them; "
        "MOG starts them, gives them Steam shortcuts and syncs their saves (only the saves, never the files it updates)."
    ),
    offer_text=(
        "Recomp Launcher is installed on this computer. Add its games to MOG as a library? They keep being installed and updated "
        "by Recomp Launcher; MOG starts them, adds Steam shortcuts and syncs their saves."
    ),
    folder_help="Only needed when Recomp Launcher keeps its data elsewhere: the folder with its library.json.",
    folder_missing="There is no Recomp Launcher data in {path} (no library.json).",
    folder_prompt="Choose Recomp Launcher's data folder.",
)
