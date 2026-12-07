"""Executable discovery, launch commands and desktop entries for installed games."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from mog_client import connectivity, launchargs, protondl, umudb, webgame, winetricks
from mog_client.api import safe_dirname
from mog_client.config import InstalledGame, config_dir, data_dir

# Redistributables, helpers and uninstallers: never the game's own executable.
_NOT_A_GAME = re.compile(
    r"(redist|directx|dxsetup|dxwebsetup|vcredist|vc_redist|dotnet|ndp\d|oalinst|physx|xnafx|"
    r"unins\d*|uninstall|crashpad|crashhandler|crashreport|unitycrash|setup_|installer|"
    r"cleanup|launcherhelper|vulkan|dxcpl|dosbox|7z|notification_helper)",
    re.IGNORECASE,
)
# A batch file that is the game's way to start is offered; one that sets up, updates or removes it is not (a game shipped ready to
# play carries an `INSTALL_OR_UPDATE.bat` next to its own start script).
_NOT_A_GAME_BATCH = re.compile(r"(install|setup|update|upgrade|patch|unins|uninst)", re.IGNORECASE)
BATCH_SUFFIXES = (".bat", ".cmd")
_REDIST_DIRS = re.compile(r"(redist|directx|dotnet|vcredist|_commonredist|__installer|support)", re.IGNORECASE)


PREFIX_DIR = "pfx"  # the prefix folder inside a game's folder (see pfx_dir)
OLD_PREFIX_DIR = "pfx.rebuild"  # the prefix being replaced while a new one is made (launchsettings.rebuild_prefix)


# What a GOG Linux installer leaves beside the game that is not the game: its support and uninstall scripts and
# the bundled dialog tool (yad). "preuninst" and "reuninst" are the same script as it is spelled in the wild.
_NOT_A_SCRIPT = re.compile(r"^(gog-system-report|postinst|preuninst|reuninst|yad|uninstall-.*)\.sh$", re.IGNORECASE)
_INSTALLER_DATA_DIRS = (".mojosetup",)


MOG_SCRIPT_MARK = "Written by MOG"  # in the second line of the launch script MOG writes for a game (write_launch_script)


def is_mog_script(path: Path) -> bool:
    """Whether `path` is the launch script MOG made for the game: starting it as if it were the game starts it twice, the
    script running itself again through the launcher."""
    try:
        with path.open("rb") as f:
            return MOG_SCRIPT_MARK.encode() in f.read(400)
    except OSError:
        return False


_FIELD_CODE = re.compile(r"%(%|[fFuUdDnNickvm])")  # the %f, %U... of an Exec line, which a launch has no file or URL for


def desktop_argv(path: Path) -> list[str] | None:
    """The command a Linux .desktop entry starts: its Exec line in the [Desktop Entry] group, split as the spec quotes it,
    the field codes dropped. None when there is no such line."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    section = ""
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == "[Desktop Entry]" and line.startswith("Exec="):
            try:
                words = shlex.split(line[len("Exec="):])
            except ValueError:
                return None
            argv = []
            for word in words:
                word = _FIELD_CODE.sub(lambda m: "%" if m.group(1) == "%" else "", word)
                if word:
                    argv.append(word)
            return argv or None
    return None


def _is_game_desktop(path: Path) -> bool:
    """A .desktop entry that starts a program, not MOG's own entry for the game (which starts MOG's launch script) and not
    a hidden file."""
    if path.name.startswith("."):
        return False
    argv = desktop_argv(path)
    if not argv:
        return False
    program = Path(argv[0])
    return not (program.is_absolute() and is_mog_script(program))


def _is_game_script(rel: Path) -> bool:
    return (
        rel.suffix.lower() == ".sh"
        and not _NOT_A_SCRIPT.match(rel.name)
        and not any(_REDIST_DIRS.search(p) or p in _INSTALLER_DATA_DIRS for p in rel.parts[:-1])
    )


def list_executables(install_dir: Path) -> list[Path]:
    """Candidate game executables under install_dir, the ones that run natively first: on Linux the game's own start
    script (the `start.sh` GOG's Linux games have at the top, then any other script, shallowest first) comes before
    every .exe, the biggest first (the game binary is nearly always the biggest one that isn't a redistributable).
    Scripts are Linux's way to start a game and are not offered on Windows, where the .exe files are all there is. A .bat or
    .cmd that starts the game is offered on both (Wine, Proton and Windows run it), see `_NOT_A_GAME_BATCH`."""
    found = []
    for dirpath, dirnames, filenames in os.walk(install_dir):
        here = Path(dirpath)
        if here == install_dir:
            dirnames[:] = [d for d in dirnames if d not in (PREFIX_DIR, OLD_PREFIX_DIR)]  # prefixes are full of Windows executables
        dirnames[:] = [d for d in dirnames if d not in _INSTALLER_DATA_DIRS]
        for name in filenames:
            suffix = os.path.splitext(name)[1].lower()
            if suffix not in (".exe", ".sh", ".appimage", ".desktop", *BATCH_SUFFIXES):
                continue  # most of a big install is none of them: no stat for those (a modded game has tens of thousands of files)
            if suffix == ".appimage" and sys.platform == "win32":
                continue
            path = here / name
            if not path.is_file():
                continue
            rel = path.relative_to(install_dir)
            if path.suffix.lower() == ".exe":
                if _NOT_A_GAME.search(path.stem) or any(_REDIST_DIRS.search(p) for p in rel.parts[:-1]):
                    continue
            elif suffix in BATCH_SUFFIXES:
                if _NOT_A_GAME.search(path.stem) or _NOT_A_GAME_BATCH.search(path.stem) or any(_REDIST_DIRS.search(p) for p in rel.parts[:-1]):
                    continue
            elif suffix == ".appimage":
                if not _has_elf_header(path):
                    continue
            elif suffix == ".desktop":
                if sys.platform == "win32" or _NOT_A_GAME.search(path.stem) or not _is_game_desktop(path):
                    continue
            elif sys.platform == "win32" or not _is_game_script(rel) or is_mog_script(path):
                continue
            found.append(path)

    top_exe = any(p.suffix.lower() == ".exe" and len(p.relative_to(install_dir).parts) == 1 for p in found)

    def rank(path: Path) -> tuple[int, int, int]:
        rel = path.relative_to(install_dir)
        if path.suffix.lower() == ".exe":
            return 2, 0, -path.stat().st_size
        if path.suffix.lower() in BATCH_SUFFIXES:
            # The start file of a game whose programs are all buried (a bundled runtime's python.exe): before them. Beside the
            # game's own .exe it is a helper more often than the way to start it: after every .exe.
            return (1, 1, 1) if len(rel.parts) == 1 and not top_exe else (3, len(rel.parts), 0)
        if rel.name.lower() == "start.sh" and len(rel.parts) == 1:
            return 0, 0, 0
        return 1, len(rel.parts), 0

    found += _beside_the_exes(found)
    found.sort(key=lambda p: (*rank(p), p.name.lower()))
    return found or _native_programs(install_dir)


