<p align="center"><img src="docs/logo.png" width="220" alt="MOG Client" /></p>

# MOG Client

**[Official website: mog-my-own-games.github.io](https://mog-my-own-games.github.io/)**

CLI client for [MOG-Server](https://github.com/MOG-My-Own-Games/MOG-Server).  
Part of [MOG - My Own Games](https://github.com/MOG-My-Own-Games).

Developed through **Human-Directed Agentic Engineering**.

The CLI is pure stdlib Python. The GUI (Qt, controller-friendly, Steam Deck ready) requires the `gui` extra.

**Beta, provided as is.** MOG Client is currently in beta and may contain bugs. Always maintain independent backups of your save files in addition to those managed by MOG. The development team assumes no responsibility for data loss or damage. The software is provided as is, without warranty of any kind.

**Windows is untested.** The Windows executable is built with every release, but has not yet been tested by the development team. If you run MOG Client on Windows, please [let us know how it went](https://github.com/MOG-My-Own-Games/MOG-Client/issues). We are looking for testers!

## What it does

- Lists the games on your MOG-Server, installs them (resumable, streamed while the server installs) and keeps them up to date
  with a repair check.
- Makes a desktop entry and a Steam shortcut for each game, with the server's artwork. They run the game straight through
  Faugus Launcher, umu, Proton or Wine (or directly on Windows) and keep working without the client.
- Backs your saves up to the server and brings them to your other machines.
- Shows the native ports that [Quiver Launcher](https://quiverlauncher.com) and
  [Recomp Launcher](https://github.com/elripalda/RecompLauncher) installed on the computer as one library, External Launchers. The
  launchers keep installing and updating them; MOG starts them, gives them Steam shortcuts and syncs only their saves, saying
  which port made each one.
- Runs a game's installers and patches in a chosen order, and sends or takes the mods, patches and DLC of a game as addons kept
  on the server, never mistaken for saves. It is not a mod manager: for load order and conflicts use dedicated software such
  as Amethyst Mod Manager.
- Fully usable with a controller, on a Steam Deck included.

## Install

```bash
pip install -e '.[gui]'   # or plain `pip install -e .` for the CLI only
```

Or take the AppImage (Linux) or the exe (Windows) from the releases page.

## GUI

```bash
mog
```

The first start walks you through the server, where games go, saves and Steam.

- [Using the client](docs/GUI.md): library, a game's page and Options, window, controller, Settings, logs.
- [Installing games](docs/INSTALLING.md): the install flow, install folders, archives without an installer, Linux games,
  installing from the web UI.
- [Save sync](docs/SAVES.md): what is backed up, when, and what the logs say.
- [Steam](docs/STEAM.md): accounts, shortcuts and the first-start guide.
- [External launchers](docs/GUI.md#the-library): their games as a library, and how their saves are kept (see also
  [Games an external launcher keeps up to date](docs/SAVES.md#games-an-external-launcher-keeps-up-to-date) and
  [Where a save came from](docs/SAVES.md#where-a-save-came-from)).

## CLI

```bash
mog --base http://localhost:5000 --user admin --pass <password> \
    --game-id 1 --out ./my-game
```

Starts (or resumes) the install for game 1 on that server and streams the result into `./my-game` as it's written, with no
need to wait for the install to finish. Run `mog --help` for every option (`--auto-mode`, `--cancel`, `--clear`,
`--extract-only`, ...).

## Releases

Every push to `main` runs `.github/workflows/release.yml`. It computes the
version with `scripts/version.py` (from conventional commits and the branch name), builds
a Linux AppImage and a Windows exe and attaches them (plus `SHA256SUMS.txt`)
to a release tagged `v<version>` (a pre-release on a branch other than `main`). The version is embedded in the
build (shown in Settings) but not in the file names. The body of the release lists what changed since the previous one,
under *Changes* and *Fixes* (see [docs/RELEASING.md](docs/RELEASING.md)); the same notes are bundled into the build, and the
About page's *Changelog* tab shows them, once after an update.

## Updates

AppImage and exe builds check the latest published release at startup and
offer to update (Settings has a "Check for updates at startup" flag, on by default, and a "Check now" button): the new file is downloaded, verified against the release's
`SHA256SUMS.txt` (and, in a build that has the release key, its signature, see [docs/RELEASING.md](docs/RELEASING.md)),
swapped in for the running one and the app restarts. Set `MOG_NO_UPDATE_CHECK=1` to turn the check off.

Self-update is a build flag: the build scripts write `UPDATE_METHOD`
(`appimage` or `exe`) into the build, and `MOG_UPDATE_METHOD=none` builds
without it, which is what a Flatpak or a distro package should use. Dev runs and
pip installs never self-update.

## Build it yourself

The same scripts the workflow uses. Output goes to `dist/`, scratch files to
`build/` (both git-ignored). The version defaults to the one in
`pyproject.toml`; pass another to override.

**Linux (AppImage)**, needs `python3` with `venv` and `curl`:

```bash
scripts/build-appimage.sh            # dist/MOG-Client-x86_64.AppImage
scripts/build-appimage.sh 1.2.3
```

Build on the oldest distro you want to support: the AppImage bundles Python
and Qt but uses the host's glibc. On the target machine Qt may also need
`libxcb-cursor0` (Debian/Ubuntu) or `xcb-util-cursor` (Fedora/Arch).

**Windows (exe)**, needs Python 3.10+ on `PATH`:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build-exe.ps1
powershell -ExecutionPolicy Bypass -File scripts\build-exe.ps1 -Version 1.2.3
```

This produces `dist\MOG-Client.exe`, a windowed single file: the GUI
opens on double click. Its CLI flags work too, but output is not shown in a
console; use `pip install -e .` and `mog` when you need the CLI's output.

## Troubleshooting

- The Logs tab in Settings (also `logs/client.log` in the client's data folder, `~/.local/share/mog-client` on Linux) shows
  what the client did.
- If the window freezes or the client crashes, `logs/crash.log` in the same folder holds the stack of every thread. Attach it
  to a bug report.

## License

GPL-3.0-or-later. See `LICENSE`.
