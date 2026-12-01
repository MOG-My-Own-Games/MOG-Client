"""What every external launcher shares (Qt-free): the game it lists and the descriptor each launcher module exports.

An external launcher (Quiver, RecompLauncher...) installs and updates games on its own; MOG lists them as a library, starts
them, gives them Steam shortcuts and syncs only their save places. A launcher is one module of this package that exports a
`LAUNCHER`; `external/__init__.py` lists the modules. Nothing else in the client names a launcher.
"""

from __future__ import annotations

import json
import re
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


# The games of every external launcher are one library in the sidebar. Negative, so it never meets a server's. It is the id Quiver's
# own library had before there were more launchers, so the library a person had chosen is still the one chosen.
LIBRARY_ID = -1
LIBRARY_NAME = "External Launchers"


@dataclass
class ExternalGame:
    launcher: str  # the key of the launcher that installed it
    id: str  # the launcher's own id for it (`github:owner/repo`, `recompia`)
    # The game's own name ("The Legend of Zelda: Ocarina of Time"): what the person sees, what its entry on the server is called. The
    # port's name ("Hookshot") is `port_name`; both are what the launcher says, never made from one another.
    name: str
    folder: Path  # where the game is
    executable: Path | None
    version: str = ""
    cover: str = ""
    description: str = ""
    # "windows" when the launcher starts it with Wine or Proton (a .exe on Linux, or any game on Windows), else "linux"
    target: str = "linux"
    prefix: Path | None = None
    keys: list[str] = field(default_factory=list)  # where its saves are, when known
    # The same places as the launcher names them, a pattern kept as one (`game/data/*.raw`): what goes on the server's whitelist of the
    # game. `keys` holds the files such a pattern matches now, which is what is taken. Empty when it is the same as `keys`.
    rules: list[str] = field(default_factory=list)
    port_name: str = ""
    # The command that asks the launcher to start this game (`recomplauncher --play id`), so the launcher does it its own way and
    # the game is never run from its program behind the launcher's back. Empty when the launcher's own program was not found: the
    # game's program is then started as before.
    launch: list[str] = field(default_factory=list)
    # The IGDB id of the game, when the launcher says (the server files the port under that game's title).
    igdb_id: int | None = None

    @property
    def present(self) -> bool:
        return self.folder.is_dir()

    @property
    def port(self) -> dict:
        """What the server keeps on a save made by this game, so a restore can tell one port's saves from another's."""
        return {"launcher": self.launcher, "port_id": self.id, "port_name": self.port_label, "version": self.version}

    @property
    def port_label(self) -> str:
        """The port's own name; the game's when the launcher gives only one."""
        return self.port_name or self.name

    @property
    def port_key(self) -> str:
        """The server's name for this port (`GameImportForm.port`): the same on every machine, whatever the port is called there."""
        return port_key(self.launcher, self.id)


def port_key(launcher: str, game_id: str) -> str:
    return f"{launcher}:{game_id}".lower()


@dataclass(frozen=True)
class Launcher:
    key: str  # persisted in the settings and the records: never changed, never given to another launcher
    name: str  # what the person sees
    find: Callable[[str], Path | None]  # the data folder: the one the user picked, else the first usual place that has one
    installed: Callable[[Path], list[ExternalGame]]
    toggle_help: str  # under the library switch in the settings
    offer_text: str  # the question asked once when the launcher is found
    folder_help: str  # under the data folder button
    folder_missing: str  # when the folder picked has no data of the launcher ("{path}" is replaced)
    folder_prompt: str  # on the folder picker

    @property
    def status_text(self) -> str:
        """What the game's page says of a game it installed."""
        return f"Installed by {self.name}"

    @property
    def not_found_text(self) -> str:
        return f"{self.name} was not found on this computer."


def desktop_programs(*words: str) -> list[Path]:
    """The programs the menu entries of an application name, for those whose file name has one of `words` (any case): what its
    `Exec=` line starts, when that is a file. How an AppImage or a package shows where it is."""
    from mog_client.launcher import desktop_argv  # the launcher module reaches back into this package

    found: list[Path] = []
    roots = [Path.home() / ".local" / "share" / "applications", Path("/usr/share/applications"), Path("/usr/local/share/applications")]
    for root in roots:
        try:
            entries = sorted(root.glob("*.desktop"))
        except OSError:
            continue
        for entry in entries:
            if not any(word in entry.name.lower() for word in words):
                continue
            argv = desktop_argv(entry)
            if argv and Path(argv[0]).is_absolute() and Path(argv[0]).is_file():
                found.append(Path(argv[0]))
    return list(dict.fromkeys(found))


def read_json(path: Path, default):
    """A launcher's own file: missing or unreadable is the default (its files are not ours, so nothing here is fatal)."""
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))  # some write a byte order mark
    except (OSError, ValueError):
        return default


def virtual_id(launcher: str, game_id: str) -> int:
    """The id a game has in the library list until it has an entry on the server: negative, so it never meets a server's. Made from
    the launcher too, so two launchers that name a game alike do not share an id."""
    return -(zlib.crc32(f"{launcher}\0{game_id}".encode()) % 2_000_000_000) - 2


def is_virtual(game_id: int) -> bool:
    return game_id < 0


def standin(game: ExternalGame) -> dict:
    """The library entry of an external game that has no record here yet (it gets one when it is first started from MOG)."""
    # Ports of one game are versions of one title, as on the server: its key when the IGDB id is known (the same one the server
    # gives the original game), else made from the name, so they group before any of them has an entry there.
    squashed = re.sub(r"[^a-z0-9]+", "", game.name.lower())
    return {
        "id": virtual_id(game.launcher, game.id),
        "name": game.name,
        "fs_name": game.port_label,
        "library_id": LIBRARY_ID,
        "igdb_id": game.igdb_id,
        "title_key": f"igdb:{game.igdb_id}" if game.igdb_id else f"ext:{squashed}",
        "external": game.launcher,
        "external_id": game.id,
        "summary": game.description or None,
        "cover_path": game.cover or None,
    }