def _beside_the_exes(found: list[Path]) -> list[Path]:
    """A game built for both systems keeps its Linux program (NW.js's `nw`, say) in the folder of its .exe: on Linux that
    program is offered too, before the .exe files, whether or not it is marked executable."""
    if sys.platform == "win32":
        return []
    folders = {p.parent for p in found if p.suffix.lower() == ".exe"}
    extra = []
    for folder in sorted(folders):
        try:
            with os.scandir(folder) as entries:
                names = sorted(e.name for e in entries if e.is_file(follow_symlinks=False))  # no stat of the folders beside
        except OSError:
            continue
        for name in names:
            path = folder / name
            if path.suffix.lower() not in ("", ".x86_64", ".x86", ".bin", ".run", ".appimage"):
                continue  # a folder of assets is not opened file by file
            # Beside a .exe the program must name its loader: a marked file of the same header may be a helper of the Windows build.
            if not _NOT_A_GAME.search(path.stem) and path not in found and _elf_program(path, True) and not is_mog_script(path):
                extra.append(path)
    return extra


# How far down a folder with no .exe and no script is looked at for the program: a game's binary sits at its top (Unity's
# `Game.x86_64`) or one folder down; further is plugins and tools.
NATIVE_DEPTH = 3


def _native_programs(install_dir: Path) -> list[Path]:
    """The last resort, for a Linux game with neither a .exe nor a start script (itch.io's, an engine's own binary): the
    programs in it, found by their ELF header, the shallowest first and the one named like the game before the others."""
    if sys.platform == "win32":
        return []
    game = _squash(install_dir.name)
    found = []
    for dirpath, dirnames, filenames in os.walk(install_dir):
        here = Path(dirpath)
        depth = len(here.relative_to(install_dir).parts)
        dirnames[:] = [d for d in dirnames if d not in (PREFIX_DIR, OLD_PREFIX_DIR, *_INSTALLER_DATA_DIRS)]
        if depth + 1 >= NATIVE_DEPTH:
            dirnames[:] = []
        for name in filenames:
            path = here / name
            if _NOT_A_GAME.search(path.stem) or is_mog_script(path) or not (is_elf_program(path) or is_appimage(path)):
                continue
            found.append((depth, game not in _squash(path.stem), -path.stat().st_size, path))
    return [p for *_key, p in sorted(found, key=lambda f: (f[0], f[1], f[2], f[3].name.lower()))]


