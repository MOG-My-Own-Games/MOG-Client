"""Backing a game's saves up to the server and putting them back, for one game on this machine.

Nothing here asks the user anything: a function returns what it found (a prefix it could not
work out, folders it needs confirmed, a newer save from another machine) and the caller decides.
A restore never replaces a file without first copying it to a backup archive.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from mog_client import connectivity, logsend, logstore, webgame
from mog_client.api import MogClient
from mog_client.config import InstalledGame, Settings
from mog_client.saves import native
from mog_client.saves import prefix as prefixes
from mog_client.saves import rules as save_rules
from mog_client.saves.archive import build_archive, extract_archive, read_keys
from mog_client.saves.devices import DeviceRecord
from mog_client.saves.locations import (
    GAME_KEY,
    SHARED_DIRS,
    USER_KEY,
    USER_SUBDIRS,
    WINDOWS_HOST,
    Candidate,
    install_candidates,
    is_native_key,
    native_key,
    profile_candidates,
    target_for_key,
    windows_profile_candidates,
)
from mog_client.saves.scan import ScanResult, attribute, sha256_of
from mog_client.saves.state import (
    FileInfo,
    SaveState,
    load_install_manifest,
    load_state,
    load_verified,
    save_state,
    save_verified,
    saves_dir,
)

# What an upload is for; the server shows it next to each version.
LAUNCH, QUIT, MANUAL, UNINSTALL, SYNC = "launch", "quit", "manual", "uninstall", "sync"
IMPORT = "import"  # the first backup of a game just added from outside MOG

# Prefixes that belong to one game only, so everything in them can be attributed to it.
DEDICATED_SOURCES = (prefixes.FROM_GAME, prefixes.FROM_FAUGUS, prefixes.FROM_STEAM)


@dataclass
class Context:
    rec: InstalledGame
    settings: Settings
    client: MogClient
    device: DeviceRecord
    engine: str = "auto"


def enabled(rec: InstalledGame, settings: Settings) -> bool:
    return settings.sync_saves if rec.save_sync is None else rec.save_sync


@dataclass
class BackupResult:
    # "uploaded" | "unchanged" | "nothing" | "needs-prefix" | "needs-confirmation" | "duplicate"
    # | "restore-pending" (saves from another machine wait for the prefix: nothing was sent over them)
    # | "needs-folder" (a native game, asked for by hand, with no folder known)
    # | "offline" (MOG Server is out of reach: nothing was sent, and `deferred` says it is to be sent once it is back)
    status: str
    version: dict | None = None
    changed: list[str] = field(default_factory=list)
    # For "needs-confirmation": the top-level folders found, for the user to say which are this game's.
    folders: list[str] = field(default_factory=list)


@dataclass
class RestoreResult:
    # "restored" | "needs-prefix" | "conflict" (only_if_free, and something is already there)
    # | "incompatible" (the archive holds files for the other kind of game: native or Wine)
    status: str
    restored: list[str] = field(default_factory=list)
    backup: Path | None = None
    # False when the files are back but the server could not keep a notice of it (an older server): the caller says it itself.
    notified: bool = True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def find_prefix(ctx: Context, state: SaveState) -> prefixes.Found | None:
    return prefixes.resolve_prefix(ctx.rec, ctx.engine, state.prefix, state.prefix_source)


def prefix_ready(ctx: Context, state: SaveState) -> bool:
    """The prefix is known and exists; one that is chosen but not made yet (the game never ran) is not."""
    return _drive_c(find_prefix(ctx, state), ctx.rec) is not None


def remember_prefix(game_id: int, prefix: Path, source: str) -> None:
    """Keep where the game's prefix is. A different prefix, or one the user just picked, makes what
    was tracked and confirmed before no longer apply."""
    state = load_state(game_id)
    if state.prefix != str(prefix) or source == prefixes.FROM_USER:
        state.tracked, state.includes = {}, None
    state.prefix, state.prefix_source = str(prefix), source
    save_state(game_id, state)


def _drive_c(found: prefixes.Found | None, rec: InstalledGame | None = None) -> Path | None:
    """The `drive_c` of the prefix. On Windows there is none: a game added from outside MOG runs in the real profile, which
    `locations.WINDOWS_HOST` stands for."""
    if found:
        return prefixes.drive_c_of(found.prefix)
    if rec is not None and rec.imported and rec.target == "windows" and not prefixes.has_prefixes():
        return WINDOWS_HOST
    return None


def _files_dir(rec: InstalledGame) -> Path | None:
    return Path(rec.files_dir) if rec.files_dir else None


def _install_folder_candidates(ctx: Context) -> list[Candidate]:
    """What the game wrote into its own folder, without reading again the files that were already checked. A game whose saves
    are listed (Quiver's: its launcher rewrites the folder) has none: what the installer left is not told from what an update
    wrote, so only the listed places count."""
    if ctx.rec.explicit_saves:
        return []
    game_id = ctx.rec.game_id
    verified = load_verified(game_id)
    before = dict(verified)
    found = list(install_candidates(Path(ctx.rec.install_dir), load_install_manifest(game_id), _files_dir(ctx.rec), verified))
    if verified != before:
        save_verified(game_id, verified)
    return found


def _candidates(ctx: Context, drive_c: Path | None, includes: list[str] | None = None) -> list[Candidate]:
    found: list[Candidate] = []
    if ctx.rec.web_origin:
        pass  # a browser game's saves are the storage of its own browser profile, nothing of a prefix
    elif drive_c == WINDOWS_HOST:
        found += list(windows_profile_candidates())
    elif drive_c is not None:
        found += list(profile_candidates(drive_c))
    found += _install_folder_candidates(ctx)
    if ctx.rec.imported or ctx.rec.explicit_saves:
        # No manifest tells an imported game's own files from its saves: only the folders the user confirmed count.
        inside = [k for k in includes or [] if k == GAME_KEY or k.startswith(f"{GAME_KEY}/")]
        found += list(native.included_files(inside, Path(ctx.rec.install_dir)))
    return found


def _folder_of(key: str) -> str:
    """The folder a key is shown and confirmed under: the game-sized folder inside a profile or
    shared root (`users/USER/Documents/Game`), or the root itself for a file directly in it."""
    roots = [f"{USER_KEY}/{sub}" for sub in USER_SUBDIRS] + list(SHARED_DIRS)
    for root in roots:
        if key.startswith(root + "/"):
            inside = key[len(root) + 1 :].split("/")
            return f"{root}/{inside[0]}" if len(inside) > 1 else root
    return key.split("/")[0]


def confirm_folders(game_id: int, folders: list[str]) -> None:
    """Record the folders the user said belong to this game (the prefix is shared with other programs)."""
    state = load_state(game_id)
    state.includes = sorted(set(folders))
    state.pending_folders = []
    save_state(game_id, state)


def add_folder(game_id: int, path: Path, sandbox: str | None = None) -> str | None:
    """Add a folder the user picked to a native game's saves. Returns its key, or None when it is outside
    the home folder or is a whole root (the home folder, `~/.config`...), which holds far more than a game."""
    key = native_key(path, sandbox)
    if key is None or "/" not in key:
        return None
    state = load_state(game_id)
    state.includes = sorted({*(state.includes or []), key})
    state.pending_folders = []
    save_state(game_id, state)
    return key


# Outcomes with nothing to explain: the saves did not change (or were held back), so the log is not sent.
QUIET_STATUSES = ("unchanged", "nothing", "duplicate", "restore-pending")
OFFLINE = "offline"  # the last_check_status of a game whose backup waits for the server


def backup(
    ctx: Context, trigger: str, since_ns: int | None = None, force: bool = False, upload: bool = True
) -> BackupResult:
    """Upload this game's saves if they changed. `since_ns` is when the session began, when known.
    With `upload=False` nothing is sent or remembered: "changed" says only that something differs here."""
    began = time.monotonic()
    name = ctx.rec.name
    if upload and connectivity.is_offline():
        defer(ctx.rec.game_id, trigger)
        logstore.info(f"Saves of {name}: not backed up, MOG Server is out of reach; they are sent once it is back")
        return BackupResult("offline")
    if upload:
        logstore.info(f"Saves of {name}: backup started ({trigger})")
    if upload and not force and _restore_still_pending(ctx):
        _record_check(ctx.rec.game_id, "restore-pending", trigger)
        logstore.info(f"Saves of {name}: not backed up, saves from another machine are waiting to be put in")
        return BackupResult("restore-pending")
    try:
        result = _backup(ctx, trigger, since_ns, force, upload)
    except Exception as e:
        if upload:
            logstore.warning(f"Saves of {name}: backup failed after {time.monotonic() - began:.1f}s: {e}")
            _record_check(ctx.rec.game_id, "failed", trigger)
            _send_log(ctx)
        raise
    if upload:
        logstore.info(f"Saves of {name}: {result.status} ({time.monotonic() - began:.1f}s)")
        _record_check(ctx.rec.game_id, result.status, trigger)
        if result.status not in QUIET_STATUSES:
            _send_log(ctx)
    return result


def defer(game_id: int, trigger: str) -> None:
    """A backup that could not be made because the server is out of reach. The files and the baseline stay as they are, so the
    next look (see `deferred`) finds what changed and sends it."""
    _record_check(game_id, OFFLINE, trigger)


def deferred(game_id: int) -> bool:
    return load_state(game_id).last_check_status == OFFLINE


def _restore_still_pending(ctx: Context) -> bool:
    """Saves from another machine are waiting for the prefix. What this machine has now (a game's first run writes some) must
    not go up as the newest version over them: they are put in first when the prefix is there, and when they cannot be
    (something of the game's is in the way, or no prefix yet) nothing is sent."""
    state = load_state(ctx.rec.game_id)
    if not state.pending_restore or not Path(state.pending_restore).is_file():
        return False
    if prefix_ready(ctx, state):
        apply_pending(ctx, only_if_free=True)
        state = load_state(ctx.rec.game_id)
    return bool(state.pending_restore)


def _send_log(ctx: Context) -> None:
    logsend.send(ctx.client, ctx.device.device_id, ctx.settings, ctx.rec.game_id)


def _record_check(game_id: int, status: str, trigger: str) -> None:
    state = load_state(game_id)
    state.last_check_at, state.last_check_status, state.last_check_trigger = _now(), status, trigger
    save_state(game_id, state)


def _backup(ctx: Context, trigger: str, since_ns: int | None, force: bool, upload: bool) -> BackupResult:
    state = load_state(ctx.rec.game_id)
    if ctx.rec.native:
        return _backup_native(ctx, state, trigger, since_ns, force, upload)
    found = find_prefix(ctx, state)
    drive_c = _drive_c(found, ctx.rec)
    scan_began = time.monotonic()
    rules = _rules(ctx, state, upload)
    candidates = _candidates(ctx, drive_c, state.includes)
    candidates = _with_rules(ctx, candidates, rules, drive_c)
    if upload:
        logstore.info(
            f"Saves of {ctx.rec.name}: {len(candidates)} candidate files in {time.monotonic() - scan_began:.1f}s"
            f" (prefix: {found.prefix if found else 'none'})"
        )
    if found is None and not candidates and prefixes.has_prefixes() and not ctx.rec.web_origin:
        return BackupResult("needs-prefix")

    explicit = ctx.rec.explicit_saves
    dedicated = found is not None and found.source in DEDICATED_SOURCES and not explicit
    includes = state.includes

    def accept(key: str) -> bool:
        if not explicit and (key.startswith(f"{GAME_KEY}/") or dedicated):
            return True
        return includes is not None and any(key.startswith(p + "/") or key == p for p in includes)

    result = attribute(candidates, state.tracked, since_ns, accept, rules.added)
    if result.unattributed and since_ns is None and not dedicated and includes is None:
        folders = sorted({_folder_of(k) for k in result.unattributed if not k.startswith(f"{GAME_KEY}/")})
        if folders:
            return BackupResult("needs-confirmation", folders=folders)
    return _send(ctx, state, found, candidates, result, trigger, force, upload)


def _backup_native(
    ctx: Context, state: SaveState, trigger: str, since_ns: int | None, force: bool, upload: bool
) -> BackupResult:
    """A native game has no prefix. Its saves are the files in the folders the user confirmed and any
    it wrote into its own folder; until then the folders it wrote to during the last session are offered."""
    rec = ctx.rec
    install_dir = Path(rec.install_dir)
    explicit = rec.explicit_saves
    known = [] if explicit else _manifest_folders(ctx, state, upload)  # a listed game is not given the server's guesses
    # What the manifest names counts as confirmed, along with what the user confirmed.
    confirmed = sorted({*(state.includes or []), *known})
    rules = _rules(ctx, state, upload)
    candidates = _install_folder_candidates(ctx)
    candidates += list(native.included_files(confirmed, install_dir, rec.in_sandbox))
    candidates = _with_rules(ctx, candidates, rules, None)

    def accept(key: str) -> bool:
        if not explicit and key.startswith(f"{GAME_KEY}/"):
            return True
        return any(key == p or key.startswith(p + "/") for p in confirmed)

    result = attribute(candidates, state.tracked, since_ns, accept, rules.added)
    if state.includes is None and not result.tracked:
        if since_ns is not None and upload:
            # Only a session window tells the game's files from every other program's, so look now.
            written = native.session_files(since_ns, [install_dir], rec.in_sandbox)
            state.pending_folders = [f.key for f in native.suggest_folders((c.key for c in written), native.game_names(rec))]
            save_state(rec.game_id, state)
        if state.pending_folders:
            # One folder named like the game is found: there is nothing to ask, it is the game's saves.
            names = native.game_names(rec)
            lone = [f for f in state.pending_folders if native.folder_score(f, names) == 2]
            if len(state.pending_folders) == 1 and lone:
                confirm_folders(rec.game_id, lone)
                return _backup_native(ctx, load_state(rec.game_id), trigger, None, force, upload)  # as after the answer
            return BackupResult("needs-confirmation", folders=list(state.pending_folders))
    if not result.tracked and not confirmed and trigger == MANUAL:
        return BackupResult("needs-folder")
    return _send(ctx, state, None, candidates, result, trigger, force, upload)


def _rules(ctx: Context, state: SaveState, fresh: bool) -> save_rules.Rules:
    """The game's save rules: from the server when this is a real backup, else (a look that sends nothing, so it must not
    wait on the network) the ones this machine read last. `state` is the one the backup saves at its end, so it is given what
    was read too, or it would put the old ones back."""
    if not fresh:
        return save_rules.stored(ctx.rec.game_id)
    try:
        rules = save_rules.load(ctx.client, ctx.rec.game_id)
    except (RuntimeError, OSError, AttributeError):
        return save_rules.stored(ctx.rec.game_id)
    state.rules_blacklist, state.rules_whitelist = list(rules.blacklist), list(rules.whitelist)
    return rules


def _with_rules(ctx: Context, candidates: list[Candidate], rules: save_rules.Rules, drive_c: Path | None) -> list[Candidate]:
    """What the user left out is not a candidate; what was added by hand is, found or not by the scan."""
    if not rules:
        return candidates
    rec = ctx.rec
    extra = save_rules.added_files(rules, drive_c, Path(rec.install_dir), rec.in_sandbox)
    return save_rules.without_blacklisted(save_rules.merge(candidates, extra), rules)


def _manifest_folders(ctx: Context, state: SaveState, remember: bool) -> list[str]:
    """The folders the server's manifest names for a native game, asked once and then kept in the state."""
    if state.manifest_folders is None:
        try:
            paths = ctx.client.save_paths(ctx.rec.game_id)
        except (RuntimeError, OSError, AttributeError):
            paths = None  # no answer: ask again next time
        if paths is None:
            return []
        folders = native.manifest_folders(paths, Path(ctx.rec.install_dir))
        if remember:
            state.manifest_folders = folders
            save_state(ctx.rec.game_id, state)
        return folders
    return state.manifest_folders


def too_large_message(name: str, size: int, tracked: dict, by_key: dict) -> str:
    """Why an upload was refused for its size, and what is in it: the folders that weigh most, so a person (or a log)
    sees at once when what is going up is not saves at all."""
    weights: dict[str, int] = {}
    for key in tracked:
        path = by_key.get(key)
        if path is None:
            continue
        try:
            file_size = path.stat().st_size
        except OSError:
            continue
        parts = key.split("/")
        folder = "/".join(parts[:2]) if len(parts) > 2 else parts[0]
        weights[folder] = weights.get(folder, 0) + file_size
    biggest = sorted(weights.items(), key=lambda item: -item[1])[:4]
    what = ", ".join(f"{folder} ({_mib(weight)})" for folder, weight in biggest)
    text = f"The saves of {name} add up to {_mib(size)} ({len(tracked)} files), more than the server takes. Most of it: {what}."
    logstore.warning(text)
    return text + " That is probably not saves: check which folders are taken for them."


# What the server takes of one save (its default); a listed game is held to it before the archive is made.
EXPLICIT_LIMIT = 512 * 1024 * 1024


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _mib(size: int) -> str:
    return f"{size / 1024 / 1024:.0f} MiB"


def _send(
    ctx: Context,
    state: SaveState,
    found: prefixes.Found | None,
    candidates: list[Candidate],
    result: ScanResult,
    trigger: str,
    force: bool,
    upload: bool,
) -> BackupResult:
    rec = ctx.rec
    if not upload and result.changed:
        return BackupResult("changed", changed=result.changed)

    state.tracked = result.tracked
    if found is not None and not state.prefix:
        state.prefix, state.prefix_source = str(found.prefix), found.source
    if not result.tracked:
        save_state(rec.game_id, state)
        return BackupResult("nothing")
    if not result.changed and not force:
        save_state(rec.game_id, state)
        return BackupResult("unchanged")

    by_key = {c.key: c.path for c in candidates}
    if rec.explicit_saves:
        # What a launcher rewrites can be gigabytes: refuse before it is zipped, not after the server says no.
        size = sum(_size(by_key[k]) for k in result.tracked if k in by_key)
        if size > EXPLICIT_LIMIT:
            raise RuntimeError(too_large_message(rec.name, size, result.tracked, by_key))
    outgoing = saves_dir(rec.game_id) / "outgoing.zip"
    try:
        count = build_archive(((k, by_key[k]) for k in sorted(result.tracked) if k in by_key), outgoing)
        if not count:
            return BackupResult("nothing")
        logstore.info(f"Saves of {rec.name}: uploading {count} files ({outgoing.stat().st_size} bytes)")
        try:
            uploaded = ctx.client.upload_save(rec.game_id, ctx.device.device_id, outgoing, trigger, rec.external_port)
        except RuntimeError as e:
            if "too large" in str(e).lower() or "413" in str(e):
                raise RuntimeError(too_large_message(rec.name, outgoing.stat().st_size, result.tracked, by_key)) from e
            raise
    finally:
        outgoing.unlink(missing_ok=True)
    version = uploaded["version"]
    state.last_version_id = version["id"]
    state.seen_version_id = max(state.seen_version_id or 0, version["id"])
    state.last_synced_at = _now()
    save_state(rec.game_id, state)
    return BackupResult("uploaded" if uploaded.get("created") else "duplicate", version, result.changed)


@dataclass
class StartupOutcome:
    # "uploaded" | "restored" | "conflict" | "setup" | "pending" | "unchanged"
    status: str
    from_device: str | None = None
    version: dict | None = None
    files: int = 0


def startup_check(ctx: Context) -> StartupOutcome:
    """What to do about a game's saves when the client starts: send what changed here, or take the newer
    version another machine left when nothing changed here (what it replaces is backed up first). When
    both sides changed it does neither and says so, and when the game's folders are not known yet it waits."""
    outcome = apply_newer(ctx)
    if outcome is not None:
        return outcome
    result = backup(ctx, SYNC)
    status = {"uploaded": "uploaded", "needs-prefix": "setup", "needs-confirmation": "setup"}.get(
        result.status, "unchanged"
    )
    return StartupOutcome(status, version=result.version)


def apply_newer(ctx: Context) -> StartupOutcome | None:
    """Take the newer version another machine left, when there is one and nothing changed here. None when
    there is no newer version (or the server cannot say); "conflict" when both sides changed, and the caller
    decides (`restore` or `decline`)."""
    try:
        newer = newer_elsewhere(ctx)
    except RuntimeError:
        return None
    if newer is None:
        return None
    version, device = newer
    local = backup(ctx, SYNC, upload=False)
    if local.status in ("needs-prefix", "needs-confirmation"):
        return StartupOutcome("setup", device["name"], version)
    if local.status == "changed":
        return StartupOutcome("conflict", device["name"], version)
    restored = restore(ctx, version["id"])
    if restored.status == "restored":
        return StartupOutcome("restored", device["name"], version, len(restored.restored))
    return StartupOutcome("pending", device["name"], version)


def newest_version(saves: dict | None) -> tuple[dict, dict] | None:
    """(version, device) of the newest save from any device, from `list_saves`' answer."""
    best = None
    for entry in (saves or {}).get("devices", []):
        for version in entry["versions"]:
            if best is None or (version["created_at"], version["id"]) > (best[0]["created_at"], best[0]["id"]):
                best = (version, entry["device"])
    return best


def newer_elsewhere(ctx: Context) -> tuple[dict, dict] | None:
    """The newest save from another device that this machine has not applied or declined yet. A save of another version of the
    game (the server lists the saves of every version of a title) counts even when this machine made it: the version installed
    here has not seen it."""
    best = newest_version(ctx.client.list_saves(ctx.rec.game_id))
    if best is None:
        return None
    version, device = best
    state = load_state(ctx.rec.game_id)
    ours = device["id"] == ctx.device.device_id and version.get("game_id", ctx.rec.game_id) == ctx.rec.game_id
    if ours or version["id"] <= (state.seen_version_id or 0):
        return None
    return version, device


def decline(ctx: Context, version_id: int) -> None:
    """Remember that the user chose to keep the local saves over this version."""
    state = load_state(ctx.rec.game_id)
    state.seen_version_id = max(state.seen_version_id or 0, version_id)
    save_state(ctx.rec.game_id, state)


_restore_locks: dict[int, threading.Lock] = {}
_restore_locks_guard = threading.Lock()


def _restore_lock(game_id: int) -> threading.Lock:
    """One lock per game: overlapping restores would download and unpack the same archive path at once."""
    with _restore_locks_guard:
        return _restore_locks.setdefault(game_id, threading.Lock())


def restore(ctx: Context, version_id: int, on_progress: Callable[[int, int], None] | None = None) -> RestoreResult:
    """Put a server version back on this machine, keeping what it replaces in a backup archive.
    `on_progress(received, total)` follows the download; what it raises stops the restore.
    When the archive holds profile files and the prefix is not known yet, it is kept to be applied
    once the prefix is found (see apply_pending)."""
    rec = ctx.rec
    with _restore_lock(rec.game_id):
        state = load_state(rec.game_id)
        archive = saves_dir(rec.game_id) / f"version-{version_id}.zip"
        ctx.client.download_save(version_id, archive, on_progress)
        return _apply(ctx, state, archive, version_id)


def apply_archive(ctx: Context, archive: Path) -> RestoreResult:
    """Put the files of a local archive in place, keeping what they replace in a backup archive (the old saves of `external`)."""
    with _restore_lock(ctx.rec.game_id):
        return _apply(ctx, load_state(ctx.rec.game_id), archive, None)


def _apply(
    ctx: Context, state: SaveState, archive: Path, version_id: int | None, only_if_free: bool = False
) -> RestoreResult:
    rec = ctx.rec
    keys = read_keys(archive)
    if rec.native:
        foreign = any(not (k.startswith(f"{GAME_KEY}/") or is_native_key(k)) for k in keys)
    else:
        foreign = any(is_native_key(k) for k in keys)
    if foreign:
        if version_id is not None:  # it will never fit this machine: do not offer it again
            state.seen_version_id = max(state.seen_version_id or 0, version_id)
            save_state(rec.game_id, state)
        archive.unlink(missing_ok=True)
        return RestoreResult("incompatible")
    drive_c = None if rec.native else _drive_c(find_prefix(ctx, state), rec)
    if drive_c is None and not rec.native and any(not k.startswith(f"{GAME_KEY}/") for k in keys):
        state.pending_restore = str(archive)
        if version_id is not None:  # downloaded and kept: it is not "newer" any more, it only waits
            state.seen_version_id = max(state.seen_version_id or 0, version_id)
        save_state(rec.game_id, state)
        return RestoreResult("needs-prefix")

    install_dir = Path(rec.install_dir)
    if only_if_free and any(target_for_key(k, drive_c, install_dir, rec.in_sandbox).exists() for k in keys):
        return RestoreResult("conflict")
    backup_zip = saves_dir(rec.game_id) / "backups" / f"before-restore-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    rules = save_rules.stored(rec.game_id)
    written = extract_archive(
        archive, lambda key: target_for_key(key, drive_c, install_dir, rec.in_sandbox), backup=backup_zip, skip=rules.blocked
    )
    if rec.web_origin and written:
        for key in webgame.drop_stale(install_dir, {key for key, _ in written}, backup_zip):
            state.tracked.pop(key, None)
    for key, path in written:
        try:
            stat = path.stat()
        except OSError:
            continue
        state.tracked[key] = FileInfo(stat.st_size, stat.st_mtime_ns, sha256_of(path))
    if rec.native and (folders := {native.restored_folder(k) for k, _ in written if not k.startswith(f"{GAME_KEY}/")}):
        state.includes = sorted({*(state.includes or []), *folders})  # the other machine's confirmation stands
        state.pending_folders = []
    if version_id is not None:
        state.seen_version_id = max(state.seen_version_id or 0, version_id)
    state.pending_restore = None
    save_state(rec.game_id, state)
    told = _tell_restored(ctx, archive, len(written))
    archive.unlink(missing_ok=True)
    return RestoreResult("restored", [k for k, _ in written], backup_zip if backup_zip.exists() else None, told)


def _tell_restored(ctx: Context, archive: Path, files: int) -> bool:
    """Let the server keep a notice that this machine has the version now (the archive is named after it, so one that
    waited for the prefix is told too). Never gets in the way of the restore."""
    match = re.fullmatch(r"version-(\d+)\.zip", archive.name)
    if match is None:
        return False
    try:
        return bool(ctx.client.save_restored(int(match.group(1)), ctx.device.device_id, files))
    except Exception as e:  # noqa: BLE001 - the files are back; the notice is a courtesy
        logstore.warning(f"Could not tell the server about the restore: {e}")
        return False


def apply_pending(ctx: Context, only_if_free: bool = False) -> RestoreResult | None:
    """Finish a restore that was waiting for the prefix, if it is known now. With `only_if_free`
    nothing is written when any of its files already exists (the game has made its own since)."""
    with _restore_lock(ctx.rec.game_id):  # the game start and the game end can both come to it
        state = load_state(ctx.rec.game_id)
        if not state.pending_restore or not Path(state.pending_restore).is_file():
            return None
        result = _apply(ctx, state, Path(state.pending_restore), None, only_if_free)
    return result if result.status == "restored" else None


def versions_of(ctx: Context) -> list[tuple[dict, dict]]:
    """Every saved version of the game as (version, device): first those of the version installed here, then those of the other
    versions of the title, each newest first."""
    saves = ctx.client.list_saves(ctx.rec.game_id) or {}
    rows = [(v, e["device"]) for e in saves.get("devices", []) for v in e["versions"]]
    rows.sort(key=lambda r: (r[0]["created_at"], r[0]["id"]), reverse=True)
    own = [r for r in rows if r[0].get("game_id", ctx.rec.game_id) == ctx.rec.game_id]
    return own + [r for r in rows if r not in own]

