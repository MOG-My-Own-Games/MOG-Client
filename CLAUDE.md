# MOG Client - Agent Guide

CLI client for [MOG-Server](https://github.com/MOG-My-Own-Games/MOG-Server).
Stdlib-only Python today (`mog_client/cli.py`); a multi-platform GUI client
(Linux/Windows) is the planned Phase 2 (see `docs/TODO.md`), along with
GameNative/Playnite integration research.

Read `CLAUDE.local.md` (gitignored, not committed) before writing any
repo-wide text (docs, comments, commit messages, PR descriptions) - it
covers branding and naming rules that stay out of version control on
purpose.

## Never commit or push without being directly asked

Do not run `git commit`, `git push`, or open a PR unless the user explicitly
asks for that specific action in that turn. Implementing and testing a
change is not itself a request to commit it.

## Prepare the commits, never make them

Whatever you change, write down the commit it will become in `TODO-commits.md` at the root of the repo, in the same turn
and without committing (the rule above stands). The file is gitignored: the commit-only agent (`.kilo/AGENTS.md`) works
from it, so it does not have to read the whole diff to group the work.

One entry per logical change, in the order the commits should be made, as a message line and a line of files:

```
feat(scope): imperative description
path/one.py:12-34, path/two.py:123-456
```

- The message follows `.kilo/AGENTS.md` (Conventional Commits, English, imperative, no trailing period, under 72 characters,
  `feat`, `fix`, `chore` or `doc`; a documentation-only change is `doc`).
- The files are relative to the repo, each with the lines of the change (`file.py:12-34`, several ranges `file.py:12-34;80-95`).
  A new file is just its path. Tests go in the entry of the change they cover, not in one of their own.
- When a later change touches what an entry already lists, update that entry (message and ranges) instead of adding another.
  Re-read the ranges when you are done: edits move lines.
- Order: backend, then client, then docs. Create the file when it is missing; never delete other entries, which are
  waiting for the commit agent (it deletes an entry once it has committed it).

## Structure

```
mog_client/
  api.py        HTTP client (Client, MogClient), shared by CLI and GUI
  transfer.py   Stream-install loops (download, verify, poll) with log callbacks
  cli.py        argparse entry point (console script `mog`); no action = GUI
  grouping.py   Games with the same IGDB id are versions of one title (library entry, installer picker)
  updater.py    Self-update from the latest GitHub release (AppImage/exe; UPDATE_METHOD build flag)
  changelog.py  The notes of the running version, bundled by the release build as `_changelog.py` (scripts/release_notes.py); `Settings.changelog_seen` opens them once after an update
  version.py    __version__ + UPDATE_METHOD, written into _version.py at build time
  config.py     Settings + installed-games record (JSON under XDG dirs)
  manager.py    Install / finish-setup / uninstall workflows (GUI side)
  launcher.py   Executable discovery (redists excluded), launch, standalone .desktop/Steam commands
  gameplay.py   Following a game started from here to its end, and stopping it (stdlib)
  saves/        Save sync: prefix discovery, scan/diff, archives, device identity, orchestration (sync.py), process watcher; rules.py is the server's per-game blacklist/whitelist of save paths (Qt-free): what a backup leaves out or adds, and the key of a path picked on this disk; importer.py works out where the saves of a game added from outside MOG are (Qt-free) and makes the first sync take all of them; external.py finds a MOG game's old saves in another prefix or game folder and puts them in place of the fresh ones
  external/     External launchers (Quiver, RecompLauncher) as libraries (Qt-free): `base.py` the game they list (`ExternalGame`) and the `Launcher` descriptor each module exports as `LAUNCHER`; `__init__.py` finds the modules and builds `LAUNCHERS`; `quiver.py` reads Quiver 3.x (`apps.json`) and 4.x (`installs.json`), `recomp.py` RecompLauncher's `library.json` and catalog. Adding or removing a launcher is one module (found by itself, the package is scanned) and a test: nothing else names a launcher (settings are `Settings.external[key]`, records `InstalledGame.external_launcher`/`external_id`/`external_port`). A port is its own entry on the server (`register_external_game`) and its saves carry `external_port` as their origin (`saves_ui.origin_note` warns on another port's)
  steam.py      shortcuts.vdf read/write + grid artwork
  steaminput.py The Steam Deck's controller template for a shortcut, written into Steam's `configset_controller_neptune.vdf` as text (Qt-free): a game with no gamepad support (`controller_support` `none` from the server) gets Keyboard and Mouse, one with a choice already is left alone
  selfsteam.py  MOG Client itself as a Steam shortcut (artwork in gui/assets/steam, made from .github/res/SteamGridDB); asked once per version
  scrape.py     Artwork URLs from the server's already-scraped metadata
  winecfg.py    What winecfg changed in a prefix as .reg text: export from user.reg, and the filter an import goes through (Qt-free)
  winetricks.py The winetricks verbs offered, the check of one from the server, and which are still to install (Qt-free)
  protondl.py   Downloads a Proton-GE release (SHA-512 checked, safely unpacked) into compatibilitytools.d (Qt-free)
  protonge.py   The last Proton-GE release of each major, from GitHub with a day's cache (Qt-free)
  playtime.py   How long each game was played from here: the runs `saves.watcher.wait_for_game` reports (`on_session`), kept in playtime-outbox.json until the server has them (Qt-free)
  launchsettings.py  The game's Proton build, winecfg settings and winetricks verbs on the server: pull before play, push after a change (kept in launch-outbox.json until the server says 200, see `flush_all`), run winecfg/regedit/winetricks
  videos.py     The server's video list for a game (Qt-free): entries, thumbnail and watch URLs
  gui/          PySide6 app (app.py) and stdlib gamepad reader (gamepad.py)
    widgets.py  accent gradient (same stops as MOG-Server's --accent-gradient) + Toggle switch
    keyboard.py in-app on-screen keyboard layout/text logic; osk.py decides when it opens (MOG_OSK)
    firstrun.py the first-start guide (server, games folder, saves, Steam); `Settings.first_run_done`
    busy.py     the message over the window while a restore or backup is under way (progress, Cancel)
    syncwindow.py the small "Syncing saves" window `--save-sync --window` and the end-of-game watch show (own process, never the main window; Qt only here)
    theme.py    STYLE, the stylesheet every window shares
    saves_ui.py save-sync questions and messages; Qt-free (the window passes `choose`/`checklist`/`ask`/`message`/`notify`)
    importing.py the questions of adding a game from outside MOG, moving it into MOG and removing it; Qt-free like saves_ui (adds `ask_text`)
    extsaves.py the questions of Import external saves (Options > Saves...); Qt-free like saves_ui
    definesaves.py the questions of Define saves (Options > Saves...): the rules of a game and the files of a saved version; Qt-free like saves_ui, the pages are DefineSavesPage and SaveFilesPage in app.py
    overlay.py  the message laid over the window with an OK button (queued; the pad's A and B answer it)
    focusguard.py the overlays (message, playing, busy, card) take the focus back from what is behind them; this keeps two of them up at once from taking it from each other forever
    logview.py  the Logs tab; logstore.py (outside gui/) is the in-memory log it shows
    about.py    the About page's tabs (About, Changelog); legend.py builds the guide at the bottom per page, with button and key icons
    sounds.py   menu sounds (QSoundEffect; silent when the setting is off or there is no audio)
    playing.py  the "Playing" message over the window while a game started here runs (cover, name, Stop)
    notifyrow.py how a Notifications row is drawn (icon, title with its age at the right end, wrapped body); the list never scrolls sideways
    menu.py     the settings menu: OptionRow (title, description, control), MenuView, controls the arrows do not change
packaging/      PyInstaller entry point, .desktop file and icon
scripts/        build-appimage.sh (Linux) and build-exe.ps1 (Windows), release_notes.py (the release body and the bundled changelog from the commits)
.github/workflows/release.yml  push to main -> scripts/version.py -> AppImage + exe -> release v<version>
mcp/
  server.py     Dev-loop MCP wrapping the CLI's own commands
```

`mog` with `--game-id`/`--list`/`--launch` is the CLI; with no action (or
`--gui`) it opens the GUI. Everything except `gui/` stays stdlib-only; PySide6
lives in the `gui` extra.

## Conventions

- **README stays short and public.** It is an overview with links. Behaviour is documented by topic in `docs/GUI.md`, `docs/INSTALLING.md`, `docs/SAVES.md` and `docs/STEAM.md`, as headings and bullets, never as one long paragraph; update those when behaviour changes.

- **The prefix lives in the game's folder, and the game must start without MOG.** MOG gives every engine `<install_dir>/pfx` (`WINEPREFIX`, or `STEAM_COMPAT_DATA_PATH` for Proton) and leaves creating and filling it to Faugus, umu, Proton or Wine; the launch script, `.desktop`, `.directory` and `.lnk` sit next to it (`launcher.py`: `entry_stem`, `launch_script_path`, ...). `InstalledGame.prefix` records that path. A prefix the user picks for the save sync only is kept in the sync state (`saves/prefix.py`). A game added from outside MOG (`InstalledGame.imported`) is the exception: its folder and prefix stay where its owner put them (`launcher.pfx_dir` follows `rec.prefix`), its launch files live in `data_dir()/imports/<id>` (`launcher.entries_dir`), and neither is ever deleted by MOG; `manager.move_into_mog` is the one thing that moves them, after warnings. The launcher list is scanned at first start, after an update and on "Rescan launchers" (`launcher.ensure_scanned`, kept in `Settings.launchers`); Faugus, umu, Proton, Wine in that order. PortProton is not supported yet (see `docs/TODO.md`).
- **No status line.** What the user must see is `MainWindow.message(text, level, game_id, action)` (an overlay with OK and, when given, the option to act on it; also logged and listed in the notifications, `keep=False` to leave it out); what is only worth keeping is `MainWindow.notify(text, level)` (the log only). Do not add messages to the page layouts. Errors and the result of something the user asked for are messages; ambient information ("N games", "Starting X...") is not. Worker threads use `Bridge.error`, `Bridge.message` or `Bridge.note`.
- Steam rewrites `shortcuts.vdf` from memory when it quits, so a shortcut is never changed while it runs (`manager._sync_steam_entries` marks `steam_pending` and `settle_steam_shortcuts` finishes it at the next start); keys are matched without regard to case.
- The pad reader reports whatever window has the focus: `MainWindow.on_pad_event` drops events when none of ours is active.
- Save sync never replaces a file without first copying it into a backup archive, and never follows a symbolic link out of the prefix.

- Stdlib only in `mog_client/` (no third-party runtime deps - see
  `pyproject.toml`'s empty `dependencies`). The `dev` extra (used by
  `mcp/server.py`) is fine to depend on third-party packages; it never ships
  in what a user installs to just run `mog`.
- Same naming/comment-style conventions as MOG-Server (short comments
  focused on why, not what).

- **Single window.** The GUI is one `QMainWindow` with a page stack
  (`MainWindow.push`/`back`). Never open a `QDialog`, `QMessageBox` or native
  file dialog: settings, confirmations, the executable picker and the file
  browser are pages. Back (button, Esc, gamepad B) pops the stack and installs
  keep running on worker threads meanwhile. Every page must be usable with
  arrows + Enter only.

## Commands

```bash
pip install -e '.[gui]'
mog                      # GUI
mog --list
mog --launch 1
mog --base http://localhost:5000 --user admin --pass <password> --game-id 1
```

## GUI
Add a multi platform, controller supported, gui in addition to the cli that will:
- list the available from the server
- makrs the installed ones as installed
- offers an install button
- resume support
- stream install support
- once the insaller is finished it changes state into "awaiting executable info" in this state the game is asking you to browse for the executable (it can list all thep ossibile executables except the redist, directx). Once the user chose the default executable to launch for the game it runs the exe (maybe with faugus launcher in the beginning, then let's see). It creates and scrapes (with the server already scraped data) A desktop entry and a Steam Entry.
- the created desktop/steam entry is recorded by the client and removed once the game is uninstalled
- never delete a local prefix itself without user consent and warning as save files might be in (this rule does not apply for the throwaway server side installation prefix)
- the game can be launched then from the client itself using faugus launcher (we can prompt the user to install it, from flatpak for instance), on windows just laucnhes the exe. Or even manually from Steam or Desktop shortcut.