"""Where a Windows game keeps its saves, inside a Wine prefix or the real Windows profile.

Only a short list of places is looked at (the user's Documents, Saved Games and AppData, plus
ProgramData and Public) and anything that is clearly cache, log or system noise is skipped. A
file is named in archives by a key that does not depend on this machine's user name:

    users/USER/<rest>   a file in the user's profile
    ProgramData/<rest>  and  users/Public/<rest>   as they are
    game/<rest>         a file inside the game's install folder that the installer did not write

A native Linux game has no prefix. Its files are keyed by the folder they sit in, named for the XDG
variable and not its value (which can differ per machine):

    xdg-config/<rest>  xdg-data/<rest>  xdg-state/<rest>   below $XDG_CONFIG_HOME, $XDG_DATA_HOME, $XDG_STATE_HOME
    home/<rest>                                            anywhere else below the home folder

A native macOS game also has `mac-support/<rest>` (~/Library/Application Support) and `mac-prefs/<rest>` (~/Library/Preferences);
those keys mean nothing on another system, so an archive that holds them is refused there.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from mog_client.config import LOCAL_XDG
from mog_client.launcher import PREFIX_DIR

USER_KEY = "users/USER"
GAME_KEY = "game"
PUBLIC_USER = "Public"
# Files MOG itself keeps in a game's install folder (the icon), never the game's.
MOG_FILE_PREFIX = ".mog-"
# The launch script (a batch file on Windows), entries and folder icon MOG writes at the top of a game's folder (next to
# the prefix).
GENERATED_SUFFIXES = (".sh", ".cmd", ".desktop", ".lnk")
GENERATED_NAMES = (".directory",)
# Where a Proton or umu prefix names the Windows user, before any other.
PREFERRED_USER = "steamuser"

# Key root -> (the variable that moves it, its default below the home folder).
XDG_ROOTS = {
    "xdg-config": ("XDG_CONFIG_HOME", ".config"),
    "xdg-data": ("XDG_DATA_HOME", ".local/share"),
    "xdg-state": ("XDG_STATE_HOME", ".local/state"),
}
HOME_KEY = "home"
# A Flatpak app has its own XDG folders below `~/.var/app/<id>/`: a game it starts writes its `xdg-*` files there, not in
# `~/.config`. The keys are the same either way; only where the root points differs (see `native_root`'s `sandbox`).
FLATPAK_DIR = ".var/app"
SANDBOX_DIRS = {"xdg-config": "config", "xdg-data": "data", "xdg-state": ".local/state"}
APP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# macOS only: where a native Mac game keeps its files, named so an archive from a Mac cannot be put back anywhere else.
MAC_ROOTS = {"mac-support": "Library/Application Support", "mac-prefs": "Library/Preferences"}

# Stands for "the real Windows profile of this machine" where a Wine prefix's `drive_c` would otherwise go (see `windows_*`).
WINDOWS_HOST = Path("<windows-profile>")

USER_SUBDIRS = ("Documents", "Saved Games", "AppData/Roaming", "AppData/Local", "AppData/LocalLow")
SHARED_DIRS = ("ProgramData", "users/Public")

# A folder with one of these names (any case), anywhere below a root, is never a save.
DENY_DIRS = frozenset(
    {
        "temp", "tmp", "microsoft", "packages", "crashdumps", "crashes", "d3dscache", "dxcache",
        "glcache", "shadercache", "cache", "code cache", "gpucache", "logs", "wine", "__pycache__",
        "crashreportclient", "package cache", "analytics",
    }
)  # fmt: skip
# Compiled Python (a Ren'Py or Python game writes it beside its own files as it runs, and writes it again): never a save.
DENY_SUFFIXES = (".tmp", ".dmp", ".etl", ".pyo", ".pyc")
# Log and cache files, by name (any case): `output_log.txt`, `Player.log`, `crash_log.log`, `vkd3d-proton.cache`...
DENY_NAME_PATTERNS = ("*.log", "*log*.txt", "*log*.log", "*cache*")


class UnsafeKey(ValueError):
    pass


@dataclass(frozen=True)
class Candidate:
    key: str
    path: Path


def is_denied(parts: tuple[str, ...]) -> bool:
    """Whether a path (as parts below a root) is cache, log or system noise."""
    if any(part.casefold() in DENY_DIRS for part in parts[:-1]):
        return True
    name = parts[-1].casefold()
    if name.endswith(DENY_SUFFIXES) or name in DENY_DIRS:
        return True
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in DENY_NAME_PATTERNS)


def real_dir(path: Path) -> bool:
    """A directory that is not a symbolic link. Wine links folders such as 'My Documents', and a
    prefix may link Documents into the real home; following those would archive the wrong tree."""
    return path.is_dir() and not path.is_symlink()


def user_dirs(drive_c: Path) -> list[Path]:
    users = drive_c / "users"
    if not real_dir(users):
        return []
    return sorted(p for p in users.iterdir() if p.name != PUBLIC_USER and real_dir(p))


def user_dir_name(drive_c: Path) -> str:
    """The profile folder saves are put back into: steamuser if there is one, else the newest."""
    dirs = user_dirs(drive_c)
    if not dirs:
        return os.environ.get("USERNAME") or os.environ.get("USER") or PREFERRED_USER
    for d in dirs:
        if d.name == PREFERRED_USER:
            return d.name
    return max(dirs, key=lambda d: d.stat().st_mtime).name


def walk(root: Path, key_prefix: str, skip_top_dirs: tuple[str, ...] = (), deny: bool = True) -> Iterator[Candidate]:
    """The files below `root` with their archive keys, without the cache, log and system noise unless `deny` is off (a folder that
    is taken whole, such as a browser's storage, whose `.log` files are its newest data)."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        rel_dir = here.relative_to(root)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if (not deny or d.casefold() not in DENY_DIRS)
            and not (here / d).is_symlink()
            and not (here == root and d in skip_top_dirs)
        )
        for name in sorted(filenames):
            path = here / name
            if path.is_symlink() or not path.is_file():
                continue
            rel = (*rel_dir.parts, name)
            if deny and is_denied(rel):
                continue
            yield Candidate(str(PurePosixPath(key_prefix, *rel)), path)


