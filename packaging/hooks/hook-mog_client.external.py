"""Every module of `mog_client.external` goes into the packaged app: they are found at run time by scanning the package (a new
launcher is just a new file there), which PyInstaller's analysis of imports cannot see. The list is read from the folder itself:
`collect_submodules` imports the package in a process that does not see this source tree."""

from pathlib import Path

_FOLDER = Path(__file__).resolve().parents[2] / "mog_client" / "external"
hiddenimports = [f"mog_client.external.{path.stem}" for path in sorted(_FOLDER.glob("[!_]*.py"))]