def _squash(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def is_elf_program(path: Path) -> bool:
    """A Linux program the game starts: an ELF file that is not a shared library (`libx.so`, `libx.so.0`: those carry the same
    mode and header). The executable bit is not asked for: an archive that kept no modes leaves every file unmarked, and
    launching marks it (`ensure_executable`). An unmarked file has to say it is a program itself, by the interpreter an ELF
    program names and a library does not (`_names_an_interpreter`)."""
    return _elf_program(path, False)


def _elf_program(path: Path, loader_needed: bool) -> bool:
    name = path.name.lower()
    if name.endswith((".so", ".dll", ".exe")) or ".so." in name:
        return False
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as f:
            head = f.read(64)
            if head[:4] != b"\x7fELF":
                return False
            if not loader_needed and os.access(path, os.X_OK):
                return True
            return _names_an_interpreter(f, head)
    except OSError:
        return False


def _names_an_interpreter(f, head: bytes) -> bool:
    """Whether an ELF file has a PT_INTERP program header: what a dynamically linked program has (the loader to start it with)
    and a shared library, started by no one, does not. `head` is the first 64 bytes, the ELF header."""
    if len(head) < 52 or head[4] not in (1, 2) or head[5] not in (1, 2):
        return False
    wide = head[4] == 2
    order = "little" if head[5] == 1 else "big"
    if wide:
        if len(head) < 64:
            return False
        phoff, phentsize, phnum = (int.from_bytes(head[o : o + n], order) for o, n in ((32, 8), (54, 2), (56, 2)))
    else:
        phoff, phentsize, phnum = (int.from_bytes(head[o : o + n], order) for o, n in ((28, 4), (42, 2), (44, 2)))
    if not phoff or phentsize < 4 or not 0 < phnum <= 256:
        return False
    f.seek(phoff)
    table = f.read(phentsize * phnum)
    return any(int.from_bytes(table[i : i + 4], order) == 3 for i in range(0, len(table) - 3, phentsize))  # PT_INTERP


def is_appimage(path: Path) -> bool:
    """An AppImage: a Linux program in one file, offered whether or not it is marked executable, as a download leaves it
    unmarked; launching it marks it (`ensure_executable`)."""
    return sys.platform != "win32" and path.name.lower().endswith(".appimage") and _has_elf_header(path)


def _has_elf_header(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        with path.open("rb") as f:
            return f.read(4) == b"\x7fELF"
    except OSError:
        return False


def all_executables(install_dir: Path) -> list[Path]:
    """Every .exe under install_dir, outside the prefix, sorted by path: what `list_executables` leaves out too (settings
    tools, other launchers, redistributables), for running one by hand in the prefix."""
    found = []
    for dirpath, dirnames, filenames in os.walk(install_dir):
        if Path(dirpath) == install_dir:
            dirnames[:] = [d for d in dirnames if d not in (PREFIX_DIR, OLD_PREFIX_DIR)]
        found += [Path(dirpath) / name for name in filenames if name.lower().endswith(".exe")]
    return sorted((p for p in found if p.is_file()), key=lambda p: str(p.relative_to(install_dir)).lower())


FAUGUS_FLATPAK = "io.github.Faugus.faugus-launcher"
LAUNCHER_LABELS = {
    "faugus": "Faugus Launcher",  # see launcher_label for the Flatpak variant
    "umu": "umu-launcher",
    "proton": "Proton (system)",
    "wine": "Wine (system)",
    "native": "Run directly",
}


def _flatpak_has(app_id: str) -> bool:
    # Install directories first: cheap, and `flatpak info` can fail in a minimal environment.
    for root in (Path.home() / ".local/share/flatpak/app", Path("/var/lib/flatpak/app")):
        if (root / app_id).is_dir():
            return True
    if not shutil.which("flatpak"):
        return False
    return subprocess.run(["flatpak", "info", app_id], capture_output=True).returncode == 0


def faugus_invocation() -> tuple[list[str], str, bool] | None:
    """(runner command, umu-run path to put in the game command, is_flatpak)
    for the installed Faugus, preferring a native install over the Flatpak.

    The runner takes a whole shell-style command line (env vars + umu-run +
    exe), the same one Faugus builds for its own games."""
    # Faugus 2.x runs a command through `faugus-launcher --run`; older installs have a faugus-run binary.
    native = (["faugus-run"] if shutil.which("faugus-run") else None) or (
        ["faugus-launcher", "--run"] if shutil.which("faugus-launcher") else None
    )
    if native:
        umu = Path.home() / ".local/share/faugus-launcher/umu-run"
        return native, str(umu if umu.is_file() else shutil.which("umu-run") or umu), False
    if _flatpak_has(FAUGUS_FLATPAK):
        umu = Path.home() / ".var/app" / FAUGUS_FLATPAK / "data/faugus-launcher/umu-run"
        runner = ["flatpak", "run", "--command=/app/bin/faugus-launcher", FAUGUS_FLATPAK, "--run"]
        return runner, str(umu), True
    return None


def faugus_command() -> list[str] | None:
    inv = faugus_invocation()
    return inv[0] if inv else None


def launcher_label(name: str) -> str:
    if name == "faugus":
        inv = faugus_invocation()
        return "Faugus (Flatpak)" if inv and inv[2] else "Faugus Launcher"
    return LAUNCHER_LABELS[name]


def _natural(name: str) -> list:
    """A sort key that reads the numbers in a name as numbers, so GE-Proton10-1 comes after GE-Proton9-1."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def steam_roots() -> list[Path]:
    return [
        Path.home() / ".local/share/Steam",
        Path.home() / ".steam/steam",
        Path.home() / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    ]


def list_proton_builds() -> dict[str, Path]:
    """The Proton builds on this machine, by name (their folder's name), each with the `proton` script of it: the ones in
    Steam's library and in compatibilitytools.d (where Proton-GE and UMU-Proton are put too), newest name last."""
    found: dict[str, Path] = {}
    for root in steam_roots():
        for pattern in ("steamapps/common/Proton*/proton", "compatibilitytools.d/*/proton"):
            for script in root.glob(pattern):
                if script.is_file():
                    found.setdefault(script.parent.name, script)
    return {name: found[name] for name in sorted(found, key=_natural)}


def find_proton() -> Path | None:
    """Newest Proton found in Steam's library or compatibilitytools.d."""
    builds = list_proton_builds()
    return builds[next(reversed(builds))] if builds else None


def local_ge_proton() -> str | None:
    """The folder of the newest Proton-GE on this machine, which umu can use without fetching anything."""
    ge = [path for name, path in list_proton_builds().items() if protondl.is_ge(name)]
    return str(ge[-1].parent) if ge else None


def proton_install_root() -> Path:
    """Where a Proton build is put so Steam, Faugus and umu all find it."""
    return steam_roots()[0] / "compatibilitytools.d"


def resolve_proton(name: str | None, engine: str) -> tuple[str | None, str | None]:
    """The game's chosen Proton build for the engine that will run it, as (what to hand the engine, a problem to tell).
    Nothing chosen gives (None, None): the engine picks its own. A build on this machine is used from its folder; one
    that is not here (it is fetched when it is chosen, or before the game starts: `protondl`) is left to umu to fetch when
    it is a Proton-GE release and the engine is umu; for any other the engine's own pick is used and the problem says
    so. Faugus only checks that the build is there and shows a message when it is not, so it is never told one that is not."""
    if not name:
        return None, None
    if engine in ("wine", "native"):
        return None, f"{LAUNCHER_LABELS[engine]} has no Proton builds; {name} is not used"
    local = list_proton_builds().get(name)
    if local is not None:
        return (str(local) if engine == "proton" else str(local.parent)), None
    if engine == "umu" and protondl.is_ge(name):
        return name, None
    return None, f"Proton build {name} is not on this device; the launcher's own is used"


WINE_RUNNER_DIRS = (
    ".local/share/lutris/runners/wine",
    ".local/share/bottles/runners",
    ".var/app/com.usebottles.bottles/data/bottles/runners",
)


def wine_runners() -> dict[str, Path]:
    """The Wine builds on this machine besides the system's, by folder name, each with its `wine` program: the ones Lutris
    and Bottles keep, newest name last."""
    found: dict[str, Path] = {}
    for rel in WINE_RUNNER_DIRS:
        for program in (Path.home() / rel).glob("*/bin/wine"):
            if program.is_file():
                found.setdefault(program.parent.parent.name, program)
    return {name: found[name] for name in sorted(found, key=_natural)}


def system_wine_version() -> str | None:
    """What `wine --version` says (wine-9.0), or None when there is none or it does not answer."""
    program = shutil.which("wine")
    if not program:
        return None
    try:
        out = subprocess.run([program, "--version"], capture_output=True, text=True, timeout=5, env=host_environ())
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def resolve_wine(name: str | None) -> tuple[Path | None, str | None]:
    """The program of the game's chosen Wine build, as (path, a problem to tell); (None, None) for the system's."""
    if not name:
        return None, None
    program = wine_runners().get(name)
    if program is not None:
        return program, None
    return None, f"Wine build {name} is not on this device; the system's wine is used"


@dataclass(frozen=True)
class Version:
    """One of the versions an engine can run: `key` is what is kept for the game ("" is the engine's own pick), `here` that it
    is installed (else it is downloaded when chosen)."""

    key: str
    label: str
    here: bool = True


ENGINE_DEFAULTS = {
    "faugus": "Default (Faugus picks its own)",
    "umu": "Default (the latest Proton-GE)",
    "proton": "Default (the newest on this device)",
}


def engine_versions(engine: str | None, releases: list[str] = ()) -> list[Version]:
    """What the engine can run: for Faugus, umu and Proton the Proton builds on this device and the last Proton-GE of each major
    (`releases`) it can have downloaded; for Wine the system's and the builds Lutris and Bottles keep. Nothing for the rest."""
    if engine in ENGINE_DEFAULTS:
        local = list_proton_builds()
        out = [Version("", ENGINE_DEFAULTS[engine])]
        out += [Version(name, name) for name in reversed(local)]
        out += [Version(name, f"{name} (downloaded when chosen)", False) for name in reversed(releases) if name not in local]
        return out
    if engine == "wine":
        system = system_wine_version()
        out = [Version("", f"Default (the system's wine{f', {system}' if system else ''})")]
        return out + [Version(name, name) for name in reversed(wine_runners())]
    return []


def _default_version(engine: str) -> str:
    """What an engine runs when the game names no version, for a message."""
    if engine == "faugus":
        return "Faugus's own Proton"
    if engine == "umu":
        return "the latest Proton-GE"
    if engine == "proton":
        newest = find_proton()
        return newest.parent.name if newest else "the system's Proton"
    return "the system's wine"


def selection_problems(game: InstalledGame, preference: str = "auto") -> list[str]:
    """What the game was set to run under that this machine lacks (a choice made on another one, or by a launcher or build
    since removed), each as a sentence saying what is used instead."""
    if game.native or sys.platform == "win32":
        return []
    problems = []
    available = available_launchers()
    chosen = game.launcher if game.launcher and game.launcher != "auto" else None
    if chosen and chosen not in available:
        fallback = detect_launcher(preference)
        instead = launcher_label(fallback) if fallback else "none (no launcher is installed)"
        problems.append(f"The selected engine {launcher_label(chosen)} was not found, so the default {instead} is used")
    engine = detect_launcher(effective_launcher(game, preference))
    if engine in ENGINE_DEFAULTS and game.proton and resolve_proton(game.proton, engine)[0] is None:
        problems.append(f"The selected Proton build {game.proton} was not found, so the default {_default_version(engine)} is used")
    if engine == "wine" and game.wine and resolve_wine(game.wine)[0] is None:
        problems.append(f"The selected Wine build {game.wine} was not found, so the default {_default_version('wine')} is used")
    return problems


# Faugus first, then umu, Proton and Wine. PortProton (between Faugus and umu in the intended
# order) is not supported yet: it picks its own prefix by name and ignores a given path.
LAUNCHER_PRIORITY = ("faugus", "umu", "proton", "wine")

_known: list[str] | None = None  # the saved scan, once loaded (see ensure_scanned)


def scan_launchers() -> list[str]:
    """The launchers present on this machine, in order of preference."""
    if sys.platform == "win32":
        return ["native"]
    present = {
        "faugus": bool(faugus_command()),
        "umu": bool(shutil.which("umu-run")),
        "proton": find_proton() is not None,
        "wine": bool(shutil.which("wine")),
    }
    return [name for name in LAUNCHER_PRIORITY if present[name]]


def ensure_scanned(settings, rescan: bool = False) -> list[str]:
    """Put the saved list of launchers in use, scanning (and saving) first when none is saved, MOG
    was updated since, or `rescan` asks for it."""
    from mog_client.config import save_settings
    from mog_client.version import __version__

    global _known
    if rescan or not settings.launchers or settings.launchers_scanned_for != __version__:
        found = scan_launchers()
        if (found, __version__) != (settings.launchers, settings.launchers_scanned_for):
            settings.launchers, settings.launchers_scanned_for = found, __version__
            save_settings(settings)
    _known = list(settings.launchers)
    return _known


def available_launchers() -> list[str]:
    """Launchers usable on this machine, in default-preference order."""
    return list(_known) if _known is not None else scan_launchers()


def detect_launcher(preference: str = "auto") -> str | None:
    """The launcher to use: the preference if usable, else the first one found."""
    available = available_launchers()
    if preference in available:
        return preference
    return available[0] if available else None


def effective_launcher(game: InstalledGame, preference: str = "auto") -> str:
    """The game's own engine if it has one, else the one chosen in Settings."""
    return game.launcher if game.launcher and game.launcher != "auto" else preference


def umu_id(game: InstalledGame) -> str:
    """The `GAMEID` umu starts the game with. umu applies a game's protonfixes only under the id of umu's own database (`umu-zerozone`),
    so that is used when the game is in it; one that is not gets an id of its own, as umu needs one."""
    return umudb.find(game.name, game.executable) or f"umu-mog-{game.game_id}"


def pfx_dir(game: InstalledGame) -> Path:
    """The prefix MOG hands every engine: a `pfx` folder inside the game's own folder. What goes in
    it, and how, is up to the engine. A game added from outside MOG, or whose prefix was moved or pointed elsewhere from its
    Linux Options, keeps the prefix its record says, wherever it is."""
    if game.prefix and (game.imported or game.prefix_custom):
        return Path(game.prefix)
    return Path(game.install_dir) / PREFIX_DIR


def ensure_executable(path: str) -> None:
    """Give a script the executable bit it may have lost on the way (a download keeps no modes)."""
    try:
        mode = Path(path).stat().st_mode
        if not mode & 0o100:
            Path(path).chmod(mode | 0o755)
    except OSError:
        pass  # the launch itself will say so


PERMISSIONS_MARK = ".mog-permissions"  # in a game's folder once its programs have been given back their executable bit
_SHARED_LIBRARY = re.compile(r"\.so(\.\d+)*$", re.IGNORECASE)


def fix_native_permissions(install_dir: Path) -> int:
    """Give back the executable bit a download does not keep: to every program (an ELF file) and script (a `#!` file)
    under a Linux game's folder, whose start script runs them. Libraries need none. Returns how many were changed."""
    changed = 0
    for dirpath, dirnames, filenames in os.walk(install_dir):
        if Path(dirpath) == install_dir:
            dirnames[:] = [d for d in dirnames if d not in (PREFIX_DIR, OLD_PREFIX_DIR)]
        for name in filenames:
            if _SHARED_LIBRARY.search(name):
                continue
            path = os.path.join(dirpath, name)
            try:
                info = os.lstat(path)
                if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o100:
                    continue
                with open(path, "rb") as f:
                    head = f.read(4)
                if head == b"\x7fELF" or head[:2] == b"#!":
                    os.chmod(path, stat.S_IMODE(info.st_mode) | 0o755)
                    changed += 1
            except OSError:
                continue
    return changed


def ensure_native_permissions(install_dir: str) -> None:
    """Once per game folder: see to its programs' executable bits (see `fix_native_permissions`)."""
    mark = Path(install_dir) / PERMISSIONS_MARK
    if mark.exists() or not Path(install_dir).is_dir():
        return
    fix_native_permissions(Path(install_dir))
    try:
        mark.write_text("")
    except OSError:
        pass  # it is looked at again next time


def sandbox_env(game: InstalledGame) -> dict[str, str]:
    """For a game that runs in a Flatpak app's sandbox (itch's): the XDG folders of the app, so the game, started from here, finds
    the saves and settings it left when the app started it. Nothing while the app's folder is not there. For a game with its own XDG
    folders (`xdg_local`) the folders of its own folder, made now, as an empty folder is what a game that has saved nothing yet has."""
    if not game.in_sandbox:
        return {}
    from mog_client.saves.locations import sandbox_roots  # locations imports this module

    roots = sandbox_roots(game.in_sandbox)
    if game.xdg_local:
        for path in roots.values():
            path.mkdir(parents=True, exist_ok=True)
    elif not roots or not next(iter(roots.values())).parent.is_dir():
        return {}
    variables = {"xdg-config": "XDG_CONFIG_HOME", "xdg-data": "XDG_DATA_HOME", "xdg-state": "XDG_STATE_HOME"}
    return {variables[name]: str(path) for name, path in roots.items() if name in variables}


def _launcher_is_there(argv: list[str]) -> bool:
    """Whether the program that asks an external launcher to start a game is still where it was (an AppImage that was moved or
    deleted starts nothing: the game's own program is started then)."""
    return bool(argv) and (Path(argv[0]).is_file() or shutil.which(argv[0]) is not None)


def launch_command(
    game: InstalledGame,
    preference: str = "auto",
    require_umu: bool = True,
    program: str | None = None,
    args: tuple[str, ...] = (),
    offline: bool = False,
    proton_log: bool = False,
) -> tuple[list[str], dict[str, str]]:
    """Command + extra environment that runs the game's chosen executable, or, with `program` (winecfg, regedit), that
    program in the game's prefix through the same engine. `offline` keeps umu from looking for a newer Steam Linux Runtime
    (what makes it slow to start without internet); a launch script written for Steam or the desktop never passes it.
    `proton_log` has Proton write its own debug log (`steam-*.log`) into the game's folder, which `logsend` sends along."""
    if program is None and game.external_launch and _launcher_is_there(game.external_launch):
        # A game of an external launcher (Quiver, RecompLauncher) is started by that launcher, as it would from its own window: its
        # own way of running it (engine, prefix, arguments), and nothing it does not know about. Its arguments for the game are the
        # launcher's to keep; the variables among ours are set before it starts.
        try:
            return list(game.external_launch), launchargs.env(game.launch_args)
        except ValueError:
            raise RuntimeError("a launch argument of this game has a quote that is never closed: edit it and start the game again") from None
    if program is None and not game.executable:
        raise RuntimeError("no executable chosen for this game")
    user_env: dict[str, str] = {}  # the variables among the launch arguments: they are set before the game starts, not passed to it
    if program is None:
        try:
            args = (*launchargs.words(game.launch_args), *args)  # the game's own arguments come first, tag after tag
            user_env = launchargs.env(game.launch_args)
        except ValueError:  # a tag with a quote that is never closed (typed on the server's web page, say)
            raise RuntimeError("a launch argument of this game has a quote that is never closed: edit it and start the game again") from None
        if webgame.takes_over(game):  # MOG opens the game's page in a browser of its own (saves/runner.py, the GUI): the game must not
            args = (*args, game.web_no_open_arg)
    exe = program or game.executable
    if game.native and program is not None:
        raise RuntimeError("a Linux game runs as it is: it has no Wine prefix")
    if game.native:
        if game.executable.lower().endswith(".desktop"):  # an entry starts its Exec program; the entry itself is not run
            argv = desktop_argv(Path(game.executable))
            if not argv:
                raise RuntimeError("the desktop entry of this game has no Exec line to start it with")
        else:
            ensure_executable(game.executable)
            argv = [game.executable]
        if not game.imported:  # the folder of a game added from outside MOG is left as it is
            ensure_native_permissions(game.install_dir)  # the start script runs programs of its own, which a download left unmarked
        return [*argv, *args], {**sandbox_env(game), **user_env}  # a Linux program: no launcher, no prefix
    launcher = detect_launcher(effective_launcher(game, preference))
    if launcher is None:
        raise RuntimeError("no launcher found: install Faugus (Flatpak), umu-launcher, Proton or Wine")
    if launcher == "native":
        return [exe, *args], user_env
    prefix = pfx_dir(game)
    prefix.mkdir(parents=True, exist_ok=True)
    language = winetricks.locale_env(game.winetricks)  # the game's system language (LC_ALL and LANG), when it has one
    env = {"WINEPREFIX": str(prefix), "GAMEID": umu_id(game), **language, **user_env}  # the game's own variables have the last word
    if offline:
        env["UMU_RUNTIME_UPDATE"] = "0"  # read by umu and Faugus; Wine and Proton return their own env below
    if proton_log and program is None and launcher in ("faugus", "umu", "proton"):
        env.update(PROTON_LOG="1", PROTON_LOG_DIR=str(game.install_dir))  # a folder the engine can write to: the prefix is in it
    build, _problem = resolve_proton(game.proton, launcher)
    if offline and launcher == "umu" and not (build and Path(build).is_dir()):
        build = local_ge_proton() or build  # "GE-Proton" or a release not here would send umu looking for it online
    if program == "winetricks" and launcher in ("wine", "proton"):
        return _winetricks_command(game, launcher, prefix, build, args)
    if launcher == "wine":
        program, _problem = resolve_wine(game.wine)
        return [str(program or "wine"), exe, *args], {"WINEPREFIX": str(prefix), **language, **user_env}
    if launcher == "proton":
        proton = Path(build) if build else find_proton()
        steam_root = next(
            str(p.parent) for p in proton.parents if p.name in ("steamapps", "compatibilitytools.d")
        )
        return [str(proton), "run", exe, *args], {
            "STEAM_COMPAT_DATA_PATH": str(prefix),
            "STEAM_COMPAT_CLIENT_INSTALL_PATH": steam_root,
            **language,
            **{k: v for k, v in env.items() if k.startswith("PROTON_LOG")},
            **user_env,
        }
    if launcher == "faugus":
        if eaten := faugus_takes_as_env(args):
            raise RuntimeError(
                f"Faugus would take {', '.join(eaten)} for environment variables, so {Path(exe).name} would not get them: "
                "choose umu-launcher or Proton as the game's engine to use them"
            )
        runner, umu_path, _ = faugus_invocation()
        if require_umu and not Path(umu_path).is_file() and not shutil.which("umu-run"):
            raise RuntimeError("open Faugus once so it can download umu-run, then try again")
        if build:  # without one Faugus picks the Proton build itself
            env["PROTONPATH"] = build
        inline = "".join(f"{k}={shlex.quote(v)} " for k, v in env.items())
        tail = " ".join(shlex.quote(a) for a in (exe, *args))
        return [*runner, f"{inline}{shlex.quote(umu_path)} {tail}"], {}
    return ["umu-run", exe, *args], {**env, "PROTONPATH": build or "GE-Proton"}


def faugus_takes_as_env(args) -> list[str]:
    """The arguments Faugus would take out of the command as environment variables: any word `name=value` whose name could
    be a variable (`vd=1280x1024` too), wherever it is. winetricks, given none of its verbs, opens its own window."""
    return [a for a in args if "=" in a and a.split("=", 1)[0].isidentifier()]


def _winetricks_command(
    game: InstalledGame, launcher: str, prefix: Path, build: str | None, args: tuple[str, ...]
) -> tuple[list[str], dict[str, str]]:
    """winetricks run on the game's prefix: Wine's own, or, for Proton, with the build's wine and the prefix it keeps one level
    down (what protontricks does). umu and Faugus take `winetricks` as the program like any other, so they do not come here."""
    if not shutil.which("winetricks"):
        raise RuntimeError("winetricks is not installed: install it from your distribution, then try again")
    if launcher == "wine":
        runner, _problem = resolve_wine(game.wine)
        env = {"WINEPREFIX": str(prefix)}
        if runner is not None:
            env["WINE"] = str(runner)
        return ["winetricks", *args], env
    proton = Path(build) if build else find_proton()
    if proton is None:
        raise RuntimeError("no Proton build found to run winetricks with")
    wine = next((p for p in (proton.parent / "files/bin/wine", proton.parent / "dist/bin/wine") if p.is_file()), None)
    if wine is None:
        raise RuntimeError(f"{proton.parent.name} has no wine to run winetricks with")
    real_prefix = prefix / "pfx" if (prefix / "pfx").is_dir() else prefix
    return ["winetricks", *args], {"WINEPREFIX": str(real_prefix), "WINE": str(wine)}


# What a bundled build (PyInstaller, AppImage) puts in the environment for its own libraries and
# Python; a launcher started from here must not inherit it (flatpak and Faugus would load the
# bundled libraries instead of the system's and fail without a word).
_BUNDLE_ENV = (
    "PYTHONHOME",
    "PYTHONPATH",
    "QT_PLUGIN_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "QML2_IMPORT_PATH",
    "QML_IMPORT_PATH",
    "_MEIPASS2",
    "PYINSTALLER_RESET_ENVIRONMENT",
)


def _bundle_roots() -> tuple[str, ...]:
    """Where this build's own libraries live: the PyInstaller directory, the AppImage mount and any other
    AppImage mount (an earlier instance of this client, before an update restarted it)."""
    roots = [os.environ.get("APPDIR"), getattr(sys, "_MEIPASS", None)]
    if getattr(sys, "frozen", False):
        roots.append(str(Path(sys.executable).resolve().parent))
    return tuple(r.rstrip("/") for r in roots if r)


def _outside_bundle(path_list: str) -> str:
    roots = _bundle_roots()
    keep = [
        p
        for p in path_list.split(":")
        if p and not re.match(r"/tmp/\.mount_[^/]+(/|$)", p) and not any(p == r or p.startswith(r + "/") for r in roots)
    ]
    return ":".join(keep)


def host_environ() -> dict[str, str]:
    """This process's environment as the host system's programs should see it."""
    env = dict(os.environ)
    original = env.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is not None:
        env["LD_LIBRARY_PATH"] = original
    elif getattr(sys, "frozen", False):
        env.pop("LD_LIBRARY_PATH", None)
    # A restart after an update hands the old bundle's directories on as the "original" path.
    if env.get("LD_LIBRARY_PATH"):
        env["LD_LIBRARY_PATH"] = _outside_bundle(env["LD_LIBRARY_PATH"])
    if not env.get("LD_LIBRARY_PATH"):
        env.pop("LD_LIBRARY_PATH", None)
    for key in _BUNDLE_ENV:
        env.pop(key, None)
    return env


def proton_log_requested() -> bool:
    """Whether to have Proton write its debug log for the games started from here: the variable MOG_PROTON_LOG, or an empty
    file `proton-log` in the data folder (for a client started from Steam, where there is no variable to set). Off by default:
    the log is large and slows a game down."""
    return bool(os.environ.get("MOG_PROTON_LOG")) or (data_dir() / "proton-log").exists()


def launch_log_path(game: InstalledGame) -> Path:
    return data_dir() / "logs" / f"launch-{game.game_id}.log"


def _spawn(
    game: InstalledGame, cmd: list[str], extra: dict[str, str], log_path: Path, cwd: Path | None = None
) -> subprocess.Popen:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w") as log:
        log.write(f"$ {shlex.join(cmd)}\n")
        log.flush()
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd or Path(game.executable).parent),
            env={**host_environ(), **extra},
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    proc.log_path = log_path  # type: ignore[attr-defined]
    return proc


def launch(game: InstalledGame, preference: str = "auto") -> subprocess.Popen:
    """Start the game through its launcher, detached, with the launcher's output in a log file."""
    cmd, extra = launch_command(game, preference, offline=connectivity.is_offline(), proton_log=proton_log_requested())
    return _spawn(game, cmd, extra, launch_log_path(game))


def start_tool(
    game: InstalledGame, preference: str, program: str, args: tuple[str, ...] = (), cwd: Path | None = None
) -> subprocess.Popen:
    """Start a Wine program (winecfg, regedit, or any .exe given by its path) in the game's prefix through the game's
    engine, logged apart from the game; it runs in `cwd`, else in the game executable's folder."""
    cmd, extra = launch_command(game, preference, program=program, args=args, offline=connectivity.is_offline())
    return _spawn(game, cmd, extra, data_dir() / "logs" / f"tool-{game.game_id}.log", cwd)


def launch_failure(proc: subprocess.Popen, lines: int = 3) -> str | None:
    """Why a launcher that already exited with an error gave up, from the end of its log; None while it runs or on a clean exit."""
    code = proc.poll()
    if code is None or code == 0:
        return None
    log_path = getattr(proc, "log_path", None)
    tail = ""
    if log_path and Path(log_path).is_file():
        text = [ln for ln in Path(log_path).read_text(errors="replace").splitlines() if ln.strip()]
        tail = " | ".join(text[1:][-lines:])  # the first line is the command itself
    where = f" (log: {log_path})" if log_path else ""
    return f"The launcher exited with code {code}: {tail or 'no output'}{where}"


def client_command() -> str:
    """Absolute path that re-launches this client, used as the Exec of shortcuts.

    A packaged build must point at the file the user keeps (the AppImage or
    the exe), not at the temporary directory it unpacks itself into."""
    if os.environ.get("APPIMAGE"):
        return os.environ["APPIMAGE"]
    if getattr(sys, "frozen", False):
        return sys.executable
    return shutil.which("mog") or str(Path(sys.argv[0]).resolve())


def client_pointer_path() -> Path:
    return config_dir() / "client-path"


def remember_client() -> None:
    """Write where this client is into a file the launch scripts read, so moving or renaming the
    AppImage or exe only needs one start from the new place."""
    command = client_command()
    path = client_pointer_path()
    try:
        if not path.is_file() or path.read_text().strip() != command:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(command + "\n")
    except OSError:
        pass  # the scripts fall back to the path they were written with


def standalone_command(game: InstalledGame, preference: str = "auto") -> list[str]:
    """The whole command that starts the game by itself, environment included (through `env`),
    for shortcuts that must work without MOG. Faugus fetches its own umu-run on first use, so
    that file need not exist yet."""
    cmd, extra = launch_command(game, preference, require_umu=False)
    resolved = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]
    if not extra:
        return resolved
    return [shutil.which("env") or "/usr/bin/env", *(f"{k}={v}" for k, v in extra.items()), *resolved]


def entry_stem(game: InstalledGame) -> str:
    return safe_dirname(game.name)


def entries_dir(game: InstalledGame) -> Path:
    """Where the launch files of a game added from outside MOG are kept: its own folder belongs to another program, which
    may rewrite or clean it."""
    return data_dir() / "imports" / str(game.game_id)


def _in_game_folder(game: InstalledGame, name: str) -> Path:
    return (entries_dir(game) if game.imported else Path(game.install_dir)) / name


def launch_script_path(game: InstalledGame) -> Path:
    return _in_game_folder(game, f"{entry_stem(game)}.sh")


def desktop_file_path(game: InstalledGame) -> Path:
    return _in_game_folder(game, f"{entry_stem(game)}.desktop")


def steam_import_path(game: InstalledGame) -> Path:
    """The `.desktop` file Steam is asked to import the game from (see steam.add_through_steam); a file of its own, so
    it is there whether or not the user wanted a desktop entry."""
    return _in_game_folder(game, ".mog-steam.desktop")


def shortcut_lnk_path(game: InstalledGame) -> Path:
    return _in_game_folder(game, f"{entry_stem(game)}.lnk")


def directory_file_path(game: InstalledGame) -> Path:
    return _in_game_folder(game, ".directory")


def icon_path(game: InstalledGame) -> Path:
    return _in_game_folder(game, ".mog-icon")


def menu_entry_path(game: InstalledGame) -> Path:
    return desktop_entries_dir() / f"mog-{game.game_id}.desktop"


def write_launch_script(game: InstalledGame, preference: str = "auto") -> str:
    """A small shell script holding the command that starts the game, and return its path.
    The desktop entry and the Steam shortcut both run this script (it execs the launcher, so
    Steam still tracks the game), so changing the game's engine means rewriting one file and
    touching neither of them. It needs nothing from MOG to run."""
    argv = standalone_command(game, preference)
    path = launch_script_path(game)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = detect_launcher(effective_launcher(game, preference)) or "?"
    # The save-sync hooks run only when the client is still there, and decide for themselves whether
    # this game syncs; the exec stays, so whatever started the script tracks the game.
    path.write_text(
        "#!/bin/sh\n"
        f"# {game.name.replace(chr(10), ' ')}: started through {engine}. {MOG_SCRIPT_MARK} and rewritten\n"
        "# when the game's launcher is changed there; it does not need MOG to run.\n"
        f"cd {shlex.quote(str(Path(game.executable).parent))} || exit 1\n"
        'MOG=$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/mog-client/client-path" 2>/dev/null)\n'
        f'[ -x "$MOG" ] || MOG={shlex.quote(client_command())}\n'
        '[ -x "$MOG" ] || MOG=$(command -v mog || command -v mog-client)\n'
        'if [ -x "$MOG" ]; then\n'
        f'  "$MOG" --save-pre {game.game_id} >/dev/null 2>&1\n'
        f'  "$MOG" --save-watch {game.game_id} >/dev/null 2>&1 &\n'
        "fi\n"
        f"exec {shlex.join(argv)}\n"
    )
    path.chmod(0o755)
    return str(path)


def launch_cmd_path(game: InstalledGame) -> Path:
    return _in_game_folder(game, f"{entry_stem(game)}.cmd")


def _cmd_quote(value: str | Path) -> str:
    return '"' + str(value).replace("%", "%%") + '"'


def launch_cmd_text(game: InstalledGame, client: str) -> str:
    """The Windows twin of the launch script: restore, run the game and wait for it, then back the saves up
    (a batch file keeps running after the game, which a shell script that execs cannot). The client is looked up
    like the script does; without it the game just starts."""
    pointer = r"%APPDATA%\mog-client\client-path"
    exe = Path(game.executable)
    lines = [
        "@echo off",
        f"rem {game.name.replace(chr(10), ' ')}: written by MOG; it does not need MOG to run.",
        'set "MOG="',
        f'if exist "{pointer}" set /p MOG=<"{pointer}"',
        f'if not exist "%MOG%" set "MOG={client.replace("%", "%%")}"',
        'if not exist "%MOG%" set "MOG="',
        f"cd /d {_cmd_quote(exe.parent)}",
        f'if defined MOG "%MOG%" --save-pre {game.game_id} >nul 2>&1',
        f'start /wait "" {_cmd_quote(exe)}',
        f'if defined MOG "%MOG%" --save-sync {game.game_id} --window >nul 2>&1',
    ]
    return "\r\n".join(lines) + "\r\n"


def write_launch_cmd(game: InstalledGame) -> str:
    path = launch_cmd_path(game)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(launch_cmd_text(game, client_command()).encode("utf-8"))
    return str(path)


def entry_command(game: InstalledGame, preference: str = "auto") -> list[str]:
    """What a desktop or Steam entry runs: the game's launch script (a batch file on Windows)."""
    if sys.platform == "win32":
        return [write_launch_cmd(game)]
    return [write_launch_script(game, preference)]


def desktop_exec(argv: list[str]) -> str:
    """argv as the Exec line of a desktop entry: arguments quoted per the Desktop Entry spec."""

    def quote(arg: str) -> str:
        arg = arg.replace("%", "%%")
        if arg and not re.search(r'[\s"\'\\><~|&;$*?#()`]', arg):
            return arg
        escaped = re.sub(r'(["`$\\])', r"\\\1", arg)
        return f'"{escaped}"'

    return " ".join(quote(a) for a in argv)


def desktop_entries_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "Microsoft/Windows/Start Menu/Programs/MOG"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "applications"


def desktop_folder() -> Path:
    """The user's desktop folder: XDG's (`user-dirs.dirs`), else ~/Desktop."""
    if sys.platform != "win32":
        dirs = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "user-dirs.dirs"
        try:
            for line in dirs.read_text().splitlines():
                if line.startswith("XDG_DESKTOP_DIR="):
                    value = line.split("=", 1)[1].strip().strip('"').replace("$HOME", str(Path.home()))
                    if value:
                        return Path(value)
        except OSError:
            pass
    return Path.home() / "Desktop"


def desktop_shortcut_path(game: InstalledGame) -> Path:
    suffix = ".lnk" if sys.platform == "win32" else ".desktop"
    return desktop_folder() / f"{entry_stem(game)}{suffix}"


def create_desktop_shortcut(game: InstalledGame) -> str:
    """A copy of the game's entry (the one next to its files; make that first) on the desktop. A copy and not a
    link: desktops only offer to launch a file that is really there, and some ask once to trust it."""
    source = shortcut_lnk_path(game) if sys.platform == "win32" else desktop_file_path(game)
    target = desktop_shortcut_path(game)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    if sys.platform != "win32":
        target.chmod(0o755)
        if gio := shutil.which("gio"):  # GNOME keeps launchers it was not told to trust from running
            subprocess.run([gio, "set", str(target), "metadata::trusted", "true"], capture_output=True, check=False)
    return str(target)


def write_desktop_file(path: Path, game: InstalledGame, command: list[str], icon: Path | None = None) -> None:
    """A `.desktop` file that starts the game with `command`."""
    icon = icon or (icon_path(game) if icon_path(game).is_file() else None)
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={game.name.replace(chr(10), ' ')}",
        f"Exec={desktop_exec(command)}",
        f"Path={Path(game.executable).parent}",
        "Categories=Game;",
        "Terminal=false",
    ]
    if icon:
        lines.append(f"Icon={icon}")
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o755)


