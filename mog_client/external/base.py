"""What every external launcher shares (Qt-free): the game it lists and the descriptor each launcher module exports.

An external launcher (Quiver, RecompLauncher...) installs and updates games on its own; MOG lists them as a library, starts
them, gives them Steam shortcuts and syncs only their save places. A launcher is one module of this package that exports a
`LAUNCHER`; `external/__init__.py` lists the modules. Nothing else in the client names a launcher.
"""

from __future__ import annotations

import json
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
    # The game it is a port of, when the launcher says: its name and its IGDB id. The server files the port under that title.
    title: str = ""
    igdb_id: int | None = None

    @property
    def present(self) -> bool:
        return self.folder.is_dir()

    @property
    def port(self) -> dict:
        """What the server keeps on a save made by this game, so a restore can tell one port's saves from another's."""
        return {"launcher": self.launcher, "port_id": self.id, "port_name": self.name, "version": self.version}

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
    return {
        "id": virtual_id(game.launcher, game.id),
        "name": game.name,
        "fs_name": game.name,
        "library_id": LIBRARY_ID,
        "igdb_id": None,
        "external": game.launcher,
        "external_id": game.id,
        "summary": game.description or None,
        "cover_path": game.cover or None,
    }
