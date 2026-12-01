"""External launchers: programs that install and update games on their own (Quiver, RecompLauncher...). MOG lists what they
installed as one library (External Launchers), starts the games, gives them Steam shortcuts and syncs only their saves.

Adding a launcher is one module here that exports a `LAUNCHER` (see `base.Launcher`), and a test: the modules of this package are found
by themselves. Removing one is deleting both: the records its games made stay as folders that are not connected, and its settings are
ignored. Nothing else in the client names a launcher.
"""

from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path

from mog_client import logstore
from mog_client.external.base import LIBRARY_ID, LIBRARY_NAME, ExternalGame, Launcher, is_virtual, port_key, standin, virtual_id


def _discover() -> dict[str, Launcher]:
    """Every module of this package that exports a `LAUNCHER`, by its key, in the order of their names. The packaged app only holds
    the modules it was told to (the build scripts pass `--collect-submodules mog_client.external`), since nothing imports them by name."""
    found: dict[str, Launcher] = {}
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda i: i.name):
        if info.name.startswith("_") or info.name == "base":
            continue
        try:
            launcher: Launcher = importlib.import_module(f"{__name__}.{info.name}").LAUNCHER
        except Exception as e:  # noqa: BLE001 - one launcher that does not load must not take the others (or the app) with it
            logstore.warning(f"The external launcher {info.name} could not be loaded: {e}")
            continue
        if launcher.key in found:
            raise ValueError(f"two external launchers share the key {launcher.key}")
        found[launcher.key] = launcher
    return found


LAUNCHERS: dict[str, Launcher] = _discover()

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