def profile_candidates(drive_c: Path) -> Iterator[Candidate]:
    """Every file in the profile and shared folders worth considering, with its archive key."""
    for user in user_dirs(drive_c):
        for sub in USER_SUBDIRS:
            root = user / sub
            if real_dir(root):
                yield from walk(root, f"{USER_KEY}/{sub}")
    for shared in SHARED_DIRS:
        root = drive_c / shared
        if real_dir(root):
            yield from walk(root, shared)


def _sha1(path: Path) -> str:
    digest = hashlib.sha1()  # noqa: S324 - matches the server's manifest, not a security use
    with path.open("rb") as f:
        while chunk := f.read(4 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def install_candidates(
    install_dir: Path,
    manifest: dict[str, tuple[int, str]] | None,
    files_dir: Path | None = None,
    verified: dict[str, tuple[int, int, str]] | None = None,
) -> Iterator[Candidate]:
    """Files in the game's own folder that the installer did not put there. Without the install
    manifest there is no telling the game's files from its saves, so nothing is offered. `files_dir` is the game's own
    folder inside `install_dir`: a manifest written from that folder (paths without it) is read as well, so a game whose
    manifest was kept that way does not have every file of its own taken for a save. `verified` remembers the files already
    read and found to match, by size and time, so a game's files are not read again at every call; it is updated in place."""
    if manifest is None or not real_dir(install_dir):
        return
    inside = ""
    if files_dir is not None:
        try:
            inside = files_dir.relative_to(install_dir).as_posix()
        except ValueError:
            inside = ""
        if inside == ".":
            inside = ""
    for candidate in walk(install_dir, GAME_KEY, skip_top_dirs=(PREFIX_DIR,)):
        rel = candidate.key[len(GAME_KEY) + 1 :]
        if rel.startswith(MOG_FILE_PREFIX) or rel in GENERATED_NAMES:
            continue
        if "/" not in rel and rel.endswith(GENERATED_SUFFIXES):
            continue
        known = manifest.get(rel)
        if known is None and inside and rel.startswith(inside + "/"):
            known = manifest.get(rel[len(inside) + 1 :])
        if known is not None:
            try:
                info = candidate.path.stat()
                if info.st_size == known[0]:
                    if verified is not None and verified.get(rel) == (info.st_size, info.st_mtime_ns, known[1]):
                        continue
                    if _sha1(candidate.path) == known[1]:
                        if verified is not None:
                            verified[rel] = (info.st_size, info.st_mtime_ns, known[1])
                        continue
                if verified is not None:
                    verified.pop(rel, None)
            except OSError:
                continue
        yield candidate


def windows_profile_roots() -> dict[str, Path]:
    """The real Windows profile folders by archive key root, from the environment: the same keys a Wine prefix gives, so a save
    taken on Windows can be put back into a prefix and the other way round."""
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    roots = {f"{USER_KEY}/{sub}": home / sub for sub in USER_SUBDIRS}
    if program_data := os.environ.get("ProgramData"):
        roots["ProgramData"] = Path(program_data)
    if public := os.environ.get("PUBLIC"):
        roots["users/Public"] = Path(public)
    return roots


def windows_profile_candidates() -> Iterator[Candidate]:
    """`profile_candidates` for the real Windows profile of the user running MOG."""
    for key_prefix, root in windows_profile_roots().items():
        if real_dir(root):
            yield from walk(root, key_prefix)


def sandbox_roots(app_id: str) -> dict[str, Path]:
    """The `xdg-*` roots of a Flatpak app's sandbox. The home folder inside Flatpak is the real one, so `home` is not among them.
    `app_id` can also be `LOCAL_XDG` and a folder: a game's own XDG folders, laid out the way a Flatpak app's are."""
    if app_id.startswith(LOCAL_XDG):
        base = Path(app_id[len(LOCAL_XDG) :])
        return {name: base / sub for name, sub in SANDBOX_DIRS.items()} if base.is_absolute() else {}
    if not APP_ID.fullmatch(app_id) or ".." in app_id:
        return {}
    base = Path.home() / FLATPAK_DIR / app_id
    return {name: base / sub for name, sub in SANDBOX_DIRS.items()}


def sandbox_apps() -> list[str]:
    """The Flatpak apps on this machine that have XDG folders of their own, by id."""
    base = Path.home() / FLATPAK_DIR
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return []
    return [
        e.name
        for e in entries
        if real_dir(e) and any(real_dir(root) for root in sandbox_roots(e.name).values())
    ]


def sandbox_of(path: Path) -> str | None:
    """The Flatpak app whose sandbox folder `path` is in (`~/.var/app/io.itch.itch/config/...`), or None."""
    try:
        rel = path.relative_to(Path.home() / FLATPAK_DIR)
    except ValueError:
        return None
    if not rel.parts:
        return None
    app_id = rel.parts[0]
    for root in sandbox_roots(app_id).values():
        if path == root or root in path.parents:
            return app_id
    return None


def native_root(name: str, sandbox: str | None = None) -> Path | None:
    """The folder a native key root stands for on this machine, None for a name that is not one. For a game that runs in a
    Flatpak app's `sandbox` the `xdg-*` roots are that app's own folders."""
    if sandbox and (root := sandbox_roots(sandbox).get(name)) is not None:
        return root
    if name == HOME_KEY:
        return Path.home()
    if name in MAC_ROOTS:
        return Path.home() / MAC_ROOTS[name] if sys.platform == "darwin" else None
    spec = XDG_ROOTS.get(name)
    if spec is None:
        return None
    variable, default = spec
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else Path.home() / default


def is_native_key(key: str) -> bool:
    return native_root(key.partition("/")[0]) is not None


def native_key(path: Path, sandbox: str | None = None) -> str | None:
    """The archive key of a path below one of the native roots (an XDG folder before the home folder
    that holds it), or None when it is below none of them."""
    for name in (*MAC_ROOTS, *XDG_ROOTS, HOME_KEY):
        root = native_root(name, sandbox)
        if root is None:
            continue
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        return str(PurePosixPath(name, *rel.parts))
    return None


def describe_key(key: str, sandbox: str | None = None) -> str:
    """A key as a path the user knows: `~/.config/Game` for `xdg-config/Game`."""
    name, _, rest = key.partition("/")
    root = native_root(name, sandbox)
    if root is None:
        return key
    path = root / rest
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def describe_path(key: str, drive_c: Path | None, install_dir: Path, sandbox: str | None = None) -> str:
    """Where a key really is on this machine, for a question the user answers by looking at their disk: `~/.config/Game`, the
    folder inside the Wine prefix (`users/USER/...` is not a folder anywhere) or inside the game's own. The key itself when it
    cannot be placed (no prefix yet)."""
    try:
        path = target_for_key(key, drive_c, install_dir, sandbox)
    except (UnsafeKey, OSError):
        return key
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def check_key(key: str) -> str:
    """A key from an archive, validated: relative, no `..`, no drive letter or backslash."""
    path = PurePosixPath(key)
    if not key or "\\" in key or "\0" in key or path.is_absolute() or ".." in path.parts or ":" in path.parts[0]:
        raise UnsafeKey(key)
    return str(path)


def target_for_key(key: str, drive_c: Path | None, install_dir: Path, sandbox: str | None = None) -> Path:
    """Where a key goes on this machine. `sandbox` is the Flatpak app a game runs in, whose own folders the `xdg-*` keys are."""
    key = check_key(key)
    root = native_root(key.partition("/")[0], sandbox)
    if key == GAME_KEY or key.startswith(f"{GAME_KEY}/"):
        base, rest = install_dir, key[len(GAME_KEY) + 1 :]
    elif root is not None:
        base, rest = root, key.partition("/")[2]
    elif drive_c is None:
        raise UnsafeKey(f"{key}: no prefix to put it in")
    elif drive_c == WINDOWS_HOST:
        for root_key, folder in sorted(windows_profile_roots().items(), key=lambda item: -len(item[0])):
            if key == root_key or key.startswith(root_key + "/"):
                base, rest = folder, key[len(root_key) + 1 :]
                break
        else:
            raise UnsafeKey(f"{key}: not in the Windows profile")
    elif key.startswith(f"{USER_KEY}/"):
        base, rest = drive_c / "users" / user_dir_name(drive_c), key[len(USER_KEY) + 1 :]
    else:
        base, rest = drive_c, key
    target = base / rest
    if base.resolve() not in target.resolve().parents:
        raise UnsafeKey(key)
    return target