def create_desktop_entry(game: InstalledGame, icon: Path | None = None, preference: str = "auto") -> str | None:
    """The game's entry point next to its files: a `.desktop` that starts the game through its launch
    script (not through MOG), with a symlink to it in the applications menu; on Windows a `.lnk`
    to the game's batch file. Returns the path to record (the menu symlink, or the `.lnk`)."""
    if sys.platform == "win32":
        create_windows_shortcut(
            shortcut_lnk_path(game), write_launch_cmd(game), str(Path(game.executable).parent), icon=game.executable
        )
        return str(shortcut_lnk_path(game))
    desktop = desktop_file_path(game)
    desktop.parent.mkdir(parents=True, exist_ok=True)
    write_desktop_file(desktop, game, entry_command(game, preference), icon)
    menu = menu_entry_path(game)
    menu.parent.mkdir(parents=True, exist_ok=True)
    if menu.is_symlink() or menu.exists():
        menu.unlink()
    menu.symlink_to(desktop)
    return str(menu)


def write_directory_file(game: InstalledGame) -> None:
    """Give the game's folder its icon in file managers that read `.directory` (KDE's); no icon, no file."""
    if sys.platform == "win32" or game.imported:  # the folder of a game added from outside MOG is left as it is
        return
    path, icon = directory_file_path(game), icon_path(game)
    if icon.is_file():
        path.write_text(f"[Desktop Entry]\nIcon={icon}\n")
    else:
        path.unlink(missing_ok=True)


