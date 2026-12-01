"""External launchers: programs that install and update games on their own (Quiver, RecompLauncher...). MOG lists what they
installed as one library (External Launchers), starts the games, gives them Steam shortcuts and syncs only their saves.

Adding a launcher is one module here that exports a `LAUNCHER` (see `base.Launcher`), its name in `_MODULES`, and a test.
Removing one is deleting both: the records its games made stay as folders that are not connected, and its settings are ignored.
Nothing else in the client names a launcher.
"""

from __future__ import annotations

import importlib
from pathlib import Path

from mog_client.external.base import LIBRARY_ID, LIBRARY_NAME, ExternalGame, Launcher, is_virtual, port_key, standin, virtual_id

# Listed by hand, not looked for: the packaged app (PyInstaller) only holds the modules that something imports.
_MODULES = ("quiver", "recomp")

LAUNCHERS: dict[str, Launcher] = {}
for _name in _MODULES:
    _launcher: Launcher = importlib.import_module(f"mog_client.external.{_name}").LAUNCHER
    if _launcher.key in LAUNCHERS:
        raise ValueError(f"two external launchers share the key {_launcher.key}")
    LAUNCHERS[_launcher.key] = _launcher

__all__ = [
    "LAUNCHERS",
    "LIBRARY_ID",
    "LIBRARY_NAME",
    "ExternalGame",
    "Launcher",
    "is_virtual",
    "managed_by_mog",
    "port_key",
    "standin",
    "virtual_id",
]


def managed_by_mog(game: ExternalGame, install_dirs: list[str], imports: Path) -> bool:
    """Whether a launcher's game is a folder MOG keeps itself (one MOG installed, or its folder for a game added from outside): such a
    game is MOG's already and listing it again would make two entries of one folder."""
    folder = game.folder.resolve()
    if folder == imports.resolve() or imports.resolve() in folder.parents:
        return True
    return any(Path(d).resolve() == folder for d in install_dirs if d)