def windows_shortcut_script(lnk: Path, target: str, workdir: str, icon: str | None = None) -> str:
    """The PowerShell that makes a `.lnk` (WScript.Shell is the only stock way to write one). The window is
    minimized: a batch file target would otherwise flash a console."""

    def quote(value) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    return ";".join(
        [
            f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({quote(lnk)})",
            f"$s.TargetPath={quote(target)}",
            f"$s.WorkingDirectory={quote(workdir)}",
            "$s.WindowStyle=7",
            *([f"$s.IconLocation={quote(icon + ',0')}"] if icon else []),
            "$s.Save()",
        ]
    )


def create_windows_shortcut(lnk: Path, target: str, workdir: str, icon: str | None = None) -> None:
    lnk.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", windows_shortcut_script(lnk, target, workdir, icon)],
            check=True,
            capture_output=True,
            creationflags=0x08000000 if sys.platform == "win32" else 0,  # no console window
        )
    except (OSError, subprocess.CalledProcessError) as e:
        raise RuntimeError(f"could not create the shortcut {lnk}: {e}") from e


def remove_entry_files(game: InstalledGame) -> None:
    """Delete what MOG generated for the game: its script, entries, folder icon and menu link."""
    for path in (
        launch_script_path(game),
        launch_cmd_path(game),
        desktop_file_path(game),
        steam_import_path(game),
        shortcut_lnk_path(game),
        directory_file_path(game),
        menu_entry_path(game),
        *([Path(game.desktop_entry)] if game.desktop_entry else []),
        *([Path(game.desktop_shortcut)] if game.desktop_shortcut else []),
    ):
        path.unlink(missing_ok=True)
