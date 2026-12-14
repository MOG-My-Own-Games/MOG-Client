"""Qt GUI: library grid, per-game install/play dialog, settings. Fully
operable from a gamepad (D-pad/stick = arrows, A = Enter, B = Esc)."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QConicalGradient,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractScrollArea,
    QApplication,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedLayout,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from mog_client import (
    activity,
    addons,
    changelog,
    connectivity,
    crashlog,
    gameplay,
    identity,
    installdirs,
    logstore,
    manager,
    net,
    ordering,
    protocol,
    selfsteam,
    snapshot,
    spacecheck,
    steam,
    timeago,
    trace,
    umudb,
    updater,
    webgame,
)
from mog_client import external
from mog_client.external import LAUNCHERS, ExternalGame
from mog_client import mods as mods_download
from mog_client import played as played_at
from mog_client import playtime
from mog_client.api import fetch_url, fmt_bytes, safe_dirname
from mog_client.config import (
    EXTERNAL_REGISTRATION,
    InstalledGame,
    Settings,
    data_dir,
    default_install_root,
    load_library,
    load_settings,
    save_settings,
)
from mog_client.grouping import (
    GONE,
    SAVES_IMPORTED,
    SAVES_ONLY,
    Group,
    corner_state,
    gone_game,
    group_games,
    has_no_files,
    keyboard_only,
    local_only,
)
from mog_client.gui import gamepad, keyboard, legend, osk
from mog_client.gui import saves_ui as sync_ui
from mog_client.gui.firstrun import FirstRunPage
from mog_client.gui.placeholder import cover_placeholder
from mog_client.gui.about import AboutTab, ChangelogTab
from mog_client.gui.busy import BusyOverlay, size_text
from mog_client.gui.headerart import HeaderArt
from mog_client.gui.instance import Listener, send_to_running
from mog_client.gui.loading import LoadingPanel
from mog_client.gui.logview import LogView
from mog_client.gui.notifyrow import ROLE_AGE, ROLE_BODY, NotificationDelegate
from mog_client.gui.menu import MenuCombo, MenuLineEdit, MenuView, OptionRow
from mog_client.gui.modal import FitScrollArea, ModalHost
from mog_client.gui.overlay import MessageOverlay
from mog_client.gui.pictures import largest_pixmap, with_play_badge
from mog_client.gui.playing import PlayingOverlay
from mog_client.gui.definesaves import DefineSaves
from mog_client.gui.extsaves import ExternalSaves
from mog_client.gui.importing import ImportFlow
from mog_client.gui.saves_ui import SaveSync
from mog_client.gui.sounds import NAVIGATE, PLAY, NavigationSounds, SoundPlayer
from mog_client.gui.theme import STYLE
from mog_client.gui.widgets import (
    ROLE_DIVIDER,
    ROLE_KIND,
    ROLE_ON,
    BadgeButton,
    CheckBox,
    CoverLabel,
    ElidedLabel,
    FocusTabs,
    OptionDelegate,
    ParagraphLabel,
    Toggle,
    accent_gradient,
    avatar_icon,
    clear_icon,
)
from mog_client.launcher import (
    BATCH_SUFFIXES,
    Version,
    all_executables,
    available_launchers,
    client_command,
    detect_launcher,
    effective_launcher,
    engine_versions,
    ensure_scanned,
    launch,
    launch_failure,
    launcher_label,
    list_executables,
    list_proton_builds,
    pfx_dir,
    proton_install_root,
    remember_client,
    selection_problems,
    start_tool,
)
from mog_client.progress import RateMeter, format_eta
from mog_client.saves import devices, importer, runner, sync, watcher
from mog_client.saves.state import load_state, save_install_manifest
from mog_client.saves.sync import enabled as sync_enabled
from mog_client import launchargs, launchsettings, logsend, protonbuilds, protondl, protonge, videos, winetricks
from mog_client.scrape import artwork_urls, controller_line, hltb_lines, metadata_lines, screenshot_urls
from mog_client.stopactions import StopActions
from mog_client.transfer import sha1_of
from mog_client.version import __version__

ASSETS = Path(__file__).parent / "assets"


def asset_pixmap(name: str, height: int) -> QPixmap:
    return QPixmap(str(ASSETS / name)).scaledToHeight(height, Qt.SmoothTransformation)




def steam_outcome(rec: InstalledGame, done: str) -> tuple[str, str]:
    """(level, text) for what was done, with a note when Steam's own shortcut was written while it ran: Steam shows
    it after a restart, and MOG puts it back at its next start with Steam closed if Steam undid it."""
    if not rec.steam_pending:
        return "info", done
    return "info", f"{done}. Restart Steam to see the shortcut for {rec.name}."


COVER_SIZE = QSize(200, 270)
CELL_SIZE = QSize(COVER_SIZE.width() + 40, COVER_SIZE.height() + 80)  # a game's cell in the grid, at scale 1
MIN_GRID_SCALE, MAX_GRID_SCALE = 0.6, 1.25
TAB_TOP_GAP = 22  # between the tab bar and what is in the tab
OPTIONS_BUTTON_WIDTH = 440
LINUX_OPTIONS_WIDTH = 600  # the rows of Linux Options, which have long explanations: wider than the other option pages' (its card too)
HIGHLIGHT_COLOR = "#4c8dff"  # the theme's highlight (the border of the row that has the focus)


def on_off_text(intro: str, on: str, off: str) -> str:
    """The explanation of a switch as rich text: what it is for, then what ON does and what OFF does, each on a line of its own and its
    word in capitals in the highlight colour."""
    from html import escape

    def word(name: str) -> str:
        return f'<b style="color:{HIGHLIGHT_COLOR}">{name}</b>'

    return f"{escape(intro)}<br>{word('ON')}: {escape(on)}<br>{word('OFF')}: {escape(off)}"


def switch_row(title: str, text: str, toggle: QWidget) -> OptionRow:
    """A row of Linux Options: one wide row whose explanation (rich text) is given all the height it needs for that width."""
    row = OptionRow(title, text, toggle)
    row.description.setTextFormat(Qt.RichText)
    row.setFixedWidth(LINUX_OPTIONS_WIDTH)
    row.setMinimumHeight(row.layout().totalHeightForWidth(LINUX_OPTIONS_WIDTH))
    return row
SIDEBAR_WIDTH = 280
CARD_PULSE_MS, CARD_RING, PAGE_RING = 900, 8, 22  # a task starting: the ring around the game's cover, how long it lasts and how far it spreads
ROOM_SLACK = 24  # px above what the full game page needs before it starts dropping parts (see GamePage._fit_to_room)
WHEEL_STEP = 48  # px the grid moves per step; a wheel notch is three, a bit over a third of a row
SIDEBAR_SHARES = {"installs": 6, "libraries": 3, "sorts": 1}  # how the sidebar's height is divided when it is short
LIBS_MAX_HEIGHT, LIBS_KEEP_HEIGHT = 420, 230  # the libraries list is as tall as its rows up to this, and keeps this much in a short window
TOP_BAR_HEIGHT = 52  # the window's header row, whatever it holds
SPIN_MS = 1100  # one turn of the wedge on the cover and of the ring on Play
REPORT_EVERY = 0.25  # seconds between the progress reports of a download that reach the window
LABELS_EVERY_MS = 250  # the library redraws what a download changed this often, however many reports came
ACTIVE_ICON = QSize(32, 32)
NOTIFICATION_ICON = QSize(64, 64)
AGE_REFRESH_MS = 60_000
# What the server records about something the client did itself; every other kind comes from the server.
CLIENT_KINDS = frozenset({"save_synced", "save_restored", "mod_downloaded", "client_info", "client_warning", "client_error"})
ROLE_MOD_ROW = Qt.UserRole + 30  # on a sidebar row: the name of the mod it is fetching (None for an install, a sync or a restore)
IMAGE_WORKERS = 6
RECOVER_EVERY_MS = 30000  # how often a server out of reach is looked at again


_KEYS = {
    gamepad.UP: Qt.Key_Up,
    gamepad.DOWN: Qt.Key_Down,
    gamepad.LEFT: Qt.Key_Left,
    gamepad.RIGHT: Qt.Key_Right,
    gamepad.ACCEPT: Qt.Key_Return,
    gamepad.BACK: Qt.Key_Escape,
    gamepad.PAGE_NEXT: Qt.Key_Tab,
    gamepad.PAGE_PREV: Qt.Key_Backtab,
}


class Bridge(QObject):
    """Thread-safe hand-off from worker threads to the GUI thread."""

    games = Signal(list)
    error = Signal(str)  # something failed: a message over the window, and the log
    message = Signal(str, str)  # level, text: a message over the window, and the log
    note = Signal(str)  # only the log
    cover = Signal(int, bytes)
    image = Signal(str, bytes)  # url, bytes (screenshots)
    video = Signal(int, object, bytes)  # game id, the video ({"kind", "video_id", "title"}), its thumbnail
    user = Signal(str, object)  # who is signed in: user name, avatar bytes (or None)
    icon = Signal(int, bytes)  # game id, its small icon (the active installs list)
    header_art = Signal(int, bytes)  # game id, the hero or banner behind its page's header
    progress = Signal(int, object, object, str)  # game, written, total (bytes, past 2 GiB: not a 32-bit int), state text
    log = Signal(int, str)
    finished = Signal(int, str)  # game, error text ("" on success)
    pad = Signal(str)
    pad_connected = Signal(bool, str)  # connected, controller family
    notifications = Signal(object)  # {"notifications": [...], "unread": n}
    libraries = Signal(list)
    installers = Signal(int, object, str, bool)  # game id, candidates (None on error), error, the server found no installer
    inside = Signal(int, str, object)  # game id, a disc or archive of it, the installers found inside it (None: unreadable)
    game_size = Signal(int, object)  # game id, bytes on the server (not a 32-bit int)
    activity = Signal()  # something started, moved on or ended in the background: the sidebar's rows follow
    mods_loaded = Signal(int, object)  # game id, its mods ({name, kind, size_bytes, file_count})
    game_sizes = Signal(int, object)  # game id, {"installer", "cache", "saves", "total"} bytes the server holds
    played = Signal(int)  # a game was played and its saves looked at: its page shows it
    update_checked = Signal(object, str, bool)  # UpdateInfo or None, error text, user asked
    update_progress = Signal(object, object)  # written, total bytes
    update_ready = Signal(str)  # path of the replaced build, to relaunch
    update_failed = Signal(str)
    call = Signal(object)  # a callable to run on the GUI thread
    connectivity = Signal(str, bool)  # connectivity.ONLINE / NO_SERVER / NO_INTERNET, and whether offline was chosen by hand
    offline_shown = Signal()  # nothing is coming from the server: the loading panel must not stay
    back_online = Signal()  # the server answers again after a stretch of being out of reach
    relinked = Signal(list)  # names of the games found again in their moved folder
    adopted = Signal(list)  # names of the games found in an install folder with no record here


def is_deck() -> bool:
    return os.environ.get("SteamDeck") == "1" or os.environ.get("SteamGamepadUI") is not None


def gaming_mode() -> bool:
    """Whether the client runs in the Deck's Gaming Mode, which is where it fills the screen. `SteamDeck=1` only says it is a Deck and
    Steam sets it in Desktop Mode too (a client started from Steam there is a window like any other); `SteamGamepadUI` is Steam in
    its gamepad interface, and the Gaming Mode session has no desktop of its own (or is called gamescope)."""
    if os.environ.get("SteamGamepadUI") is not None:
        return True
    return os.environ.get("SteamDeck") == "1" and os.environ.get("XDG_CURRENT_DESKTOP", "").strip().lower() in ("", "gamescope")


class App:
    """Shared state: settings, server data, running installs."""

    def __init__(self) -> None:
        self.settings = load_settings()
        self.bridge = Bridge()
        self.games: dict[int, dict] = {}
        self.installs: dict[int, threading.Event] = {}
        self.progress: dict[int, tuple[int, int, str]] = {}
        self.queued: dict[int, int] = {}  # games the server holds in its queue -> their place (1 is next; 0 when not said)
        self.vnc: dict[int, str] = {}
        self.group_of: dict[int, Group] = {}  # any game id -> the versions of its title
        self.server_games: list[dict] = []  # the list as the server sent it, before the games of the external launchers are put among them
        self.external_games: list[ExternalGame] = []  # what the external launchers (Quiver, RecompLauncher...) installed, while their libraries are on
        self._registering_external = False
        self._cover_failed: set[str] = set()  # covers of external games their host did not give, until the client is restarted
        self.stopping: set[int] = set()  # installs asked to stop, still winding down
        self.no_space: set[int] = set()  # installs whose disk is full: paused until there is room
        self.stages: dict[int, str] = {}  # installs past their last byte: what they are doing now (manager.STAGE_*)
        self.jobs: dict[int, str] = {}  # games with a job (see JOB_TEXT), shown on their main button
        self._icons_asked: set[int] = set()
        self.mods: dict[int, list[dict]] = {}  # each game's mods, once asked
        self.mod_jobs: dict[tuple[int, str], tuple[str, int]] = {}  # (game, mod) -> (stage, percent) while it is fetched
        self.mod_saved: dict[tuple[int, str], str] = {}  # (game, mod) -> where the last fetch of it was saved
        self.mod_stops: dict[tuple[int, str], threading.Event] = {}  # set to stop that mod's fetch
        self.revision: str | None = None  # the server's library revision at the last load
        self.refreshing = False
        connectivity.enable()
        connectivity.set_forced(self.settings.offline_forced)
        connectivity.subscribe(self.bridge.connectivity.emit)
        self._probing = False
        self._confirmed_offline = self.settings.offline_forced  # a probe found the server out of reach (or the user said so)
        self.sizes: dict[int, int] = {}  # bytes each game takes on the server, once asked
        self.after_stop = StopActions()  # runs once that install has stopped

    def client(self):
        return manager.make_client(self.settings)

    def run_bg(self, fn, on_error=None) -> None:
        """Run `fn` on a worker thread. If it raises, `on_error(message)` runs on the GUI thread: handlers show messages
        and touch widgets, which off that thread crashes Qt."""

        def wrapper():
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - surfaced in the UI
                message = str(e)
                if on_error is None:
                    self.bridge.error.emit(message)
                else:
                    self.bridge.call.emit(lambda: on_error(message))

        threading.Thread(target=wrapper, daemon=True).start()

    def check_update(self, manual: bool = False) -> None:
        def work():
            try:
                if not connectivity.internet_ok():
                    raise RuntimeError("no internet connection")
                self.bridge.update_checked.emit(updater.check_for_update(), "", manual)
            except Exception as e:  # noqa: BLE001 - a failed check must never block startup
                self.bridge.update_checked.emit(None, str(e), manual)

        threading.Thread(target=work, daemon=True).start()

    def install_update(self, info) -> None:
        def work():
            try:
                target = updater.apply_update(info, self.bridge.update_progress.emit)
            except Exception as e:  # noqa: BLE001 - surfaced in the UI
                self.bridge.update_failed.emit(str(e))
                return
            self.bridge.update_ready.emit(str(target))

        threading.Thread(target=work, daemon=True).start()

    ARGS_SYNC_EVERY = 60.0  # seconds between two looks at the launch arguments the server keeps for the installed games
    _args_synced_at = 0.0

    def send_launch_args(self, rec: InstalledGame) -> None:
        """The arguments of a game were edited here: merge them with the server's and send it what it lacks, at once."""
        if not self.settings.configured:
            return

        def work() -> None:
            current = load_library().get(rec.game_id) or rec
            launchsettings.pull_args(self.client(), current, self.settings.launcher)

        self.run_bg(work, on_error=lambda _m: None)

    def sync_launch_args(self, every: float = ARGS_SYNC_EVERY) -> None:
        """Take the launch arguments the server holds for each installed game (edited on the web page, or on another device),
        so a change reaches the launch script a shortcut runs, not only a start from here."""
        now = time.monotonic()
        if not self.settings.configured or connectivity.is_offline() or now - self._args_synced_at < every:
            return
        self._args_synced_at = now

        def work() -> None:
            client = self.client()
            for rec in list(load_library().values()):
                if rec.state == "installed" and rec.executable and installdirs.present(rec):
                    try:
                        launchsettings.pull_args(client, rec, self.settings.launcher)
                    except Exception as e:  # noqa: BLE001 - best effort: an unreachable server just tries again later
                        logstore.info(f"Could not look at the launch arguments of {rec.name}: {e}")
                        return

        self.run_bg(work, on_error=lambda _m: None)

    def check_connection(self, done: Callable[[bool], None] | None = None) -> None:
        """Look at whether the server answers (one try, a few seconds). Leaving a stretch of being out of reach is announced
        as `back_online`, so the library, the waiting launch settings and the saves are taken up again. `done(offline)` then
        runs on the GUI thread, for a look the user asked for."""
        if self._probing or not self.settings.configured:
            return
        self._probing = True

        def work() -> None:
            try:
                connectivity.probe(self.settings.base)
                offline = connectivity.is_offline()
                came_back = self._confirmed_offline and not offline
                self._confirmed_offline = offline
                if came_back:
                    self.bridge.back_online.emit()
                if done is not None:
                    self.bridge.call.emit(lambda: done(offline))
            finally:
                self._probing = False

        self.run_bg(work, on_error=lambda m: logstore.warning(f"Could not look at the connection: {m}"))

    def connect_and_refresh(self, updates: bool = False) -> None:
        """Start (or start again after the server changed): find out whether the server is there, and only then load the
        library; out of reach, the last library it sent stays on show and nothing waits for it."""
        if not self.settings.configured:
            return

        def work() -> None:
            connectivity.probe(self.settings.base)
            offline = connectivity.is_offline()
            self._confirmed_offline = offline
            if updates and updater.enabled() and self.settings.check_updates and connectivity.internet_ok():
                self.check_update()
            if offline:
                logstore.info(f"Offline mode ({'by choice' if connectivity.forced() else connectivity.state()}): the last library is shown")
                self.bridge.offline_shown.emit()
            else:
                self.refresh()

        self.run_bg(work, on_error=self.bridge.error.emit)

    def set_offline_forced(self, on: bool) -> None:
        """The user's own offline switch (the account menu): saved, and followed by a look at the server when it is turned off."""
        self.settings.offline_forced = on
        logstore.best_effort("Could not save the settings", save_settings, self.settings)
        connectivity.set_forced(on)
        if on:
            self._confirmed_offline = True
        else:
            self.check_connection()

    def poll_notifications(self) -> None:
        if not self.settings.configured or connectivity.is_offline():
            return
        self.sync_launch_args()

        def work():
            try:
                client = self.client()
                if launchsettings.has_waiting():  # launch settings the server has not taken yet: sent as soon as it can
                    launchsettings.flush_all(client, lambda m: self.bridge.note.emit(m))
                if playtime.waiting():  # runs of games the server was not told of when they closed (offline then)
                    playtime.flush(client, say=lambda m: self.bridge.note.emit(m))
                self.bridge.notifications.emit(client.notifications())
            except Exception:  # noqa: BLE001, S110 - the inbox is best effort, a failed poll just retries
                pass

        threading.Thread(target=work, daemon=True).start()

    def relink_games(self) -> None:
        """Look for the games whose folder moved (see manager.relocate_moved). Local, so it does not wait for the server."""

        def work():
            found = manager.relocate_moved(self.settings)
            if found:
                self.bridge.relinked.emit(found)

        self.run_bg(work, on_error=lambda m: logstore.warning(f"Looking for moved games failed: {m}"))

    def refresh(self) -> None:
        self.relink_games()
        if connectivity.is_offline():
            self.bridge.note.emit("Offline mode: the library is not refreshed")
            return

        def work():
            client = self.client()
            self.revision = client.games_revision()  # before the list, so a change meanwhile shows as a difference
            libraries: list[dict] = []
            try:
                libraries = client.list_libraries()
                self.bridge.libraries.emit(libraries)
            except RuntimeError:
                pass  # an older server without the endpoint just has no library filter
            self._load_user(client)
            games = client.list_games()
            self.bridge.games.emit(games)
            try:
                snapshot.save_library(self.settings.base, games, libraries)
            except OSError as e:
                logstore.warning(f"Could not keep the library for the next start: {e}")
            done()  # the list is in; a change on the server from here on is a new refresh, whatever the covers are doing
            with ThreadPoolExecutor(max_workers=IMAGE_WORKERS) as pool:
                list(pool.map(lambda g: self._load_cover(g, client), games))

        def done() -> None:
            self.refreshing = False

        def failed(message: str) -> None:
            done()
            if connectivity.is_offline():  # the server went out of reach meanwhile: the mode says so, no message for each call
                self.bridge.note.emit(f"Offline mode: the library could not be refreshed ({message})")
                self.bridge.offline_shown.emit()
            else:
                self.bridge.error.emit(message)

        self.refreshing = True
        self.run_bg(work, on_error=failed)

    def load_mods(self, game_id: int) -> None:
        """Ask for the game's mods; the answer comes as `mods_loaded`."""

        def work() -> None:
            found = self.client().mods(game_id)
            self.mods[game_id] = found
            self.bridge.mods_loaded.emit(game_id, found)

        self.run_bg(work, on_error=lambda _m: None)

    def mod_folder(self, game: dict) -> Path:
        """Where the game's mods go: the mods folder of its own folder, installed or not yet."""
        rec = load_library().get(game["id"])
        base = Path(rec.install_dir) if rec else installdirs.default_root(self.settings) / safe_dirname(game["name"])
        return mods_download.mods_dir(base)

    def prune_mod_folder(self, game: dict) -> None:
        """Drop the empty folders a mod left behind: the mods folder, and without the game installed its folder too. Not
        while another mod of the game is being fetched, which may be about to write there."""
        if any(gid == game["id"] for gid, _name in self.mod_jobs):
            return
        folder = self.mod_folder(game)
        rec = load_library().get(game["id"])
        if rec is not None:
            installdirs.prune_empty(folder, [Path(rec.install_dir)])
        else:
            installdirs.prune_empty(folder.parent, self.settings.install_roots)

    def _note_mod_file(self, game_id: int, path: Path) -> None:
        """A mod saved inside an installed game's folder is one of the game's own files, so it is not taken for a save."""
        rec = load_library().get(game_id)
        if rec is None:
            return
        try:
            relative = path.resolve().relative_to(Path(rec.install_dir).resolve())
            entry = {"path": relative.as_posix(), "size_bytes": path.stat().st_size, "sha1": sha1_of(path)}
        except (OSError, ValueError):
            return
        save_install_manifest(game_id, [entry])

    def cancel_mod(self, game: dict, mod: dict) -> None:
        """Stop a mod's fetch: the server drops the zip and what was downloaded here is removed."""
        stop = self.mod_stops.get((game["id"], mod["name"]))
        if stop is not None:
            stop.set()

    def download_mod(self, game: dict, mod: dict) -> None:
        """Fetch a mod into the game's mods folder (the server zips a folder first), with its progress in the sidebar. The
        server keeps the news in the person's notifications; the fetch is remembered so a restart carries on with it."""
        key = (game["id"], mod["name"])
        if key in self.mod_jobs:
            return
        bridge = self.bridge
        stop = self.mod_stops[key] = threading.Event()
        self.mod_saved.pop(key, None)
        self.mod_jobs[key] = ("Preparing", 0)
        activity.add_mod(game["id"], mod)

        def changed() -> None:
            bridge.activity.emit()

        def progress(stage: str, percent: int) -> None:
            self.mod_jobs[key] = (stage, percent)
            changed()

        def work() -> None:
            client = self.client()
            try:
                saved = mods_download.fetch(client, game["id"], mod, self.mod_folder(game), progress, stop.is_set)
            except mods_download.ModCancelled:
                bridge.note.emit(f"Mod {mod['name']} of {game['name']}: stopped")
            except Exception as e:  # noqa: BLE001 - told to the user
                bridge.message.emit("error", f"Mod {mod['name']} of {game['name']}: {e}")
            else:
                self.mod_saved[key] = str(saved)
                self._note_mod_file(game["id"], saved)
                text = f"Mod {mod['name']} of {game['name']} downloaded: {saved}"
                device = devices.known_device()
                if client.mod_downloaded(game["id"], mod["name"], device.name if device else None):
                    bridge.note.emit(text)  # the server keeps it in the inbox
                    self.poll_notifications()
                else:
                    bridge.message.emit("info", text)
            finally:
                self.mod_jobs.pop(key, None)
                self.mod_stops.pop(key, None)
                activity.remove_mod(game["id"], mod["name"])
                self.prune_mod_folder(game)
                changed()

        changed()
        self.run_bg(work)

    def poll_library(self) -> None:
        """Ask the server whether the library changed (a scan, a scrape, an edit) and, if so, load it again."""
        if not self.settings.configured or self.refreshing or connectivity.is_offline():
            return

        def work() -> None:
            current = self.client().games_revision()
            # No revision at the last load (the server did not answer then) is not "never": the first one that comes is
            # a difference, since what happened meanwhile is not known.
            if current is not None and current != self.revision and not self.refreshing:
                logstore.info("The library changed on the server, refreshing it")
                self.refresh()

        self.run_bg(work, on_error=lambda _m: None)

    def load_cached_covers(self, games: list[dict]) -> None:
        """The covers already on disk, for the library shown from the snapshot before the network answers."""

        def work() -> None:
            for game in games:
                url = artwork_urls(game).get("portrait")
                if not url:
                    continue
                cache = data_dir() / "covers" / f"{game['id']}-{hashlib.sha1(url.encode()).hexdigest()[:10]}.img"
                try:
                    self.bridge.cover.emit(game["id"], cache.read_bytes())
                except OSError:
                    continue

        self.run_bg(work, on_error=lambda _m: None)

    def _load_user(self, client) -> None:
        """Who this client is signed in as, and their picture, for the corner of the window."""
        try:
            me = client.me()
        except RuntimeError:
            return
        avatar = me.get("avatar_path")
        name, picture = me.get("username") or self.settings.user, client.get_image(avatar) if avatar else None
        if avatar and picture is None:  # not fetched (the server went out of reach meanwhile): the picture seen last stays
            kept = snapshot.load_user(self.settings.base)
            picture = kept[1] if kept else None
        self.bridge.user.emit(name, picture)
        try:
            snapshot.save_user(self.settings.base, name, picture)
        except OSError as e:
            logstore.warning(f"Could not keep the user for the next start: {e}")

    def _image(self, cache: Path, server_path: str, url: str, client) -> bytes | None:
        """Cached image: from the MOG-Server first (it caches and shrinks them, so a
        remote client does not depend on the provider CDN), else straight from `url`."""
        if not cache.is_file():
            blob = client.get_image(server_path)
            if blob is None:
                if not connectivity.internet_ok():
                    return None
                try:
                    blob = fetch_url(url)
                except RuntimeError:
                    return None
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(blob)
        return cache.read_bytes()

    def _load_cover(self, game: dict, client) -> None:
        url = artwork_urls(game).get("portrait")
        if not url:
            return
        # The URL is part of the name, so a re-scraped cover is not shadowed by the old file.
        cache = data_dir() / "covers" / f"{game['id']}-{hashlib.sha1(url.encode()).hexdigest()[:10]}.img"
        blob = self._image(cache, f"/api/games/{game['id']}/cover", url, client)
        if blob is not None:
            self.bridge.cover.emit(game["id"], blob)

    def fetch_images(self, urls: list[str], game_id: int) -> None:
        def work():
            client = self.client()

            def one(item: tuple[int, str]) -> None:
                index, url = item
                cache = data_dir() / "shots" / hashlib.sha1(url.encode()).hexdigest()
                blob = self._image(cache, f"/api/games/{game_id}/screenshots/{index}", url, client)
                if blob is not None:
                    self.bridge.image.emit(url, blob)

            with ThreadPoolExecutor(max_workers=IMAGE_WORKERS) as pool:
                list(pool.map(one, enumerate(urls)))

        self.run_bg(work, on_error=lambda _m: None)

    def fetch_videos(self, game_id: int) -> None:
        """The game's videos, one signal each in the server's order (the thumbnails are fetched one after another, so
        the page can add them as they come and keep that order)."""

        def work() -> None:
            for entry in self.client().videos(game_id):
                url = videos.thumbnail_url(entry["video_id"])
                cache = data_dir() / "shots" / hashlib.sha1(url.encode()).hexdigest()
                if not cache.is_file():
                    try:
                        blob = fetch_url(url)
                    except RuntimeError as e:
                        logstore.warning(f"Could not fetch the thumbnail of the video {entry['video_id']}: {e}")
                        continue
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_bytes(blob)
                self.bridge.video.emit(game_id, entry, cache.read_bytes())

        self.run_bg(work, on_error=lambda _m: None)

    def fetch_icon(self, game: dict) -> None:
        """The small icon the server has for the game, once per game."""
        url = ((game.get("media") or {}).get("icon") or {}).get("url")
        if not url or game["id"] in self._icons_asked:
            return
        self._icons_asked.add(game["id"])

        def work() -> None:
            cache = data_dir() / "art" / f"{game['id']}-icon-{hashlib.sha1(url.encode()).hexdigest()[:10]}.img"
            blob = self._image(cache, f"/api/games/{game['id']}/media/icon", url, self.client())
            if blob is not None:
                self.bridge.icon.emit(game["id"], blob)

        self.run_bg(work, on_error=lambda _m: None)

    def fetch_header_art(self, game: dict) -> None:
        """The hero (else the banner) the server chose for the game, for the page's header."""

        def work() -> None:
            media = game.get("media") or {}
            for kind in ("hero", "banner"):
                url = (media.get(kind) or {}).get("url")
                if not url:
                    continue
                cache = data_dir() / "art" / f"{game['id']}-{kind}-{hashlib.sha1(url.encode()).hexdigest()[:10]}.img"
                blob = self._image(cache, f"/api/games/{game['id']}/media/{kind}", url, self.client())
                if blob is not None:
                    self.bridge.header_art.emit(game["id"], blob)
                    return

        self.run_bg(work, on_error=lambda _m: None)

    def set_games(self, games: list[dict]) -> list[str]:
        """Take the server's list. Returns what was done about local records that no longer fit their game."""
        said = identity.reconcile(games, set(self.installs)) if games else []
        self.games = {g["id"]: g for g in games}
        if games and not connectivity.is_offline():  # an empty or cached list says nothing about what the server dropped
            for gid, rec in load_library().items():
                if gid not in self.games:
                    self.games[gid] = gone_game(rec)
        self.server_games = games
        self.add_external_games()
        self.group_of = {g["id"]: group for group in group_games(list(self.games.values())) for g in group.members}
        return said

    def add_external_games(self) -> None:
        """The games of the external launchers, as one library of their own: a game with no record here is listed under a negative id
        (it gets its entry on the server when first started from here, see `GamePage.play_external`); one with a record is the server's
        entry moved into that library. A launcher moving or updating a game is followed in the records."""
        self.external_games = []
        imports = data_dir() / "imports"
        mine = [rec.install_dir for rec in load_library().values() if not rec.external_id]  # folders MOG has its own record of
        for launcher in LAUNCHERS.values():
            if not self.settings.external_library(launcher.key):
                continue
            data = launcher.find(self.settings.external_dir(launcher.key))
            if data is None:
                continue
            try:
                found = [g for g in launcher.installed(data) if not external.managed_by_mog(g, mine, imports)]
            except Exception as e:  # noqa: BLE001 - a launcher's files are not ours: a change in them never keeps the library from showing
                logstore.warning(f"Could not read {launcher.name}'s games: {e}")
                continue
            self.external_games += found
        try:
            manager.follow_external(self.external_games)
        except Exception as e:  # noqa: BLE001 - the records are followed again at the next refresh
            logstore.warning(f"Could not follow the games of the external launchers: {e}")
        recorded = {(rec.external_launcher, rec.external_id): rec for rec in load_library().values() if rec.external_id}
        for game in self.external_games:
            if (game.launcher, game.id) not in recorded:
                stand = external.standin(game)
                self.games[stand["id"]] = stand
        for (key, external_id), rec in recorded.items():
            launcher = LAUNCHERS.get(key or "")
            if launcher is None or not self.settings.external_library(launcher.key):
                continue  # its library is off (or the launcher is gone): the entry stays among the server's
            entry = self.games.get(rec.game_id) or {"id": rec.game_id, "name": rec.name, "fs_name": rec.server_name or rec.name, "igdb_id": None}
            game = next((g for g in self.external_games if (g.launcher, g.id) == (key, external_id)), None)
            self.games[rec.game_id] = {
                **entry,
                "library_id": external.LIBRARY_ID,
                "external": key,
                "external_id": external_id,
                "summary": entry.get("summary") or (game.description if game else None) or None,
                "cover_path": entry.get("cover_path") or (game.cover if game else "") or None,
            }

    def register_pending_external(self) -> None:
        """Records of external games made before ports were told apart: once, in the background, their server entries are made the port
        of the real game (see `manager.register_pending_external`), and the list is read again for the names the server gave them. Their
        save places are put on the server's whitelist the same way (`manager.send_external_whitelist`)."""
        games = list(self.external_games)
        if not manager.pending_external(games) or self._registering_external or connectivity.is_offline():
            return
        self._registering_external = True

        def work() -> None:
            try:
                client = self.client()
                changed = manager.register_pending_external(client, games)
                manager.send_external_whitelist(client, games)  # the save rules are not part of the list of games: no refresh for them
            finally:
                self._registering_external = False
            if changed:
                self.bridge.call.emit(self.refresh)

        self.run_bg(work, on_error=lambda _m: setattr(self, "_registering_external", False))

    def load_external_covers(self) -> None:
        """The covers of the games of the external launchers (the server has none for a game it does not know yet, and may have none for
        one it does)."""
        wanted = [g for g in self.games.values() if g.get("external") and g.get("cover_path") and (g["id"] < 0 or not g.get("igdb_metadata"))]

        def cache_of(game: dict) -> Path:
            return data_dir() / "covers" / f"{game['id']}-{hashlib.sha1(game['cover_path'].encode()).hexdigest()[:10]}.img"

        def work() -> None:
            missing = []
            for game in wanted:  # what is on disk first, at once; the network is only for what is not
                try:
                    self.bridge.cover.emit(game["id"], cache_of(game).read_bytes())
                except OSError:
                    if game["cover_path"] not in self._cover_failed:
                        missing.append(game)
            if not missing:
                return
            client = self.client()

            def fetch(game: dict) -> None:
                try:
                    blob = self._image(cache_of(game), f"/api/games/{game['id']}/cover", game["cover_path"], client)
                except (OSError, RuntimeError):
                    blob = None
                if blob is None:
                    self._cover_failed.add(game["cover_path"])  # a picture its host no longer has is not asked for at every refresh
                else:
                    self.bridge.cover.emit(game["id"], blob)

            with ThreadPoolExecutor(max_workers=4) as pool:  # one slow host does not hold the others up
                list(pool.map(fetch, missing))

        if wanted:
            self.run_bg(work, on_error=lambda _m: None)

    def use_external(self, key: str, enabled: bool) -> None:
        """Turn a launcher's library on or off (its games are looked for again; the records and saves are kept either way)."""
        self.settings.set_external(key, library=enabled)
        save_settings(self.settings)
        self.set_games(self.server_games)
        self.load_external_covers()

    def active_version(self, group: Group) -> dict:
        """The version to show for a title: one being installed, else one with local files, else the first."""
        local = load_library()
        for member in group.members:
            if member["id"] in self.installs:
                return member
        for member in group.members:
            if member["id"] in local:
                return member
        return group.game

    def load_size(self, game_id: int) -> None:
        def work():
            client = self.client()
            held = client.game_sizes(game_id)
            if held is not None:
                self.sizes[game_id] = held["installer"]
                self.bridge.game_sizes.emit(game_id, held)
                return
            size = client.game_size(game_id)
            if size is not None:
                self.sizes[game_id] = size
                self.bridge.game_size.emit(game_id, size)

        threading.Thread(target=work, daemon=True).start()

    def load_installers(self, game_id: int) -> None:
        def work():
            try:
                data = self.client().candidates(game_id)
                self.bridge.installers.emit(game_id, data.get("candidates", []), "", bool(data.get("extract_suggested")))
            except Exception as e:  # noqa: BLE001 - shown in the picker
                self.bridge.installers.emit(game_id, None, str(e), False)

        threading.Thread(target=work, daemon=True).start()

    def load_inside(self, game_id: int, source: str) -> None:
        """The installers inside one disc image or archive of a game, found by the server from its listing."""

        def work():
            try:
                data = self.client().candidates(game_id, source)
                self.bridge.inside.emit(game_id, source, data.get("candidates", []))
            except Exception:  # noqa: BLE001 - a disc that cannot be read just shows nothing inside
                self.bridge.inside.emit(game_id, source, None)

        threading.Thread(target=work, daemon=True).start()

    def start_install(
        self,
        game: dict,
        installer: dict | None = None,
        root: Path | None = None,
        extract_only: bool | None = None,
        steps: list[dict] | None = None,
    ) -> None:
        gid = game["id"]
        if gid in self.installs:
            return
        stop = threading.Event()
        self.after_stop.forget(gid)
        self.installs[gid] = stop
        activity.add_install(gid)
        bridge = self.bridge
        bridge.activity.emit()  # listed, and its animation shown, now: the first progress comes seconds later

        server_state = {"label": ""}
        meter = RateMeter()
        meter_lock = threading.Lock()  # several files report at once

        last_report = [0.0]

        def report(written: int, total: int, force: bool = False) -> None:
            with meter_lock:
                now = time.monotonic()
                meter.add(now, written)
                if not force and now - last_report[0] < REPORT_EVERY and not (total and written >= total):
                    self.progress[gid] = (written, total, self.progress.get(gid, (0, 0, ""))[2])
                    return  # every chunk of every file reports: the window is told a few times a second
                last_report[0] = now
                speed, eta = meter.speed(), meter.eta(written, total)
            if gid in self.no_space:
                label = f"Paused: no space left on device {fmt_bytes(written)} / {fmt_bytes(total)}"
            else:
                label = f"Downloading {fmt_bytes(written)} / {fmt_bytes(total)}"
                if speed:
                    label += f"  {fmt_bytes(speed)}/s"
                if eta is not None:
                    # The total grows while the server is still producing files, so this is a floor.
                    label += f"  ETA {format_eta(eta)}"
            if server_state["label"]:
                label += f"  (server: {server_state['label']})"
            self.progress[gid] = (written, total, label)
            bridge.progress.emit(gid, written, total, label)

        stage_meter = RateMeter()
        last_stage = [0.0]
        sized = [False]  # a report with the total in it has gone out: the first one always does

        def on_stage(name: str, done: int, total: int) -> None:
            """After the download the bar would stay at its end while every file is read again: it starts over, and the
            line above says what is going on."""
            now = time.monotonic()
            first = self.stages.get(gid) != name
            self.stages[gid] = name
            if name == manager.STAGE_VERIFY and total:
                with meter_lock:
                    stage_meter.add(now, done)
                    speed, eta = stage_meter.speed(), stage_meter.eta(done, total)
                if sized[0] and not first and now - last_stage[0] < REPORT_EVERY and done < total:
                    self.progress[gid] = (done, total, self.progress.get(gid, (0, 0, ""))[2])
                    return
                sized[0] = True
                label = f"Verifying files (sha1) {fmt_bytes(done)} / {fmt_bytes(total)}"
                if speed:
                    label += f"  {fmt_bytes(speed)}/s"
                if eta is not None:
                    label += f"  ETA {format_eta(eta)}"
            elif name == manager.STAGE_VERIFY:
                label, done, total = "Verifying the downloaded files (sha1)...", 0, 0
            else:
                label, done, total = "Finishing up...", 0, 0
            last_stage[0] = now
            self.progress[gid] = (done, total, label)
            bridge.progress.emit(gid, done, total, label)
            bridge.activity.emit()  # the sidebar badge follows

        def on_space(short: bool) -> None:
            (self.no_space.add if short else self.no_space.discard)(gid)
            written, total, _ = self.progress.get(gid, (0, 0, ""))
            report(written, total, force=True)  # the label turns red (or back) now, not at the next chunk
            bridge.activity.emit()

        def on_session(s: dict) -> None:
            if s.get("state") == "queued":
                self.queued[gid] = s.get("queue_position") or 0
            elif self.queued.pop(gid, None) is not None:
                bridge.activity.emit()  # its turn came: the sidebar moves it up among the running ones
            detail = s.get("phase_detail")
            server_state["label"] = s.get("state", "") + (f": {detail}" if detail else "")
            if s.get("auto_status") == "running" and s.get("auto_detail"):
                server_state["label"] += f" (auto: {s['auto_detail']})"
            if s.get("vnc_url"):
                self.vnc[gid] = self.settings.base.rstrip("/") + s["vnc_url"]
            if s.get("auto_status") == "needs_manual" and not server_state.get("warned"):
                server_state["warned"] = True
                server_state["label"] = "auto mode needs you: open the installer display"
                bridge.message.emit(
                    "warning",
                    f"{game['name']}: the installer needs you, auto mode cannot go on. Finish it by hand: open the "
                    "game's page and choose \"Open installer display\" (it opens in your browser). The server has "
                    "also sent you a notification.",
                )
            if gid not in self.stages:  # past the download its figures and label are the stage's
                written, total, _ = self.progress.get(gid, (0, 0, ""))
                report(written, total)

        def work():
            err = ""
            try:
                manager.run_install(
                    self.client(), game, self.settings, stop,
                    lambda m: bridge.log.emit(gid, m), on_session,
                    report, installer, root, extract_only, steps, on_space, on_stage,
                )
            except Exception as e:  # noqa: BLE001
                err = manager.describe_error(e)
            # Whatever goes wrong while tidying up, the window is told it ended: a game left "installing" for good,
            # with no way to start it again, is worse than any message.
            try:
                self.installs.pop(gid, None)
                self.progress.pop(gid, None)
                self.queued.pop(gid, None)
                self.stopping.discard(gid)
                self.no_space.discard(gid)
                self.stages.pop(gid, None)
                activity.remove_install(gid)
                follow_up = self.after_stop.take(gid)
                if follow_up:
                    follow_up()
            except Exception as e:  # noqa: BLE001
                err = err or manager.describe_error(e)
            finally:
                self.installs.pop(gid, None)
                try:
                    trace.event(f"install of game {gid} ended: error={err!r}, state={getattr(load_library().get(gid), 'state', None)}")
                except Exception:  # noqa: BLE001, S110 - a log line is not worth the signal
                    pass
                bridge.finished.emit(gid, err)

        threading.Thread(target=work, daemon=True).start()

    def pause_install(self, gid: int) -> None:
        if gid in self.installs:
            self.stopping.add(gid)
            self.installs[gid].set()

    def cancel_local_install(self, gid: int) -> None:
        """Stop downloading and delete what was downloaded; the server's install carries on."""

        def discard() -> None:
            rec = load_library().get(gid)
            # Only a partial download is thrown away: an install that finished before the stop
            # reached it is the user's now, and is removed from Options if they still want that.
            if rec and rec.state == "installing":
                manager.uninstall(rec)
                trace.event(f"cancel local: discarded the partial download of game {gid}")
            elif rec:
                self.bridge.message.emit("info", f"{rec.name} had already finished installing, so it was kept")

        if self.after_stop.register(gid, discard, running=gid in self.installs):
            self.pause_install(gid)

    def cancel_server_install(self, gid: int) -> None:
        """Stop the installer on the server; what was downloaded here is kept for a later resume."""
        self.pause_install(gid)
        self.run_bg(lambda: self.client().cancel_session(gid))



class ActivateOnEnter(QObject):
    """Outside a QDialog Qt only presses a button on Space; Enter and the
    gamepad's A must activate the focused button too.

    The press that opens a game's page must only leave the focus on Play: a second Enter that comes right behind it (Steam
    Input also types the pad's A as a key, next to the pad reader's own) is not meant for the button it lands on."""

    GRACE = 0.4  # seconds after a game's page is shown during which Enter does not press a button
    entered_at = float("-inf")

    @classmethod
    def page_entered(cls) -> None:
        cls.entered_at = time.monotonic()

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if isinstance(obj, QAbstractButton) and obj.isEnabled():
                if time.monotonic() - self.entered_at < self.GRACE:
                    return True
                obj.click()
                return True
        return False


class InputWatcher(QObject):
    """Tells which kind of device was used last: a key pressed on a keyboard (not one the pad posts) says "keys"."""

    def __init__(self, on_use, parent: QObject) -> None:
        super().__init__(parent)
        self.on_use = on_use

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        if event.type() == QEvent.KeyPress and event.spontaneous():
            self.on_use("keys")
        return False


class Page(QWidget):
    """One screen of the single window. `title` shows in the header."""

    title = ""
    searchable = False
    modal = False  # drawn as a small card over the page beneath it (see ModalHost) instead of filling the window
    compact = False  # a modal card sized to what the page holds (a question), not the full-size card
    show_close = True  # a modal card's own Close button; off where the page has its own way out
    close_text: str | None = None  # what that button says; by default Close, or Back on a card opened from another card
    close_danger = False  # that button in red: closing the card abandons what it was for (Cancel)
    button_row: QHBoxLayout | None = None  # the page's own row of buttons (OK, Done): the Close button joins it, in line

    def focus_default(self) -> None:
        self.setFocus()


def _centered_row(*widgets) -> QHBoxLayout:
    row = QHBoxLayout()
    row.addStretch()
    for w in widgets:
        row.addWidget(w)
    row.addStretch()
    return row


def _row(*widgets, stretch_first: bool = True) -> QHBoxLayout:
    row = QHBoxLayout()
    if stretch_first:
        row.addStretch()
    for i, w in enumerate(widgets):
        row.addWidget(w, 1 if i == 0 and not stretch_first else 0)
    return row


PROMPT_ICON = QSize(40, 40)


def game_header(win: "MainWindow", game_id: int | None) -> QWidget | None:
    """Which game a question is about: its icon (its cover, small, when it has none) and its name. None for a question
    that is not about one game."""
    if game_id is None:
        return None
    game = win.app.games.get(game_id) or {}
    rec = load_library().get(game_id)
    name = game.get("name") or (rec.name if rec else None)
    if not name:
        return None
    picture = win.icon_art.get(game_id) or win.icons.get(game_id) or win.cover_for(game_id)
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(12)
    if picture is not None and not picture.isNull():
        icon = QLabel()
        icon.setPixmap(picture.scaled(PROMPT_ICON, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        row.addWidget(icon)
    label = QLabel(name)
    label.setStyleSheet("font-size: 18px; font-weight: bold;")
    label.setWordWrap(True)
    row.addWidget(label, 1)
    return holder


class ConfirmPage(Page):
    """Inline yes/no question; "No" holds the initial focus so a stray A press is safe, unless `yes_default` (a question
    whose usual answer is yes, like an update) puts it on "Yes" and paints "No" red."""

    modal = True
    compact = True
    show_close = False  # No is the way out
    backdrop_closes = False  # a click outside the card does not answer it

    def __init__(
        self, win: "MainWindow", text: str, on_yes, title: str = "Are you sure?", danger: bool = False,
        yes_default: bool = False, game: int | None = None, rich: bool = False,
    ):
        super().__init__()
        self.title = title
        self.yes_default = yes_default
        self.text_label = QLabel(text)
        if rich:
            self.text_label.setTextFormat(Qt.RichText)
        self.text_label.setWordWrap(True)
        self.no, self.yes = QPushButton("No"), QPushButton("Yes")
        self.yes.setProperty("danger", danger)
        self.no.setProperty("danger", yes_default)
        self.yes.setDefault(yes_default)
        self.no.clicked.connect(win.back)
        self.yes_pressed = False
        self.on_cancel = None  # run when the card closes without Yes (No, Esc, B): what was waiting on the answer ends
        self.yes.clicked.connect(lambda: (setattr(self, "yes_pressed", True), win.back(), on_yes()))
        lay = QVBoxLayout(self)
        lay.addStretch()
        if header := game_header(win, game):
            lay.addWidget(header)
        # A long list (what Nuke custom settings takes away) scrolls rather than pushing the buttons off the card.
        lay.addWidget(FitScrollArea(self.text_label) if text.count("\n") > 10 else self.text_label)
        lay.addLayout(_centered_row(self.no, self.yes))
        lay.addStretch()

    def focus_default(self) -> None:
        (self.yes if self.yes_default else self.no).setFocus()


class UpdatePage(Page):
    """Downloads and installs a new build, then restarts into it."""

    modal = True
    compact = True
    show_close = False  # it closes itself when the new build starts

    title = "Updating"

    def __init__(self, win: "MainWindow", info):
        super().__init__()
        self.win = win
        self.label = QLabel(f"Downloading MOG {info.version}...")
        self.label.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        lay = QVBoxLayout(self)
        lay.addStretch()
        lay.addWidget(self.label)
        lay.addWidget(self.bar)
        lay.addStretch()
        b = win.app.bridge
        b.update_progress.connect(self.on_progress)
        b.update_ready.connect(self.on_ready)
        b.update_failed.connect(self.on_failed)
        win.app.install_update(info)

    def on_progress(self, written: int, total: int) -> None:
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(written)

    def on_ready(self, target: str) -> None:
        self.label.setText("Restarting...")
        self.win.sounds.close()
        updater.relaunch(Path(target))

    def on_failed(self, error: str) -> None:
        self.bar.setRange(0, 1)
        self.label.setText(f"Update failed: {error}")


class NotificationsPage(Page):
    """The server's notifications for this user (e.g. an auto mode install that got stuck)."""

    title = "Notifications"

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.list = QListWidget()
        self.list.setIconSize(NOTIFICATION_ICON)
        self.list.setItemDelegate(NotificationDelegate(self.list, NOTIFICATION_ICON))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # rows wrap to the width
        self.list.setResizeMode(QListView.Adjust)
        self.list.itemActivated.connect(self.open_item)
        win.app.bridge.icon.connect(self._icon_arrived)  # a game's icon that was fetched for this list
        self.empty = QLabel("No notifications.")
        self.empty.setAlignment(Qt.AlignCenter)
        self.age_timer = QTimer(self)  # "5 minutes ago" moves on while the list stays open
        self.age_timer.timeout.connect(self.populate)
        self.age_timer.start(AGE_REFRESH_MS)
        mark_all = QPushButton("Mark all read")
        mark_all.clicked.connect(self.mark_all_read)
        clear = QPushButton("Clear all")
        clear.setProperty("danger", True)
        clear.clicked.connect(
            lambda: win.ask("Delete every notification?", self.clear_all, danger=True)
        )
        lay = QVBoxLayout(self)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.empty)
        lay.addLayout(_row(mark_all, clear))
        self.populate()

    def focus_default(self) -> None:
        self.list.setFocus()

    def _icon_of(self, n: dict) -> QPixmap | None:
        """The game's own icon for a notification about a game; otherwise the client's for what it did itself and the
        server's for the rest."""
        game = self.win.app.games.get(n.get("game_id"))
        if game is not None:
            art = self.win.icon_art.get(game["id"])
            if art is None:
                self.win.app.fetch_icon(game)
                has_icon = ((game.get("media") or {}).get("icon") or {}).get("url")
                art = None if has_icon else self.win.covers.get(game["id"])  # no icon to wait for: the cover stands in
            return self._sharp(art) if art else None
        return self._sharp(QPixmap(str(ASSETS / ("icon.png" if n.get("kind") in CLIENT_KINDS else "server.png"))))

    def _sharp(self, pix: QPixmap) -> QPixmap:
        """The picture at the icon's size in device pixels, so a screen that scales the interface does not stretch it."""
        ratio = self.devicePixelRatioF()
        out = pix.scaled(NOTIFICATION_ICON * ratio, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        out.setDevicePixelRatio(ratio)
        return out

    def _icon_arrived(self, *_args) -> None:
        self.populate()

    def populate(self) -> None:
        row = self.list.currentRow()
        self.list.clear()
        for n in self.win.notifications:
            item = QListWidgetItem(n["title"])
            item.setData(ROLE_BODY, n.get("body") or "")
            when = timeago.parse(n.get("created_at"))
            if when is not None:
                item.setData(ROLE_AGE, timeago.ago(when))
                item.setToolTip(timeago.full(when))  # hovering is for the mouse; the pad sees the words only
            if not n["read"]:
                bold = item.font()
                bold.setBold(True)
                item.setFont(bold)  # the icon says what it is about; unread is told by the weight
            item.setData(Qt.UserRole, n["id"])
            if (icon := self._icon_of(n)) is not None:
                item.setIcon(QIcon(icon))
            self.list.addItem(item)
        self.empty.setVisible(self.list.count() == 0)
        if self.list.count():
            self.list.setCurrentRow(min(max(row, 0), self.list.count() - 1))

    def _notification(self, item: QListWidgetItem | None) -> dict | None:
        if item is None:
            return None
        return next((n for n in self.win.notifications if n["id"] == item.data(Qt.UserRole)), None)

    def open_item(self, item: QListWidgetItem) -> None:
        n = self._notification(item)
        if n is None:
            return
        if not n["read"]:
            self.win.mark_read(n["id"])
        if n.get("game_id") in self.win.app.games:
            if n.get("target") == "saves":
                self.win.open_game_saves(n["game_id"])
            elif n.get("target") == "choose":
                self.win.open_game_choice(n["game_id"])
            elif n.get("target") == "setup":
                self.win.open_game_setup(n["game_id"])
            else:
                self.win.show_game(n["game_id"])

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() == Qt.Key_Delete:
            self.delete_current()
        else:
            super().keyPressEvent(e)

    def delete_current(self) -> None:
        n = self._notification(self.list.currentItem())
        if n is not None:
            self.win.delete_notification(n["id"])

    def mark_all_read(self) -> None:
        self.win.mark_read(None)

    def clear_all(self) -> None:
        self.win.delete_notification(None)


class ModsPage(Page):
    """A game's mods, one row each, in a small card over the game's page. Enter (or Download) fetches the one on it
    (the server zips a folder first) or, while it is being fetched, asks to cancel it; Delete removes the copy
    already on this computer. Mods are only fetched, never installed. Each row shows its own progress, and where
    the file is once it is done."""

    title = "Mods"
    modal = True

    def __init__(self, win: "MainWindow", game: dict, mods: list[dict]):
        super().__init__()
        self.win, self.game, self.mods = win, game, mods
        note = QLabel(
            "Pick a mod to download it. Nothing is installed: the file is saved in "
            f"{win.app.mod_folder(game)}. A folder is zipped by the server first."
        )
        note.setWordWrap(True)
        self.list = QListWidget()
        self.download_button = QPushButton("Download")
        self.download_button.clicked.connect(lambda: self._current_then(self.fetch))
        self.delete_button = QPushButton("Delete")
        self.delete_button.setProperty("danger", True)
        self.delete_button.clicked.connect(lambda: self._current_then(self.delete))
        self.render()
        if self.list.count():
            self.list.setCurrentRow(0)
        self.list.itemActivated.connect(lambda _: self.download_button.setFocus())  # picking is not downloading: its button is
        self.list.currentRowChanged.connect(lambda _row: self._sync_buttons())
        win.app.bridge.activity.connect(self.render)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(note)
        lay.addWidget(self.list, 1)
        lay.addLayout(_row(self.download_button, self.delete_button))
        self._sync_buttons()

    def _local(self, mod: dict) -> list[Path]:
        return mods_download.local_files(self.win.app.mod_folder(self.game), mod)

    def render(self) -> None:
        """One row per mod: what it is, or how its fetch is going, or where its copy on this computer is."""
        app = self.win.app
        row = self.list.currentRow()
        self.list.clear()
        for mod in self.mods:
            key = (self.game["id"], mod["name"])
            if key in app.mod_jobs:
                stage, percent = app.mod_jobs[key]
                what = f"{stage}... {percent}%"
            elif key in app.mod_saved:
                what = f"Downloaded to {app.mod_saved[key]}"
            elif local := self._local(mod):
                what = f"Downloaded to {local[0]}"
            else:
                kind = "folder, zipped on download" if mod.get("kind") == "folder" else mod.get("kind", "file")
                what = f"{kind}, {fmt_bytes(mod.get('size_bytes') or 0)}"
            item = QListWidgetItem(f"{mod['name']}\n{what}")
            item.setData(Qt.UserRole, mod)
            self.list.addItem(item)
        if row >= 0:
            self.list.setCurrentRow(min(row, self.list.count() - 1))
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        item = self.list.currentItem()
        mod = item.data(Qt.UserRole) if item is not None else None
        busy = mod is not None and (self.game["id"], mod["name"]) in self.win.app.mod_jobs
        self.download_button.setEnabled(mod is not None)
        self.download_button.setText("Cancel fetching" if busy else "Download")
        self.delete_button.setEnabled(mod is not None and not busy and bool(self._local(mod)))

    def _current_then(self, action) -> None:
        item = self.list.currentItem()
        if item is not None:
            action(item)

    def focus_default(self) -> None:
        self.list.setFocus()

    def fetch(self, item: QListWidgetItem) -> None:
        mod = item.data(Qt.UserRole)
        app = self.win.app
        if (self.game["id"], mod["name"]) in app.mod_jobs:
            self.win.ask(f"Cancel fetching {mod['name']}?", lambda: app.cancel_mod(self.game, mod), danger=True, game=self.game["id"])
            return
        app.download_mod(self.game, mod)
        self.win.notify(f"Fetching the mod {mod['name']}")

    def delete(self, item: QListWidgetItem) -> None:
        """Remove the mod's copy from this computer, after asking."""
        mod = item.data(Qt.UserRole)
        files = self._local(mod)
        if not files:
            return
        names = ", ".join(p.name for p in files)
        self.win.ask(f"Delete {names} from this computer? The mod stays on the server.", lambda: self._delete(mod), danger=True, game=self.game["id"])

    def _delete(self, mod: dict) -> None:
        app = self.win.app
        try:
            removed = mods_download.remove_local(app.mod_folder(self.game), mod)
        except OSError as e:
            self.win.message(f"Could not delete {mod['name']}: {e}", "error")
            return
        app.mod_saved.pop((self.game["id"], mod["name"]), None)
        app.prune_mod_folder(self.game)
        self.win.notify(f"Deleted the mod {mod['name']} ({len(removed)} file{'s' if len(removed) != 1 else ''})")
        self.render()


def fresh_record(rec: InstalledGame) -> InstalledGame:
    """A page's copy of a game's record brought up to date in place. A start may have saved newer values from another thread
    (the verbs its pull installed), and saving the old copy, as `manager._update` saves all of it, would undo them."""
    stored = load_library().get(rec.game_id)
    if stored is not None:
        rec.__dict__.update(vars(stored))
    return rec


def add_option_button(
    win: "MainWindow", lay: QVBoxLayout, text: str, action, danger: bool = False, pop: int = 1
) -> QPushButton:
    """A row of an options page: one width for all, centered; choosing it closes `pop` pages (this one, and the menus
    below it that `action` is not to come back to; none for a row that opens a menu of its own) and runs `action`."""
    button = QPushButton(text)
    button.setProperty("danger", danger)
    button.setFixedWidth(OPTIONS_BUTTON_WIDTH)
    button.setMinimumHeight(button.sizeHint().height())  # a short window scrolls the list, it never squeezes a button
    button.clicked.connect(lambda: ([win.back() for _ in range(pop)], action()))
    lay.addWidget(button, 0, Qt.AlignHCenter)
    return button


def mark_custom(button: QPushButton, text: str, custom: bool) -> None:
    """Set a button's text and whether it is drawn in the second gradient (a setting that is not at its default)."""
    button.setText(text)
    button.setProperty("custom", custom)
    button.style().unpolish(button)
    button.style().polish(button)


class LinuxOptionsPage(Page):
    """What only a Linux install has: the launch engine, the Proton build, winecfg, winetricks, running a program in the
    prefix and where the prefix is."""

    modal = True
    compact = True
    compact_width = LINUX_OPTIONS_WIDTH + 80

    title = "Linux Options"

    def __init__(self, win: "MainWindow", page: "GamePage", rec: InstalledGame):
        super().__init__()
        self.win, self.rec = win, rec
        self.first: QPushButton | None = None
        self.engine_button: QPushButton | None = None
        self.language_button: QPushButton | None = None
        self.sandbox: Toggle | None = None
        self.xdg_local: Toggle | None = None
        content = QWidget()
        lay = QVBoxLayout(content)

        def add(text: str, action, pop: int = 2) -> QPushButton:
            # Two pages to close (this one and Options) unless the row opens a list that comes back here.
            button = add_option_button(win, lay, text, action, pop=pop)
            button.setFixedWidth(LINUX_OPTIONS_WIDTH)
            self.first = self.first or button
            return button

        if not rec.native:  # an engine is the layer a Windows game runs in: a Linux game on Linux has none
            self.engine_button = add("", lambda: page.choose_engine(rec), pop=0)
        if rec.native:
            self.sandbox = Toggle()
            self.sandbox.setChecked(bool(rec.sandbox and rec.sandbox_enabled))
            self.sandbox.toggled.connect(self._sandbox_toggled)
            row = switch_row(
                "Flatpak sandbox" + (f" ({rec.sandbox})" if rec.sandbox else ""),
                on_off_text(
                    "For a game started from a Flatpak app (itch's, say), which keeps its saves below ~/.var/app/<app>/.",
                    "its saves are looked for there and the game is started with those folders.",
                    "the usual ~/.config and ~/.local/share.",
                ),
                self.sandbox,
            )
            lay.addWidget(row, 0, Qt.AlignHCenter)
            self.xdg_local = Toggle()
            self.xdg_local.setChecked(rec.xdg_local)
            self.xdg_local.toggled.connect(self._xdg_local_toggled)
            row = switch_row(
                "Game's own XDG folders",
                on_off_text(
                    "Keeps the game's settings and saves with the game. MOG never moves or changes files between these folders and the "
                    "usual ones, in either direction: copy what you want to keep yourself.",
                    "the game is started with XDG_CONFIG_HOME, XDG_DATA_HOME and XDG_STATE_HOME inside its own folder (xdg/).",
                    "the usual ~/.config and ~/.local/share.",
                ),
                self.xdg_local,
            )
            lay.addWidget(row, 0, Qt.AlignHCenter)
        if not rec.native:
            add("Wine configuration (winecfg)", lambda: page.open_winecfg(rec))
            add("Winetricks", lambda: page.open_winetricks(rec), pop=0)
            self.language_button = add("", lambda: page.choose_language(rec), pop=0)
            add("Launch executable...", lambda: page.launch_in_prefix(rec), pop=0)
            add("Move prefix...", lambda: win.saves.relocate_prefix(rec), pop=0)
        if sync_enabled(rec, win.app.settings) and not rec.native:  # only a Wine prefix has a location
            add("Prefix location", lambda: win.saves.choose_prefix(rec))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(FitScrollArea(content))
        self.refresh()
        win.app.bridge.finished.connect(self._changed)  # a choice made in a list opened from here is applied in the background

    def _sandbox_set(self, on: bool) -> None:
        """The switch as it is, without it answering."""
        if self.sandbox is not None:
            self.sandbox.blockSignals(True)
            self.sandbox.setChecked(on)
            self.sandbox.blockSignals(False)

    def _sandbox_toggled(self, wanted: bool) -> None:
        rec, preference = self.rec, self.win.app.settings.launcher
        if wanted and not rec.sandbox:
            self._sandbox_found()
            return
        try:
            manager.set_sandbox_enabled(rec, wanted, preference)
        except (RuntimeError, OSError) as e:
            self.win.message(f"Could not change it: {e}", "error")
            self._sandbox_set(not wanted)
            return
        where = f"the folders of {rec.sandbox}" if wanted else "~/.config and ~/.local/share"
        self.win.notify(f"Saves of {rec.name} are looked for in {where} from now on")

    def _xdg_local_toggled(self, wanted: bool) -> None:
        try:
            manager.set_xdg_local(self.rec, wanted, self.win.app.settings.launcher)
        except (RuntimeError, OSError) as e:
            self.win.message(f"Could not change it: {e}", "error")
            self.xdg_local.blockSignals(True)
            self.xdg_local.setChecked(not wanted)
            self.xdg_local.blockSignals(False)
            return
        where = "the xdg folder of its own folder" if wanted else "~/.config and ~/.local/share"
        self.win.notify(f"{self.rec.name} is started with {where} from now on; its saves are looked for there")

    def _sandbox_found(self) -> None:
        """The game is not tied to a Flatpak app yet: look for the one it was started from (a folder named like the game in the app's
        own folders), and ask which when there are several."""
        rec = self.rec
        found = importer.sandbox_suggestions(rec)
        if not found:
            self._sandbox_set(False)
            self.win.message(
                f"No folder of {rec.name} was found in the folders of any Flatpak app. Start the game from the app, save once, "
                "close it and switch this on again.",
                "info",
            )
            return
        apps = list(dict.fromkeys(s.sandbox for s in found))

        def use(app: str) -> None:
            keys = [s.key for s in found if s.sandbox == app]
            try:
                manager.adopt_sandbox(rec, app, keys, self.win.app.settings.launcher)
            except (RuntimeError, OSError) as e:
                self.win.message(f"Could not change it: {e}", "error")
                self._sandbox_set(False)
                return
            self._sandbox_set(True)
            self.win.notify(f"Saves of {rec.name} are looked for in the folders of {app} from now on")

        if len(apps) == 1:
            use(apps[0])
            return

        def chosen(answer) -> None:
            if answer is None:
                self._sandbox_set(False)
            else:
                use(answer)

        self._sandbox_set(False)
        self.win.choose(
            "Which Flatpak app started the game?",
            f"{rec.name} has a folder in the sandbox of each of these.",
            [(f"{app}   ({sum(s.files for s in found if s.sandbox == app)} files)", app) for app in apps],
            chosen,
            game=rec.game_id,
        )

    def _changed(self, game_id: int, _error: str) -> None:
        if game_id == self.rec.game_id:
            self.refresh()

    def refresh(self) -> None:
        """What the engine and its version are now; one that is not the default shows in the second gradient."""
        rec = self.rec
        if self.engine_button is None:
            return
        engine = launcher_label(rec.launcher) if rec.launcher != "auto" else "default"
        version = rec.wine if (detect_launcher(effective_launcher(rec, self.win.app.settings.launcher)) == "wine") else rec.proton
        text = f"Engine: {engine}" + (f", {version}" if version and not rec.native else "")
        mark_custom(self.engine_button, text, rec.launcher != "auto" or bool(version and not rec.native))
        if self.language_button is not None:
            code = winetricks.locale_of(rec.winetricks)
            name = next((n for c, n, *_rest in winetricks.LANGUAGES if c == code), None)
            mark_custom(self.language_button, f"System language: {name or 'default'}", code is not None)

    def focus_default(self) -> None:
        if self.first:
            self.first.setFocus()
        elif self.sandbox is not None:
            self.sandbox.setFocus()


def has_linux_options(rec: InstalledGame) -> bool:
    """Whether a game has anything in its Linux Options: a Windows game its engine and prefix (once it has an executable), and a Linux
    game, wherever it came from (installed by MOG, found in its folders, added from outside), the Flatpak switch."""
    return True if rec.native else bool(rec.executable or not rec.imported)


class SavesOptionsPage(Page):
    """The save sync of one game: its switch, and, while it is on, backing up and restoring by hand."""

    modal = True
    compact = True

    title = "Saves"

    def __init__(self, win: "MainWindow", page: "GamePage", rec: InstalledGame):
        super().__init__()
        self.win, self.page, self.rec = win, page, rec
        self.sync = Toggle()
        self.sync.setChecked(sync_enabled(rec, win.app.settings))
        self.sync.toggled.connect(self._toggled)
        row = OptionRow(
            "Save sync (this game)",
            "Back this game's saves up to the server and bring newer ones from your other devices.",
            self.sync,
        )
        row.setFixedWidth(OPTIONS_BUTTON_WIDTH)
        self.actions = QVBoxLayout()
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.addWidget(row, 0, Qt.AlignHCenter)
        lay.addLayout(self.actions)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(FitScrollArea(content))
        self._fill()

    def _toggled(self, wanted: bool) -> None:
        self.page.set_save_sync(self.rec, wanted)
        self._fill()

    def _fill(self) -> None:
        """The buttons for backing up and restoring, which only mean something while the sync is on."""
        while self.actions.count():
            item = self.actions.takeAt(0)
            if widget := item.widget():
                widget.setParent(None)
                widget.deleteLater()
        if not sync_enabled(self.rec, self.win.app.settings):
            return
        rec, saves = self.rec, self.win.saves
        if rec.imported:
            add_option_button(self.win, self.actions, "Choose the saves' folders...", lambda: self.win.importing.choose_saves(rec), pop=2)
        add_option_button(self.win, self.actions, "Back up saves now", lambda: saves.backup_now(rec), pop=2)
        add_option_button(self.win, self.actions, "Restore a saved version...", lambda: saves.restore_pick(rec), pop=0)
        if not rec.imported:  # an added game's saves are the old ones already
            add_option_button(self.win, self.actions, "Import external saves...", lambda: self.win.external_saves.start(rec), pop=0)
        add_option_button(self.win, self.actions, "Define saves...", lambda: self.win.define_saves.start(rec), pop=0)
        if rec.game_id in saves.restoring:
            add_option_button(self.win, self.actions, "Cancel restoring saves", lambda: saves.cancel_restore(rec.game_id), pop=2)

    def focus_default(self) -> None:
        self.sync.setFocus()


class DefineSavesPage(Page):
    """What MOG backs up of one game, told by hand. The list holds the rules the server keeps: a blacklisted path (greyed, tagged
    blacklisted) is never backed up, a path added by hand always is. Enter on a rule takes it off, so a blacklisted path is
    backed up again the next time it is there."""

    modal = True
    title = "Define saves"

    def __init__(self, win: "MainWindow", flow, rec: InstalledGame, ctx, rules):
        super().__init__()
        self.win, self.flow, self.rec, self.ctx, self.rules = win, flow, rec, ctx, rules
        note = QLabel(
            f"What MOG backs up of {rec.name}. A blacklisted path is never backed up; one you add is always backed up. "
            "Enter on a rule takes it off. Shader and build caches that ports write are the usual ones to blacklist."
        )
        note.setWordWrap(True)
        self.list = EdgeList()
        self.list.itemActivated.connect(self._forget)
        self.empty = QLabel("No rules yet.")
        add = QPushButton("Add a file or folder...")
        add.clicked.connect(lambda: self.flow.add(self.rec, self.ctx, self))
        pattern = QPushButton("Add a pattern...")
        pattern.clicked.connect(lambda: self.flow.add_pattern(self.rec, self.ctx, self))
        files = QPushButton("Saved files...")
        files.clicked.connect(lambda: self.flow.files(self.rec, self.ctx, self))
        lay = QVBoxLayout(self)
        lay.addWidget(note)
        lay.addWidget(self.empty)
        lay.addWidget(self.list, 1)
        self.button_row = _row(add, pattern, files)
        lay.addLayout(self.button_row)
        self.set_rules(rules)

    def focus_default(self) -> None:
        self.list.setFocus()

    def set_rules(self, rules) -> None:
        self.rules = rules
        self.list.clear()
        for path in rules.blacklist:
            item = QListWidgetItem(f"{path}    [blacklisted]")
            item.setForeground(QBrush(QColor("#8b909c")))
            item.setData(Qt.UserRole, path)
            self.list.addItem(item)
        for path in rules.whitelist:
            item = QListWidgetItem(f"{path}    [added]")
            item.setData(Qt.UserRole, path)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        self.empty.setVisible(not self.list.count())

    def _forget(self, item: QListWidgetItem) -> None:
        self.flow.forget(self.rec, self.ctx, self, [item.data(Qt.UserRole)])


def _size_text(size: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


class SaveFilesPage(Page):
    """The files of one saved version on the server. Edit ticks files to take them out of the version, or to blacklist them (or
    take them off the blacklist); outside Edit, Enter on a blacklisted file takes its rule off. A blacklisted file is greyed and
    tagged. The server lists up to a thousand files of a version."""

    modal = True
    title = "Saved files"

    def __init__(self, win: "MainWindow", flow, rec: InstalledGame, ctx, version: dict, rules, parent=None):
        super().__init__()
        self.win, self.flow, self.rec, self.ctx, self.rules = win, flow, rec, ctx, rules
        self.version, self.editing, self.rules_page = version, False, parent  # the page of the rules beneath, kept up to date
        self.more = QLabel()
        self.more.setWordWrap(True)
        self.list = EdgeList()
        self.list.itemActivated.connect(self._activated)
        self.edit = QPushButton("Edit")
        self.edit.clicked.connect(self.toggle_edit)
        self.pick_all = QPushButton("Select all")
        self.pick_all.clicked.connect(self._select_all)
        self.delete = QPushButton("Delete from the server")
        self.delete.clicked.connect(self._delete)
        self.black = QPushButton("Blacklist")
        self.black.clicked.connect(lambda: self._rules(True))
        self.unblack = QPushButton("Un-blacklist")
        self.unblack.clicked.connect(lambda: self._rules(False))
        lay = QVBoxLayout(self)
        lay.addWidget(self.more)
        lay.addWidget(self.list, 1)
        self.button_row = _row(self.pick_all, self.delete, self.black, self.unblack, self.edit)
        lay.addLayout(self.button_row)
        self._fill()

    def focus_default(self) -> None:
        self.list.setFocus()

    def _files(self) -> list[dict]:
        return (self.version or {}).get("manifest") or []

    def _fill(self) -> None:
        ticked = set(self._ticked())
        self.list.clear()
        for f in self._files():
            blocked = self.rules.blocked(f["path"])
            item = QListWidgetItem(f"{f['path']}  ({_size_text(f['size'])})" + ("    [blacklisted]" if blocked else ""))
            item.setData(Qt.UserRole, f["path"])
            if blocked:
                item.setForeground(QBrush(QColor("#8b909c")))
            if self.editing:
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if f["path"] in ticked else Qt.Unchecked)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        hidden = (self.version or {}).get("file_count", 0) - len(self._files())
        self.more.setText(
            f"{self.version.get('file_count', 0)} files" + (f", {hidden} more than the server lists" if hidden > 0 else "")
            + (". Tick the files to act on, then use the buttons." if self.editing else ".")
        )
        for button in (self.pick_all, self.delete, self.black, self.unblack):
            button.setVisible(self.editing)
        self.edit.setText("Done" if self.editing else "Edit")

    def _ticked(self) -> list[str]:
        if not self.editing:
            return []
        return [
            self.list.item(i).data(Qt.UserRole)
            for i in range(self.list.count())
            if self.list.item(i).checkState() == Qt.Checked
        ]

    def toggle_edit(self) -> None:
        self.editing = not self.editing
        self._fill()
        self.list.setFocus()

    def _select_all(self) -> None:
        every = len(self._ticked()) != self.list.count()
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.Checked if every else Qt.Unchecked)

    def _activated(self, item: QListWidgetItem) -> None:
        if self.editing:
            item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)
            return
        covering = self.rules.covering(item.data(Qt.UserRole))
        if covering:
            self.flow.forget(self.rec, self.ctx, self, covering)

    def _delete(self) -> None:
        keys = self._ticked()
        if keys:
            self.flow.delete_files(self.rec, self.ctx, self, self.version, keys)
        else:
            self.win.notify("Tick the files first", "warning")

    def _rules(self, blacklist: bool) -> None:
        keys = self._ticked()
        if not keys:
            self.win.notify("Tick the files first", "warning")
        elif blacklist:
            self.flow.change(self.rec, self.ctx, self, "blacklist", keys)
        else:
            covering = sorted({rule for key in keys for rule in self.rules.covering(key)})
            if covering:
                self.flow.forget(self.rec, self.ctx, self, covering)
            else:
                self.win.notify("None of the ticked files is blacklisted", "warning")

    def set_rules(self, rules) -> None:
        self.rules = rules
        if self.rules_page is not None:
            self.rules_page.set_rules(rules)
        self._fill()

    def set_version(self, version: dict | None) -> None:
        """The version after files were taken out of it; None when nothing was left and it is gone."""
        if version is None:
            self.win.back()
            return
        self.version = version
        self._fill()


class UninstallOptionsPage(Page):
    """Taking a game off this device and/or its install cache off the server: each row asks before it does anything."""

    modal = True
    compact = True

    title = "Uninstall"

    def __init__(self, win: "MainWindow", page: "GamePage", rec: InstalledGame):
        super().__init__()
        self.first: QPushButton | None = None
        content = QWidget()
        lay = QVBoxLayout(content)
        partial = rec.state not in ("installed", "awaiting_executable")
        rows = [
            ("Discard the partial download" if partial else "Uninstall from this device", lambda: page.uninstall(rec)),
            (
                "Discard it and delete the server cache" if partial else "Uninstall and delete the server cache",
                lambda: page.uninstall(rec, and_server_cache=True),
            ),
            ("Delete server cache only", page.delete_server_cache),
        ]
        if page.game.get("gone"):  # no server entry: no cache of it there either
            rows = rows[:1]
        for text, action in rows:
            button = add_option_button(win, lay, text, action, danger=True, pop=2)
            self.first = self.first or button
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(FitScrollArea(content))

    def focus_default(self) -> None:
        if self.first:
            self.first.setFocus()


class UserMenuPage(Page):
    """The menu under the user's picture as a card of the window, with the same rows (the actions of `MainWindow.user_menu`,
    as they are when it opens). The pad and the keyboard open this one: on Wayland a popup menu needs input the window
    itself received, which a pad read from the device never is, so the popup would not appear."""

    modal = True
    compact = True

    title = "Menu"

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.first: QPushButton | None = None
        content = QWidget()
        lay = QVBoxLayout(content)
        for action in win.user_menu.actions():
            if action.isSeparator() or not action.isVisible() or not action.isEnabled():
                continue
            button = add_option_button(win, lay, action.text(), action.trigger)
            self.first = self.first or button
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(FitScrollArea(content))

    def focus_default(self) -> None:
        if self.first:
            self.first.setFocus()


class OptionsPage(Page):
    """The less common actions of a game: launch engine, shortcuts, and deleting it here or on the server."""

    modal = True
    compact = True

    title = "Options"

    def __init__(self, win: "MainWindow", page: "GamePage", rec: InstalledGame | None):
        super().__init__()
        self.win = win
        self.first: QPushButton | None = None
        content = QWidget()
        lay = QVBoxLayout(content)

        def add(text: str, action, danger: bool = False, pop: int = 1) -> None:
            button = add_option_button(win, lay, text, action, danger, pop)
            self.first = self.first or button

        gid = rec.game_id if rec else (getattr(page, "game", None) or {}).get("id")
        if rec and rec.state == "installed" and installdirs.present(rec):
            if sys.platform.startswith("linux") and has_linux_options(rec):
                add("Linux Options", lambda: win.push(LinuxOptionsPage(win, page, rec)), pop=0)
            add("Shortcuts / executable", lambda: page.choose_executable(rec))
            gone = bool((getattr(page, "game", None) or {}).get("gone"))  # the server has no entry to refresh from or check against
            if not gone:
                add("Refresh metadata", lambda: page.refresh_metadata(rec))
            if not rec.imported and not gone:  # the files of a game from outside MOG are not the server's to check
                add("Repair: check the installed files", lambda: page.repair(rec))
            add("Saves...", lambda: win.push(SavesOptionsPage(win, page, rec)), pop=0)
            if sys.platform != "win32" and not rec.external_id:
                add("Browser game..." if not rec.web_origin else "Browser game: stop using MOG's browser...", lambda: page.web_game_options(rec))
            if rec.imported and not rec.external_id:  # a launcher's folder stays its own: it updates it, MOG never moves it
                add("Move into MOG...", lambda: win.importing.move_into_mog(rec, page.rebuild), True)
            elif not rec.imported:
                add("Nuke custom settings", lambda: page.nuke_settings(rec), True)
                if rec.moved_from:  # it was moved into MOG from outside: it can go back where it was
                    add("Put it back...", lambda: win.importing.put_back(rec, page.rebuild), True)
        if rec and rec.imported:
            add("Remove from MOG...", lambda: win.importing.remove(rec, page.rebuild), True)
        elif rec:
            add("Uninstall...", lambda: win.push(UninstallOptionsPage(win, page, rec)), True, pop=0)
        elif has_no_files(getattr(page, "game", None) or {}):  # the server has no files and this computer no record: add it from here
            add("Add from this computer...", win.importing.start)
        else:
            add("Delete server cache only", page.delete_server_cache, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(FitScrollArea(content))

    def focus_default(self) -> None:
        if self.first:
            self.first.setFocus()


class ChoicePage(Page):
    """A list to pick one answer from, then OK. Picking an entry (a click, Enter or A) only selects it and moves on to the
    next control; OK is what answers. `skip` adds a red button that answers None; Esc or Back leaves without answering;
    with a `skip` button the page needs no Close of its own."""

    modal = True

    def __init__(
        self, win: "MainWindow", title: str, text: str, options: list, on_choose, skip: str | None = None,
        game: int | None = None,
    ):
        super().__init__()
        self.title, self.win, self.on_choose = title, win, on_choose
        self.show_close = skip is None
        note = QLabel(text)
        note.setWordWrap(True)
        self.list = EdgeList()
        for label, value in options:
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, value)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        self.list.itemActivated.connect(lambda _: self.focusNextChild())  # picking is not confirming
        ok = QPushButton("OK")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        buttons = [ok]
        if skip is not None:
            skip_button = QPushButton(skip)
            skip_button.setProperty("danger", True)
            skip_button.clicked.connect(self.skip)
            buttons.append(skip_button)
        lay = QVBoxLayout(self)
        if header := game_header(win, game):
            lay.addWidget(header)
        lay.addWidget(note)
        lay.addWidget(self.list, 1)
        self.button_row = _centered_row(*buttons)
        lay.addLayout(self.button_row)

    def focus_default(self) -> None:
        self.list.setFocus()

    def choose(self, item: QListWidgetItem) -> None:
        value = item.data(Qt.UserRole)
        self.win.back()
        self.on_choose(value)

    def accept(self) -> None:
        if self.list.currentItem() is not None:
            self.choose(self.list.currentItem())

    def skip(self) -> None:
        self.win.back()
        self.on_choose(None)


class ChecklistPage(Page):
    """A list to tick any number of entries from, then Done. With `exclusive` (a function from an entry's value to its key),
    only one entry of a key stays ticked: ticking another takes the tick off the one before. `extra` is a button, (text,
    function of this page), that sits before Done. With `search`, a field above the list narrows it to the entries that hold
    what is typed (any of the words, in the label or the value); the ones hidden keep their tick and are still handed over."""

    modal = True

    def __init__(self, win: "MainWindow", title: str, text: str, items: list, on_done, exclusive=None, extra=None, search=False):
        super().__init__()
        self.title, self.win, self.on_done, self.exclusive = title, win, on_done, exclusive
        note = QLabel(text)
        note.setWordWrap(True)
        self.list = EdgeList()
        for label, value, *ticked in items:  # an entry may say it starts ticked
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, value)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if ticked and ticked[0] else Qt.Unchecked)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        self.list.itemActivated.connect(self.toggle)
        done = QPushButton("Done")
        done.clicked.connect(self.finish)
        buttons = [done]
        if extra is not None:
            more = QPushButton(extra[0])
            more.clicked.connect(lambda: extra[1](self))
            buttons.insert(0, more)
        self.search = None
        lay = QVBoxLayout(self)
        lay.addWidget(note)
        if search:
            self.search = SearchBox()
            self.search.setPlaceholderText("Search")
            self.search.textChanged.connect(self.narrow)
            lay.addWidget(self.search)
        lay.addWidget(self.list, 1)
        self.button_row = _row(*buttons)
        lay.addLayout(self.button_row)

    def focus_default(self) -> None:
        self.list.setFocus()

    def narrow(self, text: str) -> None:
        """Show only the entries whose label or value holds every word of `text` (all, when it is empty)."""
        words = text.lower().split()
        first = None
        for i in range(self.list.count()):
            item = self.list.item(i)
            haystack = f"{item.text()} {item.data(Qt.UserRole)}".lower()
            hide = not all(w in haystack for w in words)
            item.setHidden(hide)
            if first is None and not hide:
                first = item
        current = self.list.currentItem()
        if first is not None and (current is None or current.isHidden()):
            self.list.setCurrentItem(first)

    def toggle(self, item: QListWidgetItem) -> None:
        ticked = item.checkState() != Qt.Checked
        item.setCheckState(Qt.Checked if ticked else Qt.Unchecked)
        if ticked:
            self._one_for_the_key(item)

    def _one_for_the_key(self, ticked: QListWidgetItem) -> None:
        if self.exclusive is None:
            return
        key = self.exclusive(ticked.data(Qt.UserRole))
        for i in range(self.list.count()):
            other = self.list.item(i)
            if other is not ticked and self.exclusive(other.data(Qt.UserRole)) == key:
                other.setCheckState(Qt.Unchecked)

    def add_entry(self, label: str, value: str) -> None:
        """An entry made by hand, ticked (or the one already listed for that value), and the list is on it."""
        item = next((self.list.item(i) for i in range(self.list.count()) if self.list.item(i).data(Qt.UserRole) == value), None)
        if item is None:
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, value)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            self.list.addItem(item)
        if self.search is not None and item.isHidden():
            self.search.clear()  # an entry just added is shown, not left out of the search
        item.setCheckState(Qt.Checked)
        self._one_for_the_key(item)
        self.list.setCurrentItem(item)

    def finish(self) -> None:
        picked = [
            self.list.item(i).data(Qt.UserRole)
            for i in range(self.list.count())
            if self.list.item(i).checkState() == Qt.Checked
        ]
        self.win.back()
        self.on_done(picked)


class NamePage(Page):
    """One line of text to type, with the initial value selected: OK hands it over. Back leaves without."""

    modal = True
    compact = True
    close_text = "Back"
    close_danger = True

    def __init__(self, win: "MainWindow", title: str, note: str, default: str, on_done):
        super().__init__()
        self.title, self.win, self.on_done = title, win, on_done
        self.field = QLineEdit(default)
        self.field.returnPressed.connect(self.accept)
        ok = QPushButton("OK")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        text = QLabel(note)
        text.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.addWidget(text)
        lay.addWidget(self.field)
        self.button_row = _row(ok)  # the card's Back joins this row, after OK
        lay.addLayout(self.button_row)

    def focus_default(self) -> None:
        self.field.setFocus()
        self.field.selectAll()

    def accept(self) -> None:
        name = " ".join(self.field.text().split())
        if not name:
            self.win.notify("Type a name", "warning")
            return
        self.win.back()
        self.on_done(name)


class EntriesPage(Page):
    """A list of entries to add to and take from, the same for the launch arguments and the winetricks settings. Type in the
    field and press + (or Enter): what is typed is split into entries, each of which shows in the list with a - that takes
    it out (Enter or A on an entry does the same). OK hands the list over; Back, in red beside OK, leaves without."""

    modal = True
    compact = True
    close_text = "Back"
    close_danger = True  # leaving drops what was added

    def __init__(self, win, title, note, placeholder, entries, split, check, on_done, limit, key=None):
        super().__init__()
        self.title, self.win, self.on_done = title, win, on_done
        self.split, self.check, self.limit, self.key = split, check, limit, key
        self.list = EdgeList()
        for entry in entries:
            self._append(entry)
        self.list.itemActivated.connect(self._take_out)
        self.field = QLineEdit()
        self.field.setPlaceholderText(placeholder)
        self.field.returnPressed.connect(self.add)
        plus = QPushButton("+")
        plus.setToolTip("Add what is typed")
        plus.clicked.connect(self.add)
        ok = QPushButton("OK")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        text = QLabel(note)
        text.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.addWidget(text)
        lay.addWidget(self.list, 1)
        typing = QHBoxLayout()
        typing.addWidget(self.field, 1)
        typing.addWidget(plus)
        lay.addLayout(typing)
        self.button_row = _row(ok)  # the card's Back joins this row, after OK
        lay.addLayout(self.button_row)

    def focus_default(self) -> None:
        self.field.setFocus()

    def listed(self) -> list[str]:
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]

    def _append(self, entry: str) -> None:
        item = QListWidgetItem()
        item.setData(Qt.UserRole, entry)
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(6, 2, 6, 2)
        line.addWidget(QLabel(entry), 1)
        minus = QPushButton("\u2212")  # the minus sign: it takes this entry out
        minus.setFixedWidth(32)
        minus.setFocusPolicy(Qt.NoFocus)  # the pad takes an entry out with A on it; this is for a click
        minus.setToolTip("Take it out")
        minus.clicked.connect(lambda: self._take_out(item))
        line.addWidget(minus)
        item.setSizeHint(row.sizeHint())
        self.list.addItem(item)
        self.list.setItemWidget(item, row)

    def _take_out(self, item: QListWidgetItem) -> None:
        row = self.list.row(item)
        if row >= 0:
            self.list.takeItem(row)

    def add(self) -> bool:
        """What is typed, as entries after the ones listed (one that is there is not added again; with a key, a new entry
        replaces the one with the same key), and the field is empty. False, with a message, when something typed is not valid."""
        typed = self.split(self.field.text())
        for entry in typed:
            problem = self.check(entry)
            if problem:
                self.win.notify(problem, "warning")
                return False
        for entry in typed:
            if self.key is not None:
                for i in reversed(range(self.list.count())):
                    if self.key(self.list.item(i).data(Qt.UserRole)) == self.key(entry):
                        self.list.takeItem(i)
            if entry not in self.listed() and self.list.count() < self.limit:
                self._append(entry)
        self.field.clear()
        self.field.setFocus()
        return True

    def accept(self) -> None:
        if self.add():  # what is typed and not added is taken too
            self.win.back()
            self.on_done(self.listed())


class SettingPage(EntriesPage):
    """Winetricks settings made by hand: `vd=1280x1024 renderer=gdi`, as many as needed. A name has one value, so a later
    entry for a name replaces the earlier. OK ticks them in the winetricks list."""

    def __init__(self, win: "MainWindow", on_done):
        super().__init__(
            win,
            "Add settings",
            "Each setting is name=value, e.g. vd=1280x1024. A name has one value: the one added last for it is kept.",
            "e.g. vd=1280x1024 renderer=gdi",
            [],
            str.split,
            self._problem,
            on_done,
            winetricks.MAX_VERBS,
            key=winetricks.key_of,
        )

    @staticmethod
    def _problem(entry: str) -> str | None:
        if "=" not in entry or not winetricks.is_verb(entry):
            return (
                f"{entry}: a setting is name=value, the name lowercase letters, digits and _ . - and the value letters, "
                "digits and _ . , : + - (no spaces)"
            )
        return None


class SteamAccountsPage(Page):
    """Which Steam accounts MOG and its installed games go into. "All users" takes every account, present and future;
    Continue takes the ticked ones, and none turns the integration off."""

    modal = True
    title = "Steam integration"

    def __init__(self, win: "MainWindow", users: list[Path], chosen: list[str] | None, on_done):
        super().__init__()
        self.win, self.on_done = win, on_done
        note = QLabel("Do you want to add MOG and its installed games to Steam?")
        note.setWordWrap(True)
        self.list = EdgeList()
        for user in users:
            item = QListWidgetItem(f"{selfsteam.label(user, users)} ({user.name})")
            item.setData(Qt.UserRole, user.name)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if chosen is None or user.name in chosen else Qt.Unchecked)
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        self.list.itemActivated.connect(self.toggle)
        self.everyone = QPushButton("All users")
        self.everyone.setDefault(True)
        self.everyone.clicked.connect(lambda: self.finish(None))
        go = QPushButton("Continue")
        go.clicked.connect(lambda: self.finish(self.ticked()))
        lay = QVBoxLayout(self)
        lay.addWidget(note)
        lay.addWidget(self.list, 1)
        self.button_row = _centered_row(self.everyone, go)
        lay.addLayout(self.button_row)

    def focus_default(self) -> None:
        self.everyone.setFocus()

    def ticked(self) -> list[str]:
        return [
            self.list.item(i).data(Qt.UserRole) for i in range(self.list.count()) if self.list.item(i).checkState() == Qt.Checked
        ]

    def toggle(self, item: QListWidgetItem) -> None:
        item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)

    def finish(self, accounts: list[str] | None) -> None:
        self.win.back()
        self.on_done(accounts)


class SideList(QListWidget):
    """A list that hands the focus to the one beside it on Left and Right (a pad has no mouse)."""

    sideways = Signal(int)  # -1 for the list on the left, 1 for the one on the right
    hands_down = False  # Down from the last row goes on to the buttons below

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() in (Qt.Key_Left, Qt.Key_Right):
            self.sideways.emit(-1 if e.key() == Qt.Key_Left else 1)
        elif e.key() == Qt.Key_Down and self.hands_down and self.currentRow() >= self.count() - 1:
            self.focusNextChild()
        else:
            super().keyPressEvent(e)


SHOW_ALL = "\0all"  # the last row of the versions: it opens the list of every release
PROTON_ENGINES = ("faugus", "umu", "proton")


def proton_fetch(url: str) -> bytes:
    """GitHub's release lists for the Proton versions on offer; offline, the cached list (or the finished majors) is shown instead."""
    if not connectivity.internet_ok():
        raise RuntimeError("no internet connection")
    return fetch_url(url, timeout=5.0 if connectivity.is_offline() else 30.0)


class EnginePage(Page):
    """One game's launch engine on the left and, beside it, what that engine can run: the versions it supports or has
    installed on this device. Picking only selects (Enter moves on to the next control); OK applies both, and Default selects
    the default engine and version."""

    modal = True

    title = "Engine and version"

    def __init__(self, win: "MainWindow", rec: InstalledGame, on_done, releases: list[str] = (), on_all=None):
        super().__init__()
        self.win, self.rec, self.on_done, self.releases = win, rec, on_done, list(releases)
        self.on_all = on_all  # opens the list of every release; it calls `add_version` with the one that was picked and installed
        self.engines = SideList()
        self.versions = SideList()
        for widget in (self.engines, self.versions):
            widget.setWordWrap(True)  # a long label wraps, and a list never scrolls sideways
            widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        default = detect_launcher(win.app.settings.launcher)
        entries = [("auto", f"Default: {launcher_label(default) if default else 'none found'}")]
        entries += [(name, launcher_label(name)) for name in available_launchers()]
        for key, text in entries:
            item = QListWidgetItem(text + ("   \u2713" if key == rec.launcher else ""))
            item.setData(Qt.UserRole, key)
            self.engines.addItem(item)
            if key == rec.launcher:
                self.engines.setCurrentItem(item)
        if not self.engines.currentItem():
            self.engines.setCurrentRow(0)
        self.engines.currentItemChanged.connect(lambda *_: self._fill_versions())
        self.versions.hands_down = True
        self.engines.itemActivated.connect(lambda _item: self.versions.setFocus())
        self.engines.sideways.connect(lambda step: self.versions.setFocus() if step > 0 else None)
        self.versions.itemActivated.connect(self._activated)
        self.versions.sideways.connect(lambda step: self.engines.setFocus() if step < 0 else None)
        self.defaults = QPushButton("Default")
        self.defaults.setToolTip("Select the default engine and its default version")
        self.defaults.clicked.connect(self.select_defaults)
        self.ok = QPushButton("OK")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.confirm)
        note = QLabel(
            "Pick the engine, then one of its versions. Faugus, umu and Proton run Proton builds (the last Proton-GE of each "
            "major is offered, and downloaded when chosen); Wine runs the system's or a build Lutris or Bottles keeps."
        )
        note.setWordWrap(True)
        lists = QHBoxLayout()
        for heading, widget in (("Engine", self.engines), ("Version", self.versions)):
            column = QVBoxLayout()
            label = QLabel(heading)
            label.setStyleSheet("font-weight: bold;")
            column.addWidget(label)
            column.addWidget(widget, 1)
            lists.addLayout(column, 1)
        lay = QVBoxLayout(self)
        lay.addLayout(lists, 1)
        lay.addWidget(note)
        self.button_row = _centered_row(self.defaults, self.ok)  # the Back button joins it
        lay.addLayout(self.button_row)
        self._fill_versions()

    def engine(self) -> str:
        """The engine on the left that will run the game: the one picked, or, for Default, the launcher in Settings."""
        key = self.engines.currentItem().data(Qt.UserRole)
        return (detect_launcher(self.win.app.settings.launcher) or "") if key == "auto" else key

    def _current_version(self, engine: str) -> str:
        return (self.rec.wine if engine == "wine" else self.rec.proton) or ""

    def _activated(self, item: QListWidgetItem) -> None:
        if item.data(Qt.UserRole) == SHOW_ALL:
            self.show_all()
        else:
            self.ok.setFocus()

    def show_all(self) -> None:
        if self.on_all is not None:
            self.on_all(self)

    def add_version(self, name: str) -> None:
        """A version picked in the list of every release (and installed by now): it is shown with the others and selected."""
        if name not in self.releases:
            self.releases.append(name)
        self._fill_versions()
        for row in range(self.versions.count()):
            if self.versions.item(row).data(Qt.UserRole) == name:
                self.versions.setCurrentRow(row)
        self.versions.setFocus()

    def _fill_versions(self) -> None:
        """What the engine now on the left can run, the game's own choice ticked."""
        engine = self.engine()
        self.versions.clear()
        if self.rec.native:
            self.versions.addItem("A Linux game runs as it is: it has no versions")
            self.versions.item(0).setFlags(Qt.NoItemFlags)
            return
        listed = engine_versions(engine, self.releases)
        wanted = self._current_version(engine)
        if wanted and wanted not in {v.key for v in listed}:
            listed.append(Version(wanted, f"{wanted} (not on this device)", False))
        for version in listed:
            item = QListWidgetItem(version.label + ("   \u2713" if version.key == wanted else ""))
            item.setData(Qt.UserRole, version.key)
            self.versions.addItem(item)
            if version.key == wanted:
                self.versions.setCurrentItem(item)
        if not self.versions.currentItem() and self.versions.count():
            self.versions.setCurrentRow(0)
        if not listed:
            self.versions.addItem("This engine has no versions to pick")
            self.versions.item(0).setFlags(Qt.NoItemFlags)
        elif engine in PROTON_ENGINES and self.on_all is not None:
            more = QListWidgetItem("Show all versions...")
            more.setData(Qt.UserRole, SHOW_ALL)
            self.versions.addItem(more)

    def focus_default(self) -> None:
        self.engines.setFocus()

    def select_defaults(self) -> None:
        """Select the default engine and, in the list beside it, the engine's own pick; nothing is applied until OK."""
        self.engines.setCurrentRow(0)  # fills the versions again
        if self.versions.count() and self.versions.item(0).flags() & Qt.ItemIsEnabled:
            self.versions.setCurrentRow(0)

    def confirm(self) -> None:
        engine = self.engines.currentItem().data(Qt.UserRole)
        item = self.versions.currentItem()
        version = item.data(Qt.UserRole) if item is not None and item.flags() & Qt.ItemIsEnabled else ""
        if version == SHOW_ALL:  # not a version: OK on that row opens the list
            self.show_all()
            return
        self.win.back()
        self.on_done(engine, version or "")


class KeyButton(QPushButton):
    """A key; the D-pad moves over the grid instead of down the tab order."""

    def __init__(self, page: "KeyboardPage", key: str, row: int, col: int):
        super().__init__(keyboard.LABELS.get(key, key))
        self.page, self.key, self.pos_in_grid = page, key, (row, col)
        self.setObjectName("key")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(46)
        self.clicked.connect(lambda: page.press(key))

    def keyPressEvent(self, e: QKeyEvent) -> None:
        steps = {Qt.Key_Up: (-1, 0), Qt.Key_Down: (1, 0), Qt.Key_Left: (0, -1), Qt.Key_Right: (0, 1)}
        if e.key() in steps:
            self.page.move(self.pos_in_grid, *steps[e.key()])
        else:
            super().keyPressEvent(e)


class KeyboardPage(Page):
    """In-app on-screen keyboard that types into `target`; A presses a key, B cancels."""

    title = "Type"

    def __init__(self, win: "MainWindow", target: QWidget):
        super().__init__()
        self.win, self.target = win, target
        self.password = isinstance(target, QLineEdit) and target.echoMode() != QLineEdit.Normal
        text = target.text() if isinstance(target, QLineEdit) else target.toPlainText()
        self.buffer = keyboard.TextBuffer(text)
        self.display = QLabel()
        self.display.setStyleSheet("font-size: 22px; padding: 10px; background: #1e232b; border-radius: 8px;")
        self.display.setWordWrap(True)
        board = QWidget()
        rows = QVBoxLayout(board)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(6)
        self.keys: list[list[KeyButton]] = []
        for r, row in enumerate(keyboard.ROWS):
            line = QHBoxLayout()
            line.setSpacing(6)
            buttons = []
            for c, key in enumerate(row):
                btn = KeyButton(self, key, r, c)
                line.addWidget(btn, keyboard.WIDE.get(key, 1))
                buttons.append(btn)
            self.keys.append(buttons)
            rows.addLayout(line)
        lay = QVBoxLayout(self)
        lay.addStretch()
        lay.addWidget(self.display)
        lay.addWidget(board)
        self._refresh()

    def focus_default(self) -> None:
        self.keys[1][0].setFocus()

    def _refresh(self) -> None:
        shown = "\u2022" * len(self.buffer.text) if self.password else self.buffer.text
        self.display.setText(shown[: self.buffer.pos] + "|" + shown[self.buffer.pos :])
        for row in self.keys:
            for btn in row:
                if len(btn.key) == 1:
                    btn.setText(btn.key.upper() if self.buffer.shift else btn.key)

    def press(self, key: str) -> None:
        result = self.buffer.press(key)
        self._refresh()
        if result is None:
            return
        self.win.back()
        if result == keyboard.DONE:
            if isinstance(self.target, QLineEdit):
                self.target.setText(self.buffer.text)
                self.target.setCursorPosition(self.buffer.pos)
            else:
                self.target.setPlainText(self.buffer.text)
        self.target.setFocus()

    def move_cursor(self, delta: int) -> None:
        self.buffer.move(delta)
        self._refresh()

    def move(self, at: tuple[int, int], d_row: int, d_col: int) -> None:
        r, c = keyboard.neighbour(*at, d_row, d_col)
        self.keys[r][c].setFocus()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() == Qt.Key_Backspace:
            self.press(keyboard.BACKSPACE)
        elif e.text() and e.text().isprintable():
            self.buffer.insert(e.text())
            self._refresh()
        else:
            super().keyPressEvent(e)


def version_label(game: dict, libraries: list[dict]) -> str:
    """A version is told apart by its folder or file name (and library, when there are several)."""
    name = game["fs_name"]
    if len(libraries) > 1:
        lib = next((lib["name"] for lib in libraries if lib["id"] == game.get("library_id")), "")
        if lib:
            name += f" [{lib}]"
    return name


# The picker's "just extract" entry: install the game's own files as they are, with nothing run.
EXTRACT_AS_IS = {"extract_only": True}


class InstallerRow(QFrame):
    """One installer as a big label: a flag on the left, its place in the install order and Up and Down when it is
    ticked. A row that cannot run in a chain (the server's own choice, a disc or an archive) has no flag."""

    toggled = Signal(bool)
    moved = Signal(int)

    def __init__(
        self, text: str, flag: bool, place: int | None = None, first: bool = False, last: bool = False, tag: str | None = None
    ):
        super().__init__()
        self.setObjectName("installerRow")
        self.setProperty("ticked", place is not None)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 10, 8)
        row.setSpacing(12)
        self.check = None
        if flag:
            self.check = CheckBox()
            self.check.setFocusPolicy(Qt.NoFocus)  # the list keeps the focus; a click or Enter/Space ticks the row
            self.check.setChecked(place is not None)
            self.check.clicked.connect(lambda _=False: self.toggled.emit(self.check.isChecked()))
            row.addWidget(self.check)
        if place is not None:
            number = QLabel(str(place))
            number.setObjectName("rowNumber")
            number.setFixedSize(34, 34)
            number.setAlignment(Qt.AlignCenter)
            row.addWidget(number)
        self.tag = None
        if tag:  # the same pill the server's pages use: "game" is outlined, any other kind dashed
            self.tag = QLabel(tag)
            self.tag.setObjectName("rowTag")
            self.tag.setProperty("kind", "game" if tag == "game" else "other")
            self.tag.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
            self.tag.setFixedHeight(26)
            row.addWidget(self.tag, 0, Qt.AlignVCenter)
        # A file name has no spaces to wrap at: an invisible break after its separators lets a long one wrap, not be cut.
        self.label = QLabel(re.sub(r"([_./\-()\[\]])", "\\1\u200b", text))
        self.label.setWordWrap(True)
        row.addWidget(self.label, 1)
        self.arrows: list[QPushButton] = []
        self.label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        if place is not None:
            for glyph, step, off in (("\u25B2", -1, first), ("\u25BC", 1, last)):
                button = QPushButton(glyph)
                button.setObjectName("rowArrow")
                button.setFocusPolicy(Qt.NoFocus)
                button.setEnabled(not off)
                button.clicked.connect(lambda _=False, st=step: self.moved.emit(st))
                row.addWidget(button)
                self.arrows.append(button)

    def set_current(self, on: bool) -> None:
        """Fill the row when it is the one the keyboard or pad is on."""
        self.setProperty("current", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def select_arrow(self, which: int | None) -> None:
        """Mark the arrow the keyboard or pad is on (0 up, 1 down), or none."""
        for i, button in enumerate(self.arrows):
            button.setProperty("picked", which == i)
            button.style().unpolish(button)
            button.style().polish(button)

    def height_for(self, width: int) -> int:
        """How tall the row is when it is `width` wide: its label's lines beside the flag, the number and the arrows."""
        self.ensurePolished()
        self.label.ensurePolished()
        row = self.layout()
        others = [row.itemAt(i).widget() for i in range(row.count()) if row.itemAt(i).widget() is not self.label]
        fixed = sum(w.sizeHint().width() for w in others) + row.spacing() * len(others) + 12 + 10
        return max(56, self.label.heightForWidth(max(120, width - fixed)) + 24)


class InstallerPickerPage(Page):
    """The installers of every version of a title, each under its version, to pick which one to run. Tick the ones to
    run (the flag on the left): they come to the top, numbered in the order they will be installed, and the arrows on
    the row change it (Right and Left walk onto them, Enter moves the row). With two or more ticked, Install runs them
    one after another in one install; the first is the game, the others are patches. "Just copy the files" is a row like an
    installer, the first of each version: ticked, it is the game (always the first, the patches come after it).
    It opens only when there is something to disambiguate: `needed` is when the server has already tried and could not
    tell which one, and otherwise there are several installers to put in order. `saved` is the order the server
    remembers for the game: ticked from the start."""

    modal = True

    title = "Choose an installer"
    close_text = "Cancel"
    close_danger = True
    ROW_BORDER = 2  # a row's own frame in the list, with its 1px padding: ROW_FRAME is what it takes in height
    ROW_FRAME = 6

    def __init__(
        self, win: "MainWindow", page: "GamePage", group: Group, needed: bool = False, saved: list[dict] | None = None
    ):
        super().__init__()
        self.win, self.page, self.group, self.needed = win, page, group, needed
        gid = page.game["id"]
        self.order: list[tuple[int, str, str | None]] = [(gid, step["path"], step.get("source_path")) for step in saved or []]
        self.found: dict[int, list[dict] | str] = {}
        self.portable: set[int] = set()  # versions the server found no installer in: probably the game itself
        self.inside: dict[tuple[int, str], list[dict] | None] = {}  # what is inside each disc or archive; None while unread
        self.rows: dict[tuple[int, str, str | None], tuple[dict, dict | None]] = {}  # key -> (version, installer), as drawn
        self.arrow: int | None = None  # the arrow of the current row the keyboard is on: 0 up, 1 down
        self.list = EdgeList()  # hands focus on past its last row, so the buttons below can be reached
        self.list.setSpacing(2)
        self.list.setMinimumHeight(260)
        # Rows are big labels that sit close together: the item's own border and padding are thin (ROW_FRAME in all).
        self.list.setStyleSheet(
            f"QListWidget::item {{ padding: 1px; border: {self.ROW_BORDER}px solid transparent; border-radius: 10px; }}"
            "QListWidget::item:selected { border-color: transparent; background: transparent; }"  # the row fills itself
        )
        self.list.itemActivated.connect(self._activated)  # Enter, or the pad's A: ticks the row
        self.list.currentItemChanged.connect(lambda *_: self._row_changed())
        self.list.installEventFilter(self)  # Right and Left walk onto the arrows of a ticked row
        QShortcut(QKeySequence(Qt.Key_Space), self.list, activated=self._toggle_current, context=Qt.WidgetShortcut)
        self.ok = QPushButton("Install")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.accept)
        self.ok.installEventFilter(self)  # the arrows walk between the buttons, as they are laid out
        self.status = QLabel("Looking for installers...")
        lay = QVBoxLayout(self)
        lay.addWidget(self.status)
        lay.addWidget(self.list, 1)
        self.button_row = _centered_row(self.ok)
        lay.addLayout(self.button_row)
        win.app.bridge.installers.connect(self.on_installers)
        win.app.bridge.inside.connect(self.on_inside)
        for version in group.versions:
            win.app.load_installers(version["id"])
        self.render()

    def focus_default(self) -> None:
        self.list.setFocus()

    def on_installers(self, game_id: int, candidates, error: str, portable: bool = False) -> None:
        if game_id in {v["id"] for v in self.group.versions}:
            self.found[game_id] = candidates if candidates is not None else error
            if portable:
                self.portable.add(game_id)
            for source in addons.sources(candidates or []):  # the installers of a disc are in it, not beside it
                self.inside.setdefault((game_id, source["path"]), None)
                self.win.app.load_inside(game_id, source["path"])
            self.render()

    def on_inside(self, game_id: int, source: str, found) -> None:
        if game_id in {v["id"] for v in self.group.versions}:
            self.inside[(game_id, source)] = found or []  # unreadable counts as empty: nothing is shown inside it
            self.render()

    def flat(self, version: dict) -> list[dict]:
        """The version's candidates with the installers found inside its discs and archives right after each, and the
        copy of its files before them all."""
        found = self.found.get(version["id"])
        if not isinstance(found, list):
            return [addons.copy_entry()]
        known = {src: raw for (gid, src), raw in self.inside.items() if gid == version["id"] and raw}
        return [addons.copy_entry(), *addons.with_inside(found, known)]

    @staticmethod
    def _key_of(pick: tuple[dict, dict | None]) -> tuple[int, str, str | None]:
        version, cand = pick
        return (version["id"], "" if cand is None else cand["path"], None if cand is None else cand.get("source_path"))

    @classmethod
    def _key(cls, item: QListWidgetItem | None) -> tuple[int, str, str | None] | None:
        picked = item.data(Qt.UserRole) if item is not None else None
        return cls._key_of(picked) if picked else None

    @staticmethod
    def text_of(item: QListWidgetItem) -> str:
        """What a row says (it is drawn by a widget, so the item's own text is empty)."""
        return item.data(Qt.UserRole + 1) or item.text()

    _drawn_width = 0

    def resizeEvent(self, e) -> None:  # noqa: N802
        """A wrapped label is as tall as the width gives it, so the rows are drawn again when the list changes width."""
        super().resizeEvent(e)
        width = self.list.viewport().width()
        if width != self._drawn_width and self.isVisible():
            QTimer.singleShot(0, self.render)

    def _add(self, version: dict, cand: dict | None, text: str, place: int | None = None, count: int = 0) -> None:
        flag = cand is not None and bool(addons.chainable([cand]))
        item = QListWidgetItem()
        item.setData(Qt.UserRole, (version, cand))
        item.setData(Qt.UserRole + 1, text)
        self.rows[self._key_of((version, cand))] = (version, cand)
        tag = None
        if place is not None:  # ticked: its part in the install, the first being the game and the others patches
            tag = "game" if place == 1 else "patch"
        elif cand is not None and flag and cand.get("category", "game") != "game":
            tag = cand["category"].lower()  # what the server calls it (patch, dlc, mod, update ...)
        copy_leads = (version["id"], addons.COPY_STEP, None) in self.order
        if addons.is_copy(cand):  # the game itself: it stays the first, and nothing goes above it
            first = last = True
        else:
            first = place == 1 or (copy_leads and place == 2)
            last = place == count
        widget = InstallerRow(text, flag, place, first=first, last=last, tag=tag)
        key = self._key_of((version, cand))
        widget.toggled.connect(lambda on, k=key: self._set_ticked(k, on))
        widget.moved.connect(lambda step, k=key: self._move(k, step))
        width = self.list.viewport().width() or 640
        self._drawn_width = width
        item.setSizeHint(QSize(0, widget.height_for(width - self.ROW_FRAME) + self.ROW_FRAME))
        self.list.addItem(item)
        self.list.setItemWidget(item, widget)

    def render(self) -> None:
        current = self._key(self.list.currentItem())
        self.list.blockSignals(True)
        self.list.clear()
        self.rows = {}
        for version in self.group.versions:
            header = QListWidgetItem(version_label(version, self.win.library.libraries))
            header.setFlags(Qt.NoItemFlags)
            font = header.font()
            font.setBold(True)
            header.setFont(font)
            self.list.addItem(header)
            found = self.found.get(version["id"])
            flat = self.flat(version)
            keys = {self._key_of((version, c)): c for c in flat if addons.chainable([c])}
            # The ticked ones first, numbered in the order they will run.
            ticked = [(k, keys[k]) for k in self.order if k in keys and k[0] == version["id"]]
            for place, (_key, cand) in enumerate(ticked, start=1):
                self._add(version, cand, self._label(cand), place, len(ticked))
            if found is None:
                self.list.addItem(self._note("    Looking..."))
            elif isinstance(found, str):
                self.list.addItem(self._note(f"    Could not list installers: {found}"))
            shown = {k for k, _ in ticked}
            for cand in flat:
                if self._key_of((version, cand)) in shown:
                    continue
                self._add(version, cand, self._label(cand))
                if cand["kind"] in addons.SOURCE_KINDS and self.inside.get((version["id"], cand["path"]), 0) is None:
                    self.list.addItem(self._note("    Looking inside..."))
        done = len(self.found) == len(self.group.versions)
        if self.needed and self.portable:
            pick = "No installer was found, so this is probably the game itself. Tick Just copy the files, or pick an executable to run:"
        elif self.needed:
            pick = "The server could not tell which installer to run. Pick it:"
        else:
            pick = "Pick the installer to run, or tick several to run them in order:"
        self.status.setText(pick if done else "Looking for installers...")
        wanted = next((i for i in range(self.list.count()) if self._key(self.list.item(i)) == current), None) if current else None
        if wanted is None:
            wanted = next((i for i in range(self.list.count()) if self.list.item(i).data(Qt.UserRole)), None)
        if wanted is not None:
            self.list.setCurrentRow(wanted)
        self.list.blockSignals(False)
        self._mark_arrow()
        self._sync_ok()

    @staticmethod
    def _label(cand: dict) -> str:
        if addons.is_copy(cand):
            return addons.label_of(cand)
        return f"{addons.label_of(cand)}  ({fmt_bytes(cand.get('file_size_bytes') or 0)})"

    @staticmethod
    def _note(text: str) -> QListWidgetItem:
        item = QListWidgetItem(text)
        item.setFlags(Qt.NoItemFlags)
        return item

    def _show(self, key: tuple[int, str, str | None]) -> None:
        """Draw again with the row of `key` the current one."""
        self.render()
        for i in range(self.list.count()):
            if self._key(self.list.item(i)) == key:
                self.list.setCurrentRow(i)
                break
        self._mark_arrow()

    def _set_ticked(self, key: tuple[int, str, str | None], on: bool) -> None:
        self.arrow = None
        if on and key not in self.order:
            # One version's installers run together: ticking one of another version clears the rest. The copy of the
            # files is the game, so it goes first, and what is ticked after it is a patch.
            rest = [k for k in self.order if k[0] == key[0]]
            self.order = [key, *rest] if key[1] == addons.COPY_STEP else [*rest, key]
        elif not on and key in self.order:
            self.order.remove(key)
        self._show(key)

    def _move(self, key: tuple[int, str, str | None], step: int) -> None:
        if key not in self.order:
            return
        i = self.order.index(key)
        j = i + step
        if 0 <= j < len(self.order) and addons.COPY_STEP not in (self.order[i][1], self.order[j][1]):
            self.order[i], self.order[j] = self.order[j], self.order[i]
            self._show(key)

    def _flaggable_current(self) -> tuple[int, str, str | None] | None:
        key = self._key(self.list.currentItem())
        pick = self.rows.get(key) if key else None
        return key if pick and pick[1] is not None and addons.chainable([pick[1]]) else None

    def _toggle_current(self) -> None:
        key = self._flaggable_current()
        if key is not None:
            self._set_ticked(key, key not in self.order)

    def _buttons(self, visible_only: bool = True) -> list[QPushButton]:
        """The buttons below the list, Cancel (the card's own) included."""
        buttons = [self.ok, self.win.modal.close_button]
        return [b for b in buttons if b.isVisible() or not visible_only]

    def _walk_buttons(self, button: QPushButton, key: int) -> bool:
        """Move the focus from `button` to the nearest button in the direction of the arrow, by where they are on the
        screen: Right from Install is Cancel. Up from the top row of buttons goes back to the list."""
        here = button.mapTo(self, button.rect().center())
        found = []
        for other in self._buttons():
            if other is button:
                continue
            there = other.mapTo(self, other.rect().center())
            dx, dy = there.x() - here.x(), there.y() - here.y()
            same_row = abs(dy) < button.height() // 2
            if key in (Qt.Key_Left, Qt.Key_Right) and same_row and (dx > 0) == (key == Qt.Key_Right) and dx != 0:
                found.append((abs(dx), 0, other))
            elif key in (Qt.Key_Up, Qt.Key_Down) and not same_row and (dy > 0) == (key == Qt.Key_Down):
                found.append((abs(dy), abs(dx), other))
        if found:
            min(found, key=lambda f: f[:2])[2].setFocus()
        elif key == Qt.Key_Up:
            self.list.setFocus()
        return True  # the arrows are never left to move the focus somewhere unexpected

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self.win.modal.close_button.installEventFilter(self)  # Cancel is the card's, so its arrows are ours while shown

    def hideEvent(self, e) -> None:  # noqa: N802
        super().hideEvent(e)
        self.win.modal.close_button.removeEventFilter(self)

    def _row_widget(self) -> "InstallerRow | None":
        item = self.list.currentItem()
        return self.list.itemWidget(item) if item is not None else None

    def _rows(self) -> list["InstallerRow"]:
        return [w for w in (self.list.itemWidget(self.list.item(i)) for i in range(self.list.count())) if w is not None]

    def _mark_arrow(self) -> None:
        """Show which arrow the keyboard is on, on the current row only. An arrow that cannot be pressed (the first
        row's Up) is not kept."""
        current = self._row_widget()
        if current is not None and self.arrow is not None:
            enabled = [i for i, b in enumerate(current.arrows) if b.isEnabled()]
            if self.arrow not in enabled:
                self.arrow = enabled[0] if enabled else None
        for row in self._rows():
            row.select_arrow(self.arrow if row is current else None)
            row.set_current(row is current)

    def _row_changed(self) -> None:
        self.arrow = None  # another row: back to the row itself, and no arrow of the row left is marked
        self._mark_arrow()
        self._sync_ok()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        """Right walks from a ticked row onto its arrows (Up, then Down) and Left walks back; Enter or Space on an arrow
        moves the row. Everything else is the list's own."""
        arrows = (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down)
        if event.type() == QEvent.KeyPress and event.key() in arrows and obj in self._buttons(visible_only=False):
            return self._walk_buttons(obj, event.key())
        if obj is self.list and event.type() == QEvent.KeyPress:
            key = event.key()
            row = self._row_widget()
            on_row = row is not None and bool(row.arrows)
            if key in (Qt.Key_Right, Qt.Key_Left) and on_row:
                step = 1 if key == Qt.Key_Right else -1
                enabled = [i for i, b in enumerate(row.arrows) if b.isEnabled()]
                options = [None, *enabled]
                here = options.index(self.arrow) if self.arrow in options else 0
                self.arrow = options[max(0, min(len(options) - 1, here + step))]
                self._mark_arrow()
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and on_row and self.arrow is not None:
                current = self._key(self.list.currentItem())
                if current is not None:
                    self._move(current, -1 if self.arrow == 0 else 1)
                return True
        return super().eventFilter(obj, event)

    def _activated(self, item: QListWidgetItem) -> None:
        if self._flaggable_current() is not None:
            self._toggle_current()  # Enter or A ticks a row; the buttons below are one arrow down
        else:
            self.focusNextChild()

    def _picks(self) -> list[tuple[dict, dict]]:
        """The ticked installers as (version, installer), in the order they will run."""
        return [self.rows[k] for k in self.order if k in self.rows]

    def _sync_ok(self) -> None:
        item = self.list.currentItem()
        self.ok.setEnabled(bool(self._picks()) or (item is not None and bool(item.data(Qt.UserRole))))

    def accept(self) -> None:
        picks = self._picks()
        if len(picks) > 1:  # several: one install of them in this order, which the server remembers for next time
            version = picks[0][0]
            steps = addons.steps_of([c for _, c in picks])
            gid = version["id"]
            self.win.app.run_bg(lambda: self.win.app.client().put_install_order(gid, steps), on_error=lambda _m: None)
            self.win.back()
            self.page.start_with(version, None, steps=steps)
        elif picks:
            self._start(*picks[0])
        elif self.list.currentItem() is not None:
            self.choose(self.list.currentItem())

    def _version(self) -> dict:
        """The version of the current row, else the first one."""
        item = self.list.currentItem()
        picked = item.data(Qt.UserRole) if item is not None else None
        return picked[0] if picked else self.group.versions[0]

    def _start(self, version: dict, installer: dict | None) -> None:
        """Run one pick: the copy of the files is an extraction, anything else is the installer."""
        self.win.back()
        if addons.is_copy(installer):
            self.page.start_with(version, None, extract=True)
        else:
            self.page.start_with(version, installer)

    def choose(self, item: QListWidgetItem) -> None:
        picked = item.data(Qt.UserRole)
        if not picked:
            return
        self._start(*picked)


BYTE_STAGES = ("Sending", "Downloading")  # the addon stages counted in bytes; the others count files
STOPPABLE_STAGES = ("Packing", "Sending", "Downloading")  # Cancel leaves nothing behind in these; later it is too late
BUSY_EVERY = 0.1  # seconds between two moves of the bar


def run_addon_job(win: "MainWindow", title: str, name: str, game_id: int, work, done_message, fail_text: str) -> None:
    """Cover the window with a progress bar while `work(on_progress, cancelled)` runs on a worker thread (the addon
    calls of addons.py), with Cancel while it can be stopped; then tell how it went (`done_message(result)`). Without this a send or an apply looks like nothing is
    happening."""
    app, cancel, last = win.app, threading.Event(), [0.0]
    win.show_busy(title, name, game_id, cancel.set)

    def show(stage: str, done: int, total: int) -> None:
        if not total:
            win.busy_waiting(f"{stage}...")
        elif stage in BYTE_STAGES:
            win.busy_progress(done, total, f"{stage}: {size_text(done, total)}")
        else:
            win.busy_progress(done, total, f"{stage}: {done} of {total} file{'s' if total != 1 else ''}")
        if stage == "Sending" and done >= total:
            win.busy_waiting("Waiting for the server...")  # the body is out; it is keeping it
        if stage not in STOPPABLE_STAGES or (stage == "Sending" and done >= total):
            win.busy.cancel_button.setEnabled(False)

    def on_progress(stage: str, done: int, total: int) -> None:
        if cancel.is_set() and stage in STOPPABLE_STAGES:
            raise addons.AddonCancelled
        now = time.monotonic()
        if now - last[0] >= BUSY_EVERY or done >= total:
            last[0] = now
            app.bridge.call.emit(lambda: show(stage, done, total))

    def over(finish) -> None:
        win.hide_busy()
        finish()

    def run() -> None:
        try:
            result = work(on_progress, cancel.is_set)
        except addons.AddonCancelled:
            app.bridge.call.emit(lambda: over(lambda: win.notify(f"{title} cancelled")))
            return
        app.bridge.call.emit(lambda: over(lambda: win.message(done_message(result), "info")))

    def failed(m: str) -> None:
        app.bridge.call.emit(lambda: over(lambda: win.message(f"{fail_text}: {m}", "error")))

    app.run_bg(run, on_error=failed)


class SendLayerPage(Page):
    """What a mod, patch or DLC run on the game changed, to send to the server as one of the three or to keep here only.
    The files are already recorded as the game's own, so they are never taken for saves either way."""

    title = "Send to the server"
    modal = True

    def __init__(self, win: "MainWindow", game: dict, install_dir: Path, changed: list[tuple[str, Path]]):
        super().__init__()
        self.win, self.game, self.install_dir, self.changed = win, game, install_dir, changed
        total = 0
        for _rel, source in changed:
            try:
                total += source.stat().st_size
            except OSError:
                pass
        note = QLabel(
            f"{len(changed)} file{'s' if len(changed) != 1 else ''} changed ({fmt_bytes(total)}). Send them to the server so "
            "your other machines can get them? Name it after what you installed."
        )
        note.setWordWrap(True)
        self.name = MenuLineEdit(changed[0][0].rsplit("/", 1)[-1] if len(changed) == 1 else "")
        self.name.setPlaceholderText("Name")
        self.buttons = [QPushButton(text) for text in ("Send as a mod", "Send as a patch", "Send as DLC")]
        for button, category in zip(self.buttons, addons.ADDON_CATEGORIES):
            button.clicked.connect(lambda _=False, c=category: self.send(c))
        lay = QVBoxLayout(self)
        lay.addWidget(note)
        lay.addWidget(self.name)
        lay.addLayout(_centered_row(*self.buttons))
        self.button_row = None

    def focus_default(self) -> None:
        self.name.setFocus()

    def send(self, category: str) -> None:
        name = self.name.text().strip()
        if not name:
            self.win.message("Give it a name first.", "warning")
            return
        app, game, install_dir, changed = self.win.app, self.game, self.install_dir, self.changed

        def work(on_progress, _cancelled) -> None:
            with tempfile.TemporaryDirectory() as scratch:
                addons.upload_layer(app.client(), game["id"], install_dir, changed, category, name, Path(scratch), on_progress)

        self.win.back()
        run_addon_job(
            self.win, f"Sending a {category}", name, game["id"], work,
            lambda _: f"Sent {name} to the server as a {category}.", f"Could not send {name}",
        )


class AddonsPage(Page):
    """The addons (mods, patches and DLC) the server keeps for a game: apply one to this computer's copy, delete one from
    the server, or install one yourself and send what it changed. Applied files are recorded as the game's own (the
    install ledger), so save sync leaves them alone. MOG is not a mod manager: no load order, no conflict handling."""

    title = "Addons"
    modal = True

    def __init__(self, win: "MainWindow", game: dict, rec: InstalledGame):
        super().__init__()
        self.win, self.game, self.rec = win, game, rec
        self.install_dir = Path(rec.files_dir or rec.install_dir)
        self.addons: list[dict] = []
        note = QLabel(
            "Mods, patches and DLC kept on the server for this game. Apply puts one over the game. To add your own, "
            "choose Install addon, install it on the game, then come back and finish. This is not a mod manager."
        )
        note.setWordWrap(True)
        self.list = QListWidget()
        self.status = QLabel("Looking...")
        self.apply_button = QPushButton("Apply")
        self.apply_button.clicked.connect(self.apply)
        self.delete_button = QPushButton("Delete")
        self.delete_button.setProperty("danger", True)
        self.delete_button.clicked.connect(self.delete)
        self.record_button = QPushButton()
        self.record_button.clicked.connect(self.record)
        self.list.currentRowChanged.connect(lambda _row: self._sync())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(note)
        lay.addWidget(self.status)
        lay.addWidget(self.list, 1)
        self.button_row = _centered_row(self.apply_button, self.delete_button, self.record_button)
        lay.addLayout(self.button_row)  # one row; the card's Close button joins it
        self._sync()
        win.app.run_bg(self.load, on_error=lambda m: win.app.bridge.call.emit(lambda: self.status.setText(f"Could not list them: {m}")))

    def load(self) -> None:
        found = self.win.app.client().list_addons(self.game["id"])
        self.win.app.bridge.call.emit(lambda: self.fill(found))

    def fill(self, found: list[dict]) -> None:
        self.addons = found
        self.list.clear()
        for addon in found:
            item = QListWidgetItem(
                f"[{addon['category'].upper()}] {addon['name']}\n{fmt_bytes(addon['size_bytes'])}, {addon['file_count']} file{'s' if addon['file_count'] != 1 else ''}"
            )
            item.setData(Qt.UserRole, addon)
            self.list.addItem(item)
        self.status.setText("" if found else "The server keeps none for this game yet.")
        if found:
            self.list.setCurrentRow(0)
        self._sync()

    def _current(self) -> dict | None:
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _sync(self) -> None:
        has = self._current() is not None
        self.apply_button.setEnabled(has)
        self.delete_button.setEnabled(has)
        self.record_button.setText(
            "Finish and send..." if addons.layer_is_open(self.game["id"]) else "Install addon"
        )

    def focus_default(self) -> None:
        self.list.setFocus()

    def apply(self) -> None:
        addon = self._current()
        if addon is None:
            return
        self.win.ask(
            f"Apply {addon['name']} to {self.game['name']}? Files with the same names are replaced.",
            lambda: self._apply(addon),
            game=self.game["id"],
        )

    def _apply(self, addon: dict) -> None:
        app = self.win.app

        def work(on_progress, cancelled) -> int:
            with tempfile.TemporaryDirectory() as scratch:
                return addons.apply_addon(app.client(), self.game["id"], self.install_dir, addon, Path(scratch), on_progress, cancelled)

        run_addon_job(
            self.win, f"Applying a {addon['category']}", addon["name"], self.game["id"], work,
            lambda count: f"{addon['name']}: {count} file{'s' if count != 1 else ''} put over the game.",
            f"Could not apply {addon['name']}",
        )

    def delete(self) -> None:
        addon = self._current()
        if addon is not None:
            self.win.ask(
                f"Delete {addon['name']} from the server? Other machines can no longer get it.",
                lambda: self._delete(addon),
                danger=True,
                game=self.game["id"],
            )

    def _delete(self, addon: dict) -> None:
        app = self.win.app

        def work() -> None:
            app.client().delete_addon(self.game["id"], addon["id"])
            self.load()

        app.run_bg(work, on_error=lambda m: app.bridge.call.emit(lambda: self.win.message(f"Could not delete {addon['name']}: {m}", "error")))

    def record(self) -> None:
        app, gid = self.win.app, self.game["id"]
        if not addons.layer_is_open(gid):
            addons.open_layer(gid, self.install_dir)
            self._sync()
            self.win.message(
                "Install the addon on this game now (run its installer yourself), then come back here and choose "
                "Finish and send.",
                "info",
            )
            return
        before = addons.open_layer(gid, self.install_dir)  # the kept starting picture of the layer

        def work() -> None:
            changed = addons.close_layer(gid, self.install_dir, before)
            app.bridge.call.emit(lambda: self._recorded(changed))

        app.run_bg(work, on_error=lambda m: app.bridge.call.emit(lambda: self.win.message(f"Could not read the changes: {m}", "error")))

    def _recorded(self, changed: list[tuple[str, Path]]) -> None:
        self._sync()
        if not changed:
            self.win.message("Nothing changed in the game's folder, so there is nothing to send.", "info")
            return
        self.win.push(SendLayerPage(self.win, self.game, self.install_dir, changed))


class AboutPage(Page):
    """Two tabs, opened from the user menu: About (what MOG is, who made it, under what licence and where to find it) and
    Changelog (what changed in this version, which is also what an update opens once); the pad's L1 and R1 switch them."""

    title = "About"

    def __init__(self, changelog_first: bool = False) -> None:
        super().__init__()
        self.about = AboutTab()
        self.changelog = ChangelogTab()
        self.tabs = FocusTabs()
        self.tabs.tabBar().setFocusPolicy(Qt.StrongFocus)
        self.tabs.addTab(self.about, "About")
        self.tabs.addTab(self.changelog, "Changelog")
        QVBoxLayout(self).addWidget(self.tabs)
        if changelog_first:
            self.tabs.setCurrentWidget(self.changelog)
        self.tabs.currentChanged.connect(self._on_tab)

    def switch_tab(self, step: int) -> None:
        self.tabs.setCurrentIndex((self.tabs.currentIndex() + step) % self.tabs.count())

    def _on_tab(self, _index: int) -> None:
        if QApplication.focusWidget() is not self.tabs.tabBar():  # switching from the bar keeps the focus there
            self.focus_default()

    def scroll_logs(self, amount: float) -> bool:
        """The right stick: scroll the notes when their tab is the one showing."""
        if self.tabs.currentWidget() is not self.changelog:
            return False
        self.changelog.scroll_by(amount)
        return True

    def focus_default(self) -> None:
        self.tabs.currentWidget().focus_default()


class SettingsPage(Page):
    """Settings in tabs (General, Server, Library, Engines on Linux, Logs); the pad's L1 and R1 switch between them."""

    title = "Settings"
    SAVED_TABS = (0, 1)  # the tabs with fields to save

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        s = win.app.settings
        self.base = MenuLineEdit(s.base)
        self.base.setPlaceholderText("http://server:5000")
        self.user = MenuLineEdit(s.user)
        self.password = MenuLineEdit(s.password)
        self.password.setEchoMode(QLineEdit.Password)
        self.install_dirs = list(s.install_dirs)
        self.folders_button = QPushButton("Edit install dirs")
        self.folders_button.clicked.connect(self.edit_install_dirs)
        self.launcher = MenuCombo()
        self.fill_launchers(s.launcher)
        self.sync_saves_box = Toggle()
        self.sync_saves_box.setChecked(s.sync_saves)
        self.sync_start_box = Toggle()
        self.sync_start_box.setChecked(s.sync_on_start)
        self.sync_start_box.setEnabled(s.sync_saves)  # greyed while saves are not synced at all
        self.sync_saves_box.toggled.connect(self.sync_start_box.setEnabled)
        self.sync_window_box = Toggle()
        self.sync_window_box.setChecked(s.sync_window)
        self.sync_window_box.setEnabled(s.sync_saves)
        self.sync_saves_box.toggled.connect(self.sync_window_box.setEnabled)
        self.upload_logs_box = Toggle()
        self.upload_logs_box.setChecked(s.upload_logs)
        self.upload_logs_box.setEnabled(s.sync_saves)
        self.sync_saves_box.toggled.connect(self.upload_logs_box.setEnabled)
        self.sounds_box = Toggle()
        self.sounds_box.setChecked(s.sounds)
        self.check_updates_box = Toggle()
        self.check_updates_box.setChecked(s.check_updates)
        self.controller_support_box = Toggle()
        self.controller_support_box.setChecked(s.controller_support)
        if updater.supported():
            win.app.bridge.update_checked.connect(self.on_checked)

        self.logview = LogView()
        self.tabs = FocusTabs()
        self.tabs.tabBar().setFocusPolicy(Qt.StrongFocus)  # reached with Up from the first row
        self._sizes: dict[int, int | None] = {}  # what each installed game takes, once measured (None: its folder is not there)
        self._measuring = 0  # which look at the disk is the latest: an older one's answer is dropped
        self._library_rows: list[OptionRow] = []
        self.general = self._general_tab()
        self.server = self._server_tab()
        self.library_tab = self._library_tab()
        self._engine_rows: list[OptionRow] = []
        self._engine_releases: list[str] = []  # the shortlist of versions on offer, once looked up
        self.engines_tab = self._engines_tab() if sys.platform.startswith("linux") else None  # Proton builds are for Linux
        self.tabs.addTab(self.general, "General")
        self.tabs.addTab(self.server, "Server")
        self.tabs.addTab(self.library_tab, "Library")
        if self.engines_tab is not None:
            self.tabs.addTab(self.engines_tab, "Engines")
        self.tabs.addTab(self.logview, "Logs")
        self.tabs.currentChanged.connect(self._on_tab)
        self.save_button = QPushButton("Save")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.save)
        lay = QVBoxLayout(self)
        lay.addWidget(self.tabs, 1)
        lay.addLayout(_row(self.save_button))
        if not s.base:
            self.tabs.setCurrentWidget(self.server)  # a first start begins where the server is entered
        listening = (
            self.tabs.tabBar(),
            self.save_button,
            *self._focus_targets(self.general, enabled_only=False),
            *self._focus_targets(self.server, enabled_only=False),
            *self._focus_targets(self.library_tab, enabled_only=False),
            *(self._focus_targets(self.engines_tab, enabled_only=False) if self.engines_tab is not None else ()),
            *self.logview.findChildren(QPushButton),
            self.logview.view,
        )
        for widget in listening:
            widget.installEventFilter(self)

    # --- moving with Up and Down: rows, then the tabs; past the end back to the first row ---

    @staticmethod
    def _focus_targets(menu: MenuView, enabled_only: bool = True) -> list[QWidget]:
        """The controls of a menu in the order Up and Down visit them; a greyed one is passed over."""
        found = []
        for row in menu.rows:
            inside = [] if isinstance(row.control, QComboBox) else row.control.findChildren(QWidget)  # not a popup's list
            for widget in (row.control, *inside):
                if widget.focusPolicy() != Qt.NoFocus and not widget.isHidden() and (widget.isEnabled() or not enabled_only):
                    found.append(widget)
        return found

    def _chain(self) -> list[QWidget]:
        """What Up and Down walk through on the tab showing."""
        tab = self.tabs.currentWidget()
        if tab is self.logview:
            return self.logview.focus_targets()
        return [*self._focus_targets(tab), self.save_button]

    def navigate(self, down: bool) -> bool:
        """Up from the first row goes to the tabs, Down from the tabs into the first row, and Down from the
        last wraps to the first. Returns False when the key is not for this to decide (a log being scrolled)."""
        bar = self.tabs.tabBar()
        focus = QApplication.focusWidget()
        chain = self._chain()
        if focus is bar:
            if down and chain:
                chain[0].setFocus()
            return True
        if focus not in chain:
            return False
        at = chain.index(focus)
        if focus is self.logview.view:  # a log scrolls; only its edges hand the key on
            scrollbar = self.logview.view.verticalScrollBar()
            if (down and scrollbar.value() < scrollbar.maximum()) or (not down and scrollbar.value() > scrollbar.minimum()):
                return False
        if down:
            chain[(at + 1) % len(chain)].setFocus()
        elif at == 0:
            bar.setFocus()
        else:
            chain[at - 1].setFocus()
        return True

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        if (
            event.type() == QEvent.KeyPress
            and event.key() in (Qt.Key_Up, Qt.Key_Down)
            and not event.modifiers()
            and QApplication.activePopupWidget() is None
        ):
            return self.navigate(event.key() == Qt.Key_Down)
        return False

    def _general_tab(self) -> MenuView:
        menu = MenuView()
        menu.section("Saves")
        menu.add(
            OptionRow(
                "Back up saves",
                "Keep each game's saves on the server and bring a newer save from another machine over, so you can continue a game on any PC.",
                self.sync_saves_box,
            )
        )
        menu.add(
            OptionRow(
                "Check saves at startup",
                "When MOG starts, send what changed here and take a newer save another machine left (what it replaces "
                "is backed up first). Greyed while saves are not backed up.",
                self.sync_start_box,
            )
        )
        menu.add(
            OptionRow(
                "Show a window when saving",
                "When a game started outside MOG (a shortcut or Steam) ends, show a small window while its saves are "
                "backed up (a newer save found when a game starts always shows one). Greyed while saves are not backed up.",
                self.sync_window_box,
            )
        )
        menu.add(
            OptionRow(
                "Send the log with saves",
                "When saves are backed up, also send this device's log to the server, so a problem on a machine you cannot "
                "reach can be read (Profile > My devices > Log). Off by default. Greyed while saves are not backed up.",
                self.upload_logs_box,
            )
        )
        menu.section("Games")
        menu.add(
            OptionRow(
                "Launcher",
                "What starts the games: the first of Faugus, umu, Proton and Wine that is installed, unless you pick "
                "another. Each game gets a prefix of its own in its folder (pfx), which the launcher fills."
                if sys.platform != "win32"
                else "Games run directly.",
                self.launcher,
                wide=True,
            )
        )
        menu.add(
            OptionRow(
                "Gamepad support",
                "Show on a game's page whether it plays with a gamepad (from its Steam store page, as the server knows it), and "
                "give a game with none the Steam Deck's Keyboard and Mouse controller template in its Steam shortcut. What was "
                "already set in Steam stays when this is turned off.",
                self.controller_support_box,
            )
        )
        menu.section("Application")
        self.update_status = QLabel()
        if updater.supported():
            menu.add(OptionRow("Check for updates at startup", "Offer a new version when one is out.", self.check_updates_box))
            check_now = QPushButton("Check now")
            check_now.clicked.connect(self.check_updates)
            row = menu.add(OptionRow("Check for updates", "Look for a new version right now.", check_now))
            self.update_status = row.status
            self._update_row = row
        self.steam_button = QPushButton("Settings")
        self.steam_button.clicked.connect(self.win.open_steam_integration)
        self._steam_row = menu.add(
            OptionRow(
                "Steam Integration",
                "Put MOG Client and the games installed from it in Steam's library, with their artwork, so they open from "
                "Steam and from Game Mode. Choose which Steam accounts get them.",
                self.steam_button,
            )
        )
        self.win.steam_changed.connect(self._update_steam_row)
        self._update_steam_row()
        guide = QPushButton("Run again")
        guide.clicked.connect(lambda: self.win.open_first_run(rerun=True))
        menu.add(
            OptionRow(
                "Setup guide",
                "Go through the first-start questions again: the server, where games go, saves and Steam. It starts from "
                "what is set now, and nothing is reset.",
                guide,
            )
        )
        menu.add(
            OptionRow(
                "Sounds",
                "A short sound when moving through the menus and when a game starts.",
                self.sounds_box,
            )
        )
        return menu

    def _update_steam_row(self) -> None:
        self.steam_button.setEnabled(selfsteam.available())
        self._steam_row.set_status(selfsteam.status(self.win.app.settings))

    def _library_tab(self) -> MenuView:
        menu = MenuView()
        menu.section("Games")
        self._folders_row = menu.add(
            OptionRow(
                "Install folders",
                "Where games are installed, in order of priority: the first folder that is connected and has room is "
                "used. Games in any of them show in the library.",
                self.folders_button,
            )
        )
        self._update_folders_row()
        self.launcher_status = QLabel()  # replaced below on systems that have launchers to look for
        if sys.platform != "win32":
            rescan = QPushButton("Rescan")
            rescan.clicked.connect(self.rescan_launchers)
            row = menu.add(
                OptionRow(
                    "Scan for launchers",
                    "Look again for what is installed. This also happens at the first start and after an update.",
                    rescan,
                )
            )
            self.launcher_status = row.status
            self._scan_row = row
        menu.section("External launchers")
        self._external_boxes: dict[str, Toggle] = {}
        self._external_rows: dict[str, OptionRow] = {}
        self._external_folder_rows: dict[str, OptionRow] = {}
        for launcher in LAUNCHERS.values():
            box = Toggle()
            box.setChecked(self.win.app.settings.external_library(launcher.key))
            box.toggled.connect(lambda on, key=launcher.key: self._external_toggled(key, on))
            self._external_boxes[launcher.key] = box
            self._external_rows[launcher.key] = menu.add(OptionRow(f"{launcher.name} library", launcher.toggle_help, box))
            pick = QPushButton("Choose folder...")
            pick.clicked.connect(lambda _=False, key=launcher.key: self._pick_external_folder(key))
            self._external_folder_rows[launcher.key] = menu.add(OptionRow(f"{launcher.name} data folder", launcher.folder_help, pick))
            self._external_status(launcher.key)
        self._installed_title = menu.section("Installed games")
        self._library_menu = menu
        return menu

    def _external_status(self, key: str) -> None:
        launcher = LAUNCHERS[key]
        found = launcher.find(self.win.app.settings.external_dir(key))
        self._external_rows[key].set_status(f"Found: {found}" if found else launcher.not_found_text)
        chosen = self.win.app.settings.external_dir(key)
        # The folder in use, and whether the person picked it or MOG found it in a usual place.
        self._external_folder_rows[key].set_status(
            f"Using: {found} ({'chosen' if chosen and str(found) == chosen else 'found automatically'})" if found else "No folder in use: none was found in the usual places."
        )

    def _external_toggled(self, key: str, on: bool) -> None:
        self.win.use_external(key, on)
        self._external_status(key)

    def _pick_external_folder(self, key: str) -> None:
        launcher = LAUNCHERS[key]

        def picked(path: str) -> None:
            if launcher.find(str(path)) is None:
                self.win.message(launcher.folder_missing.format(path=path), "error")
                return
            settings = self.win.app.settings
            settings.set_external(key, dir=str(path))
            save_settings(settings)
            self._external_boxes[key].setChecked(True)
            self.win.use_external(key, True)
            self._external_status(key)

        self.win.push(BrowsePage(self.win, Path.home(), picked, folders=True, text=launcher.folder_prompt))

    def _library_records(self) -> list[InstalledGame]:
        return list(load_library().values())

    def refresh_library(self) -> None:
        """Measure what each installed game takes (off the interface: a big folder takes seconds) and list them."""
        self._measuring += 1
        mine = self._measuring
        records = self._library_records()
        self._sizes = {k: v for k, v in self._sizes.items() if k in {r.game_id for r in records}}
        self.render_library()

        def work() -> None:
            found = {
                rec.game_id: installdirs.folder_size(Path(rec.install_dir)) if installdirs.present(rec) else None
                for rec in records
            }
            self.win.app.bridge.call.emit(lambda: self._measured(mine, found))

        self.win.app.run_bg(work)

    def _measured(self, mine: int, found: dict[int, int | None]) -> None:
        if mine != self._measuring:
            return
        try:
            self._sizes.update(found)
            self.render_library()
        except RuntimeError:  # the page was closed while the disk was being read
            pass

    def render_library(self) -> None:
        """The installed games, the biggest first, each with its size and a button to uninstall it."""
        menu = self._library_menu
        focus = QApplication.focusWidget()
        held = next(
            (i for i, row in enumerate(self._library_rows) if focus is not None and (row is focus or row.isAncestorOf(focus))),
            None,
        )  # the rows are made again as the sizes come in: the focus must not be lost with the one that had it
        for row in self._library_rows:
            menu.remove(row)
        self._library_rows = []
        records = self._library_records()
        measured = [r for r in records if r.game_id in self._sizes]
        total = sum(self._sizes[r.game_id] or 0 for r in measured)
        self._installed_title.setText(
            ("Installed games" + (f" - {len(records)}, {fmt_bytes(total)}" if records and len(measured) == len(records) else ""))
            .upper()
        )
        if not records:
            self._library_rows.append(menu.add(OptionRow("No game is installed on this device", "", QLabel())))
        for rec, size in installdirs.by_size(records, self._sizes):
            busy = self.win.app.jobs.get(rec.game_id)
            button = QPushButton("Uninstalling..." if busy == "uninstall" else "Uninstall")
            button.setProperty("danger", True)
            button.setEnabled(not busy)
            button.clicked.connect(lambda _=False, r=rec: self.uninstall_game(r))
            note = {"installing": "Partly downloaded", "awaiting_executable": "Waiting for its executable"}.get(rec.state)
            row = OptionRow(rec.name, f"{rec.install_dir}" + (f" - {note}" if note else ""), button)
            if rec.game_id not in self._sizes:
                row.set_status("Measuring...")
            elif size is None:
                row.set_status("Its folder is not there (drive not connected?)")
            else:
                row.set_status(fmt_bytes(size))
            self._library_rows.append(menu.add(row))
            for widget in (button, *button.findChildren(QWidget)):
                widget.installEventFilter(self)  # Up and Down walk through the rows, as on the other tabs
        if held is not None and self._library_rows:
            self._library_rows[min(held, len(self._library_rows) - 1)].control.setFocus()

    def uninstall_game(self, rec: InstalledGame) -> None:
        gid = rec.game_id

        def changed() -> None:
            try:
                self.render_library()
            except RuntimeError:  # the page was closed meanwhile
                return
            if gid not in self.win.app.jobs:  # over: its game page shows what is left of it
                self.win.app.bridge.finished.emit(gid, "")

        run_uninstall(self.win, rec, False, changed)

    # --- Engines: the Proton builds on this device ---

    def _engines_tab(self) -> MenuView:
        menu = MenuView()
        self._engines_menu = menu
        self._engines_title = menu.section("Proton builds")
        return menu

    def refresh_engines(self) -> None:
        """List the builds now, then look up the shortlist of versions on offer (the network, off the interface) and list again."""
        self.render_engines()

        def work() -> None:
            releases = protonge.available(data_dir() / "proton-ge.json", proton_fetch)
            self.win.app.bridge.call.emit(lambda: self._engine_releases_found(releases))

        self.win.app.run_bg(work)

    def _engine_releases_found(self, releases: list[str]) -> None:
        if releases == self._engine_releases:
            return
        self._engine_releases = releases
        try:
            self.render_engines()
        except RuntimeError:  # the page was closed meanwhile
            pass

    def render_engines(self) -> None:
        """The same list as the game's Engines page (the builds here, then the ones that can be had), with what uses each and,
        for a build here, Details and Remove; for the others, Install. One row opens the list of every release."""
        menu = self._engines_menu
        focus = QApplication.focusWidget()
        held = next(
            (i for i, row in enumerate(self._engine_rows) if focus is not None and (row is focus or row.isAncestorOf(focus))), None
        )
        for row in self._engine_rows:
            menu.remove(row)
        self._engine_rows = []
        games = list(load_library().values())
        builds = {b.name: b for b in protonbuilds.installed()}
        listed = [v for v in engine_versions("umu", self._engine_releases) if v.key]
        self._engines_title.setText(f"Proton builds - {len(builds)} installed".upper())

        more = QPushButton("Show all versions...")
        more.clicked.connect(lambda: self.win.choose_proton_build(lambda _name: self.render_engines()))
        self._add_engine_row(OptionRow("Install another version", "Pick any Proton-GE or UMU-Proton release, every minor version.", more))
        for version in listed:
            using = protonbuilds.used_by(version.key, games)
            buttons = QWidget()
            line = QHBoxLayout(buttons)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            build = builds.get(version.key)
            if build is None:
                install = QPushButton("Install")
                install.clicked.connect(lambda _=False, n=version.key: self.engine_install(n))
                line.addWidget(install)
            else:
                details = QPushButton("Details")
                details.clicked.connect(lambda _=False, b=build, u=using: self.engine_details(b, u))
                line.addWidget(details)
                if build.removable:
                    remove = QPushButton("Remove")
                    remove.setProperty("danger", True)
                    remove.clicked.connect(lambda _=False, b=build, u=using: self.engine_remove(b, u))
                    line.addWidget(remove)
            note = "" if build is not None else "Not installed"
            row = OptionRow(version.key, note, buttons)
            row.set_status(self._engine_use(using))
            self._add_engine_row(row)
        if held is not None and self._engine_rows:
            row = self._engine_rows[min(held, len(self._engine_rows) - 1)]
            (self._focus_targets_of(row) or [row.control])[0].setFocus()

    @staticmethod
    def _focus_targets_of(row: OptionRow) -> list[QWidget]:
        return [w for w in (row.control, *row.control.findChildren(QWidget)) if w.focusPolicy() != Qt.NoFocus and not w.isHidden()]

    def _add_engine_row(self, row: OptionRow) -> None:
        self._engine_rows.append(self._engines_menu.add(row))
        for widget in (row.control, *row.control.findChildren(QWidget)):
            widget.installEventFilter(self)  # Up and Down walk through the rows, as on the other tabs

    @staticmethod
    def _engine_use(using: list[InstalledGame]) -> str:
        return f"Used by {len(using)} MOG game{'s' if len(using) != 1 else ''}" if using else "No MOG game uses it"

    @staticmethod
    def _game_names(using: list[InstalledGame]) -> str:
        return "\n".join(f"- {g.name}" for g in using)

    def engine_install(self, name: str) -> None:
        self.win.install_proton_build(name, lambda _n: self.render_engines())

    def engine_details(self, build, using: list[InstalledGame]) -> None:
        """Which MOG games use the build and what it takes (measured off the interface: it is a big folder)."""

        def work() -> None:
            size = protonbuilds.size(build)
            text = f"{build.name}\n{build.folder}\nTakes {fmt_bytes(size)}\n\n" + (
                f"{self._engine_use(using)}:\n{self._game_names(using)}" if using else "No MOG game uses it."
            )
            self.win.app.bridge.call.emit(lambda: self.win.message(text, "info", keep=False))

        self.win.app.run_bg(work, on_error=lambda m: self.win.app.bridge.error.emit(m))

    def engine_remove(self, build, using: list[InstalledGame]) -> None:
        """Ask first, with the MOG games that use it and the reminder that others outside MOG might."""
        who = f"{self._engine_use(using)}:\n{self._game_names(using)}\n\nThey download it again the next time MOG starts them." if using else (
            "No MOG game uses it."
        )

        def go() -> None:
            def work() -> None:
                protonbuilds.remove(build)
                self.win.app.bridge.call.emit(done)

            def done() -> None:
                self.win.message(f"{build.name} is removed", "info")
                try:
                    self.render_engines()
                except RuntimeError:  # the page was closed meanwhile
                    pass

            self.win.app.run_bg(work, on_error=lambda m: self.win.app.bridge.error.emit(m))

        self.win.ask(
            f"Remove {build.name}?\n\n{who}\n\nGames outside MOG (Steam, Faugus, Heroic...) may use it too, and would not start "
            "with it any more.",
            go,
            danger=True,
        )

    def _server_tab(self) -> MenuView:
        menu = MenuView()
        menu.section("MOG-Server")
        menu.add(OptionRow("Server URL", "The address of your MOG-Server, for example http://server:5000.", self.base, wide=True))
        menu.add(OptionRow("User", "The account to sign in with.", self.user, wide=True))
        menu.add(OptionRow("Password", "Kept in this device's settings file, readable only by you.", self.password, wide=True))
        return menu

    def switch_tab(self, step: int) -> None:
        self.tabs.setCurrentIndex((self.tabs.currentIndex() + step) % self.tabs.count())

    def _on_tab(self, index: int) -> None:
        self.save_button.setVisible(index in self.SAVED_TABS)
        if self.tabs.pages.widget(index) is self.library_tab:
            self.refresh_library()
        elif self.engines_tab is not None and self.tabs.pages.widget(index) is self.engines_tab:
            self.refresh_engines()
        if QApplication.focusWidget() is not self.tabs.tabBar():  # switching tabs from the bar keeps the focus there
            self.focus_default()
        self.win.refresh_legend()

    def scroll_logs(self, amount: float) -> bool:
        """The right stick: scroll the log when its tab is the one showing."""
        if self.tabs.currentWidget() is not self.logview:
            return False
        self.logview.scroll_by(amount)
        return True

    def fill_launchers(self, preference: str) -> None:
        """The launcher list as the last scan found it, with the current choice selected."""
        available = available_launchers()
        self.launcher.clear()
        for name in available:
            self.launcher.addItem(launcher_label(name), name)
        chosen = detect_launcher(preference)
        if chosen:
            self.launcher.setCurrentIndex(available.index(chosen))
        self.launcher.setEnabled(len(available) > 1)

    def rescan_launchers(self) -> None:
        settings = self.win.app.settings
        keep = self.launcher.currentData() or settings.launcher
        found = ensure_scanned(settings, rescan=True)
        self.fill_launchers(keep)
        self.launcher_status.setText(
            "Found: " + ", ".join(launcher_label(n) for n in found)
            if found
            else "No launcher found: install Faugus (Flatpak), umu-launcher, Proton or Wine."
        )

    def edit_install_dirs(self) -> None:
        self.win.push(InstallDirsPage(self.win, self.install_dirs, self._folders_changed))

    def _folders_changed(self) -> None:
        """The folders are kept as soon as they change: that page has no Save of its own."""
        settings = self.win.app.settings
        settings.install_dirs = list(self.install_dirs)
        save_settings(settings)
        self.win.app.relink_games()  # games moved into the new folder are found again
        self._update_folders_row()

    def _update_folders_row(self) -> None:
        count = len(self.install_dirs)
        self._folders_row.set_status(
            f"{count} folder{'s' if count != 1 else ''}, {sum(installdirs.reachable(Path(d)) for d in self.install_dirs)} connected"
            if count
            else f"None listed: games go into {default_install_root()}"
        )

    def check_updates(self) -> None:
        self.update_status.setText("Checking...")
        self.win.app.check_update(manual=True)

    def on_checked(self, info, error: str, manual: bool) -> None:
        if not manual:
            return
        if error:
            self.update_status.setText(f"Could not check: {error}")
        elif info is None:
            self.update_status.setText("You are up to date.")

    def focus_default(self) -> None:
        tab = self.tabs.currentWidget()
        if tab is self.logview:
            tab.focus_default()
        elif tab is self.server:
            self.base.setFocus()
        elif tab is self.library_tab:
            if self.library_tab.rows:  # its first row: the install folders (the games below are rebuilt as they are measured)
                self.library_tab.rows[0].control.setFocus()
        elif tab is self.engines_tab:
            if self.engines_tab.rows:  # the rows are made again as the list is filled in: the first one's first button
                found = self._focus_targets(self.engines_tab)
                (found[0] if found else self.tabs.tabBar()).setFocus()
        else:
            self.sync_saves_box.setFocus()

    def save(self) -> None:
        old = self.win.app.settings
        self.win.app.settings = replace(
            old,
            base=self.base.text().strip(),
            user=self.user.text().strip(),
            password=self.password.text(),
            install_dirs=list(self.install_dirs),
            # "auto" keeps following the preference order (Faugus first) as launchers come and go.
            launcher="auto" if self.launcher.currentData() == detect_launcher() else self.launcher.currentData() or "auto",
            check_updates=self.check_updates_box.isChecked(),
            sync_saves=self.sync_saves_box.isChecked(),
            sync_on_start=self.sync_start_box.isChecked(),
            sync_window=self.sync_window_box.isChecked(),
            upload_logs=self.upload_logs_box.isChecked(),
            sounds=self.sounds_box.isChecked(),
            controller_support=self.controller_support_box.isChecked(),
        )
        save_settings(self.win.app.settings)
        for page in self.win.game_pages.values():
            page._show_controller()  # the Gamepad row of the pages already made follows the switch
        self.win.set_keyboard_profiles()
        self.win.back()
        self.win.app.connect_and_refresh()
        warning = net.plain_http_warning(self.win.app.settings.base)
        if warning:
            self.win.message(warning, "warning")


class InstallDirsPage(Page):
    """The install folders in order of priority: + adds one, - removes the selected one (the games in it stay
    on disk), and the arrows beside them change which is tried first. `dirs` is edited in place."""

    modal = True

    title = "Install folders"

    def __init__(self, win: "MainWindow", dirs: list[str], changed) -> None:
        super().__init__()
        self.win, self.dirs, self.changed = win, dirs, changed
        note = QLabel(
            "A new game goes into the first folder that is connected and has room; when an earlier one is full you "
            "are asked before the next is used. A folder whose drive is not connected is passed over, and its games "
            "stay in the library, greyed."
        )
        note.setWordWrap(True)
        self.list = QListWidget()
        self.list.installEventFilter(self)
        self.list.currentRowChanged.connect(self._sync_buttons)
        self.add_button, self.remove_button = QPushButton("+"), QPushButton("-")
        self.remove_button.setProperty("danger", True)
        self.up_button, self.down_button = QPushButton("Move up"), QPushButton("Move down")
        for button in (self.add_button, self.remove_button):
            button.setFixedWidth(72)
        self.add_button.setToolTip("Add an install dir")
        self.remove_button.setToolTip("Remove the selected install dir from the list")
        self.add_button.clicked.connect(self.add)
        self.remove_button.clicked.connect(self.remove)
        self.up_button.clicked.connect(lambda: self.move(-1))
        self.down_button.clicked.connect(lambda: self.move(1))
        lay = QVBoxLayout(self)
        lay.addWidget(note)
        lay.addWidget(self.list, 1)
        lay.addLayout(_centered_row(self.add_button, self.remove_button, self.up_button, self.down_button))
        self._fill()

    def focus_default(self) -> None:
        (self.list if self.dirs else self.add_button).setFocus()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        """Down from the last folder (or from an empty list) reaches the buttons below."""
        if obj is self.list and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Down:
            if self.list.currentRow() >= len(self.dirs) - 1:
                self.add_button.setFocus()
                return True
        return False

    def _fill(self, keep: int = 0) -> None:
        self.list.clear()
        if not self.dirs:
            item = QListWidgetItem(f"None listed: games go into {default_install_root()}")
            item.setFlags(Qt.NoItemFlags)
            self.list.addItem(item)
        for i, folder in enumerate(self.dirs):
            self.list.addItem(f"{i + 1}.  [{installdirs.status(Path(folder))}]  {folder}")
        if self.dirs:
            self.list.setCurrentRow(min(max(keep, 0), len(self.dirs) - 1))
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        row, count = (self.list.currentRow() if self.dirs else -1), len(self.dirs)
        self.remove_button.setEnabled(row >= 0)
        self.up_button.setEnabled(row > 0)
        self.down_button.setEnabled(0 <= row < count - 1)

    def add(self) -> None:
        start = Path(self.dirs[-1]).parent if self.dirs else Path.home()
        while not start.is_dir() and start.parent != start:
            start = start.parent
        self.win.push(BrowsePage(self.win, start, self._added, folders=True))

    def _added(self, folder: str) -> None:
        folder = str(Path(folder).expanduser())
        if folder not in self.dirs:
            self.dirs.append(folder)
        self.changed()
        self._fill(self.dirs.index(folder))
        self.add_button.setFocus()

    def remove(self) -> None:
        row = self.list.currentRow()
        if not self.dirs or row < 0:
            return
        folder = self.dirs[row]
        self.win.ask(
            f"Remove {folder} from the install folders? The games in it stay on disk, and show greyed in the library.",
            lambda: self._remove(folder),
            danger=True,
        )

    def _remove(self, folder: str) -> None:
        if folder not in self.dirs:
            return
        row = self.dirs.index(folder)
        del self.dirs[row]
        self.changed()
        self._fill(row)
        self.focus_default()

    def move(self, step: int) -> None:
        row = self.list.currentRow()
        target = row + step
        if not self.dirs or not 0 <= row < len(self.dirs) or not 0 <= target < len(self.dirs):
            return
        self.dirs[row], self.dirs[target] = self.dirs[target], self.dirs[row]
        self.changed()
        self._fill(target)
        button = self.down_button if step > 0 else self.up_button
        (button if button.isEnabled() else self.list).setFocus()


class BrowsePage(Page):
    """In-window file picker (no native dialog, so it stays gamepad friendly), in a small card over its page."""

    title = "Browse for the executable"
    modal = True

    def __init__(self, win: "MainWindow", start: Path, on_pick, folders: bool = False, text: str = "", anything: bool = False):
        super().__init__()
        if folders:
            self.title = "Choose a folder"
        elif anything:
            self.title = "Choose a file or a folder"
        # `anything`: every file is listed and can be picked, and so can the folder being browsed ("Use this folder").
        self.win, self.on_pick, self.cwd, self.folders, self.anything = win, on_pick, start, folders, anything
        self.where = QLineEdit()  # a path can be pasted here: Enter goes there
        self.where.setPlaceholderText("Paste a path and press Enter")
        self.where.returnPressed.connect(self._go_typed)
        self.list = QListWidget()
        self.list.itemActivated.connect(self._activate)
        self.list.currentItemChanged.connect(lambda *_: self._sync_ok())
        self.ok = QPushButton("OK")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.accept)
        lay = QVBoxLayout(self)
        if text:  # what the picker is for, said where the choice is made (the page used to be preceded by a message)
            note = QLabel(text)
            note.setWordWrap(True)
            lay.addWidget(note)
        lay.addWidget(self.where)
        lay.addWidget(self.list, 1)
        self.button_row = _centered_row(self.ok)
        lay.addLayout(self.button_row)
        self._load(start)

    def focus_default(self) -> None:
        self.list.setFocus()

    def _load(self, path: Path) -> None:
        self.cwd = path
        self.where.setText(str(path))
        self.where.setCursorPosition(0)
        self.list.clear()
        entries = [("[ Use this folder ]", path)] if self.folders or self.anything else []
        entries += [("..", path.parent)] if path.parent != path else []
        try:
            children = sorted(path.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))
        except OSError:
            children = []
        entries += [
            (c.name + ("/" if c.is_dir() else ""), c)
            for c in children
            if c.is_dir() or self.anything or (not self.folders and c.suffix.lower() in (".exe", *BATCH_SUFFIXES))
        ]
        for label, target in entries:
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, str(target))
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        self._sync_ok()

    def _typed_path(self) -> Path:
        text = self.where.text().strip().strip("\"'")
        return Path(text).expanduser() if text else self.cwd

    def _go_typed(self) -> None:
        """Enter in the path field: a folder is opened (and "Use this folder" is what OK takes); a file, where files are picked,
        is taken as it is."""
        text = self.where.text().strip().strip("\"'")
        path = self._typed_path()
        if path.is_dir():
            self._load(path)
            self.list.setFocus()
        elif not self.folders and path.is_file():
            self.win.back()
            self.on_pick(str(path))
        else:
            self.win.notify(f"{text} is not {'a folder' if self.folders else 'a folder or file'} on this computer", "warning")

    def _picks_here(self, item: QListWidgetItem | None) -> bool:
        """Whether OK would take what `item` is: the folder being browsed (folders mode, on its own entry), or a file."""
        if item is None:
            return False
        if self.folders:
            return self.list.row(item) == 0
        if self.anything and self.list.row(item) == 0:
            return True
        return not Path(item.data(Qt.UserRole)).is_dir()

    def _sync_ok(self) -> None:
        self.ok.setEnabled(self._picks_here(self.list.currentItem()))

    def _activate(self, item: QListWidgetItem) -> None:
        """A folder opens; a file, or "Use this folder", is only selected: OK takes it."""
        if self._picks_here(item):
            self.focusNextChild()
        else:
            self._load(Path(item.data(Qt.UserRole)))

    def accept(self) -> None:
        if (self.folders or self.anything) and self._typed_path() != self.cwd:
            self._go_typed()  # a path typed or pasted and not entered yet is opened first, so OK never takes another folder
            return
        item = self.list.currentItem()
        if not self._picks_here(item):
            return
        picked = self.cwd if self.folders or (self.anything and self.list.row(item) == 0) else Path(item.data(Qt.UserRole))
        self.win.back()
        self.on_pick(str(picked))


class LaunchArgsPage(EntriesPage):
    """The arguments the game's executable is started with, as tags: each is one option with what goes with it, or an environment
    variable (NAME=value) set before the game starts. Typed text is split into tags at each word that starts with - or --, and
    at each NAME=value. OK keeps the list, and every launch and shortcut uses it from then
    on; the server gets it merged tag by tag with its own."""

    def __init__(self, win: "MainWindow", page: "ExecutablePage", rec: InstalledGame):
        self.page, self.rec = page, rec
        current = load_library().get(rec.game_id)  # what is kept now: the page's own copy of the record can be older
        super().__init__(
            win,
            "Launch arguments",
            "Each tag is an option with what goes with it, or an environment variable (NAME=value) the game starts with. Type "
            "arguments and press + to add them: they split at each - or --. Press Enter on a tag, or its minus, to take it out.",
            "e.g. -windowed -res 1280 720 WINEDLLOVERRIDES=dinput8=n,b",
            list((current or rec).launch_args),
            launchargs.split_tags,
            lambda tag: None if launchargs.is_tag(tag) else "A launch argument can be 200 characters at most, on one line",
            self.save,
            launchargs.MAX_TAGS,
        )

    def save(self, tags: list[str]) -> None:
        manager.set_launch_args(self.rec, tags, self.win.app.settings.launcher)  # the launch script too
        self.page.refresh_args()
        self.win.app.send_launch_args(self.rec)  # merged with the server's, which gets what it lacks


class ExecutablePage(Page):
    """The "awaiting executable info" step: pick what to run, then create the entries."""

    modal = True
    show_close = False  # Later is the way out

    def __init__(self, win: "MainWindow", rec: InstalledGame, on_done, auto: bool = False):
        super().__init__()
        self.title = f"Choose the executable for {rec.name}"
        self.win, self.on_done, self.rec = win, on_done, rec
        self.auto = auto  # the one executable found is taken without asking (the switches stand as they are offered)
        self.root = Path(rec.install_dir)
        self.list = EdgeList()
        self.list.addItem("Looking for the executables...")  # no Qt.UserRole data: accept() ignores it until the scan replaces it
        win.app.run_bg(self._scan, on_error=lambda m: win.app.bridge.call.emit(lambda: self._scanned([], m)))
        self.list.itemActivated.connect(lambda _: self.focusNextChild())  # picking is not confirming
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        self.desktop = Toggle("Add to the applications menu")
        self.desktop.setChecked(rec.desktop_entry is not None if rec.executable else sys.platform != "win32")
        self.desktop.setVisible(sys.platform != "win32")
        self.on_desktop = Toggle("Put a shortcut on the desktop")
        self.on_desktop.setChecked(rec.desktop_shortcut is not None if rec.executable else True)
        self.steam = Toggle("Add to Steam")
        self.refresh_steam()
        ok = QPushButton("Use this executable")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        # The way out: Later while the install asks for the executable, Back when it is opened from the game's Options.
        later = QPushButton("Later" if rec.state == "awaiting_executable" else "Back")
        later.setProperty("danger", True)  # leaving it abandons the choice, so it reads in red
        later.clicked.connect(win.back)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Which file starts the game?"))
        lay.addWidget(self.list, 1)
        lay.addWidget(self.desktop)
        lay.addWidget(self.on_desktop)
        lay.addWidget(self.steam)
        self.args_label = QLabel()
        edit_args = QPushButton("Edit")
        edit_args.clicked.connect(lambda: win.push(LaunchArgsPage(win, self, rec)))
        self.refresh_args()
        args_row = QHBoxLayout()
        args_row.addWidget(self.args_label, 1)
        args_row.addWidget(edit_args)
        lay.addLayout(args_row)
        row = QHBoxLayout()
        row.addWidget(browse)
        row.addStretch()
        row.addWidget(later)
        row.addWidget(ok)
        lay.addLayout(row)

    def _scan(self) -> None:
        """The walk of a big install folder (a modded game, written to by its own install) takes a while: not on the GUI thread."""
        found = [(exe, exe.stat().st_size) for exe in list_executables(self.root)]
        self.win.app.bridge.call.emit(lambda: self._scanned(found))
        # The server may be slow or out of reach: the list is on screen first and the one it knows is picked when it answers.
        known = logstore.best_effort("Could not ask the server for the executable", launchsettings.remembered_executable, self.win.app.client(), self.rec)
        if known is not None:
            self.win.app.bridge.call.emit(lambda: self._stand_on(known))

    def _scanned(self, found: list[tuple[Path, int]], error: str = "") -> None:
        self.list.clear()
        for exe, size in found:
            self._add(exe, size)
        if error:
            self.list.addItem(f"Could not look: {error}")
        if found:
            self.list.setCurrentRow(0)
        if self.auto and len(found) == 1 and not error and self.win.current_page() is self:
            self.accept()

    def _add(self, exe: Path, size: int, row: int | None = None) -> None:
        item = QListWidgetItem(f"{exe.relative_to(self.root)}   ({fmt_bytes(size)})")
        item.setData(Qt.UserRole, str(exe))
        self.list.addItem(item) if row is None else self.list.insertItem(row, item)

    def _stand_on(self, known: Path) -> None:
        """The executable the server kept for the game (the last time it was chosen) becomes the one the list stands on, so Use
        this executable is enough; it is added at the top when the scan did not find it. A row the person already moved to is left."""
        if self.list.currentRow() > 0:
            return
        for row in range(self.list.count()):
            if self.list.item(row).data(Qt.UserRole) == str(known):
                self.list.setCurrentRow(row)
                return
        try:
            self._add(known, known.stat().st_size, row=0)
        except (OSError, ValueError):
            return
        self.list.setCurrentRow(0)

    def focus_default(self) -> None:
        self.list.setFocus()

    def refresh_steam(self) -> None:
        """The Steam switches as the integration settings stand: off where the user left an account out (or all of them)."""
        settings = self.win.app.settings
        self.steam_wanted = selfsteam.accounts(settings)
        self.steam.setEnabled(bool(self.steam_wanted))
        self.steam.setChecked(bool(self.steam_wanted))

    def steam_users(self) -> list[Path]:
        """The accounts are not picked here (the screen would be too full): they are the ones in Settings > Steam integration."""
        return list(self.steam_wanted) if self.steam.isChecked() else []

    def refresh_args(self) -> None:
        tags = (load_library().get(self.rec.game_id) or self.rec).launch_args
        self.args_label.setText("Launch arguments: " + ("  ".join(tags) if tags else "none"))
        self.args_label.setWordWrap(True)

    def _browse(self) -> None:
        def picked(path: str) -> None:
            item = QListWidgetItem(f"{path}   (manual)")
            item.setData(Qt.UserRole, path)
            self.list.insertItem(0, item)
            self.list.setCurrentRow(0)

        self.win.push(BrowsePage(self.win, self.root, picked))

    def accept(self) -> None:
        item = self.list.currentItem()
        if item is None or item.data(Qt.UserRole) is None:  # nothing yet, or the "looking" / "could not look" row
            return
        users = self.steam_users()
        self.win.back()
        self.on_done(item.data(Qt.UserRole), users, self.desktop.isChecked(), self.on_desktop.isChecked())


SHORT_RUN = 120  # seconds: a game that ends sooner than this did not run, and its log is sent (see logsend.send_for_game)
SHOT_SIZE = QSize(224, 126)
# What the main button says while a game has a job: it is set up, removed, or has winecfg open.
JOB_TEXT = {
    "setup": "Setting up...",
    "uninstall": "Uninstalling...",
    "winecfg": "winecfg is open...",
    "proton": "Downloading Proton...",
    "winetricks": "winetricks is running...",
    "rebuild": "Rebuilding the prefix...",
    "tool": "A program is open in the prefix...",
    "nuke": "Clearing custom settings...",
    "repair": "Repairing...",
}
# Wine's own programs offered by Launch executable: (label, (program, arguments...)).
PREFIX_TOOLS = (
    ("Registry editor (regedit)", ("regedit",)),
    ("Command prompt (cmd)", ("wineconsole", "cmd")),
    ("File manager (winefile)", ("winefile",)),
    ("Control panel (control)", ("control",)),
    ("Task manager (taskmgr)", ("taskmgr",)),
    ("Uninstall programs (uninstaller)", ("uninstaller",)),
)
# Set on a strip item that is a video: its YouTube id (a screenshot has its URL in Qt.UserRole instead).
VIDEO_ROLE = Qt.UserRole + 1


class SearchBox(QLineEdit):
    """The search field: a cross in its corner empties it, and so does Ctrl+Backspace (which would otherwise delete a
    word), the keyboard's way of the pad's R2."""

    def __init__(self) -> None:
        super().__init__()
        self._clear = QAction(clear_icon(), "Clear the search", self)
        self._clear.triggered.connect(self.empty)
        self.addAction(self._clear, QLineEdit.TrailingPosition)
        self._clear.setVisible(False)
        self.textChanged.connect(lambda text: self._clear.setVisible(bool(text)))

    def empty(self) -> None:
        self.clear()
        self.setFocus()

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802 - Qt's name
        if e.key() == Qt.Key_Backspace and e.modifiers() & Qt.ControlModifier:
            self.clear()
            e.accept()
            return
        super().keyPressEvent(e)


class EdgeList(QListWidget):
    """A list that hands focus on past its first and last row, so a pad can walk through a stack of lists. It is as tall as
    its rows (`set_natural_height`) when the window has the room, and gives height back (scrolling) when it has not, so a
    short window is not held tall by the sidebar."""

    MIN_HEIGHT = 64  # what it can be squeezed to; a list that matters more is given a higher floor (`keep`)
    _natural = 0

    def keep(self, height: int) -> None:
        """The height it keeps before it gives any back: the more important a list, the higher."""
        self.MIN_HEIGHT = height
        self.updateGeometry()

    def set_natural_height(self, height: int) -> None:
        self._natural = height
        self.setMaximumHeight(height)
        self.updateGeometry()

    _fit_cap = 0
    _fit_width = 0

    def fit_rows(self, cap: int | None = None) -> None:
        """As tall as all its rows (a row that wraps is as tall as its lines), up to `cap`. Done again when the width
        changes, since that changes how the rows wrap."""
        if cap is not None:
            self._fit_cap = cap
        rows = sum(self._row_height(i) for i in range(self.count()))
        self.set_natural_height(min(self._fit_cap, rows + 12) if rows else 0)

    def _row_height(self, index: int) -> int:
        """A row's height: its text over as many lines as the width makes (the list's own hint counts one), or its icon."""
        hint = self.sizeHintForRow(index)
        if not self.wordWrap():
            return hint
        item = self.item(index)
        room = max(40, self.viewport().width() - (self.iconSize().width() + 28 if not item.icon().isNull() or self.iconSize().width() else 20))
        text = QFontMetrics(self.font()).boundingRect(QRect(0, 0, room, 10_000), int(Qt.TextWordWrap), item.text())
        return max(hint, text.height() + 22, self.iconSize().height() + 14)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if self._fit_cap and self.width() != self._fit_width:
            self._fit_width = self.width()
            QTimer.singleShot(0, self.fit_rows)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt's name
        size = super().sizeHint()
        return QSize(size.width(), self._natural) if self._natural else size

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        size = super().minimumSizeHint()
        return QSize(size.width(), min(self._natural, self.MIN_HEIGHT)) if self._natural else size

    step = None  # (widget, direction) -> bool: where Down from the last row and Up from the first go (the sidebar walks round)

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() == Qt.Key_Down and self.currentRow() >= self.count() - 1:
            if not (self.step and self.step(self, 1)):
                self.focusNextChild()
        elif e.key() == Qt.Key_Up and self.currentRow() <= 0:
            if not (self.step and self.step(self, -1)):
                self.focusPreviousChild()
        else:
            super().keyPressEvent(e)

    def _hold(self, held: bool) -> None:
        """The stylesheet draws the row the pad is on brighter than the one that is only chosen (see `theme.STYLE`)."""
        self.setProperty("held", held)
        self.style().unpolish(self)
        self.style().polish(self)

    def focusInEvent(self, e) -> None:  # noqa: N802 - Qt's name
        super().focusInEvent(e)
        if self.count() and self.currentRow() < 0:
            self.setCurrentRow(0)  # a list that was drawn again has no row: the pad has to be seen on one
        self._hold(True)
        self.viewport().update()

    def focusOutEvent(self, e) -> None:  # noqa: N802
        super().focusOutEvent(e)
        self._hold(False)
        self.viewport().update()


class GradientHeading(QPushButton):
    """A sidebar heading: bold capitals in the accent gradient, underlined while it has the focus."""

    def __init__(self) -> None:
        super().__init__()
        self.setFlat(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    step = None  # as EdgeList's: Up and Down walk the sidebar

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        direction = {Qt.Key_Down: 1, Qt.Key_Up: -1}.get(e.key())
        if direction is None or not (self.step and self.step(self, direction)):
            super().keyPressEvent(e)

    def _font(self) -> QFont:
        font = self.font()
        font.setPixelSize(14)
        font.setBold(True)
        return font

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt's name
        metrics = QFontMetrics(self._font())
        return QSize(metrics.horizontalAdvance(self.text()) + 8, metrics.height() + 12)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(self._font())
        width = max(1, QFontMetrics(self._font()).horizontalAdvance(self.text()))
        pen = QPen(QBrush(accent_gradient(0, 0, width, 0)), 1)
        painter.setPen(pen)
        painter.drawText(self.rect().adjusted(0, 6, 0, -4), Qt.AlignLeft | Qt.AlignVCenter, self.text())
        if self.hasFocus():
            painter.setPen(QPen(QBrush(accent_gradient(0, 0, width, 0)), 2))
            painter.drawLine(0, self.height() - 2, width, self.height() - 2)


class SidebarSection(QWidget):
    """A heading that folds its list away (a click, Enter or A on it), so the sections below get the room. It remembers
    being folded between runs."""

    def __init__(self, key: str, title: str, body: QWidget, settings: Settings, folded_changed=lambda: None) -> None:
        super().__init__()
        self.key, self.title, self.body, self.settings = key, title, body, settings
        self.folded_changed = folded_changed
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)  # as tall as its list wants, never padded out
        self.heading = GradientHeading()
        self.heading.setObjectName("sectionHeading")
        self.heading.clicked.connect(self.toggle)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        lay.addWidget(self.heading)
        lay.addWidget(body, 1)
        self._apply()

    @property
    def folded(self) -> bool:
        return self.key in self.settings.collapsed_sections

    def toggle(self) -> None:
        sections = [k for k in self.settings.collapsed_sections if k != self.key]
        if not self.folded:
            sections.append(self.key)
        self.settings.collapsed_sections = sections
        self._apply()
        self.folded_changed()
        logstore.best_effort("Could not save which sections are folded", save_settings, self.settings)

    def _apply(self) -> None:
        self.heading.setText(f"{'\u25b8' if self.folded else '\u25be'}  {self.title.upper()}")
        self.body.setVisible(not self.folded)
        self.heading.setAccessibleName(f"{self.title}, {'folded' if self.folded else 'open'}")


class StripList(QListWidget):
    """One horizontal row of thumbnails. Up/Down leave the row, so a pad can reach the buttons."""

    def __init__(self):
        super().__init__()
        self.setViewMode(QListView.IconMode)
        self.setFlow(QListView.LeftToRight)
        self.setWrapping(False)
        self.setMovement(QListView.Static)
        self.setIconSize(SHOT_SIZE)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._last_row = 0
        self.below = lambda: None  # the control Down goes to (the page's buttons); the focus chain when it says none

    def focusInEvent(self, e) -> None:
        super().focusInEvent(e)
        if self.count() and self.currentRow() < 0:
            self.setCurrentRow(min(self._last_row, self.count() - 1))

    def focusOutEvent(self, e) -> None:
        # A thumbnail stays highlighted only while the strip has the focus.
        if self.currentRow() >= 0:
            self._last_row = self.currentRow()
        self.clearSelection()
        self.setCurrentRow(-1)
        super().focusOutEvent(e)

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() == Qt.Key_Down:
            target = self.below()
            if target is not None and target.isVisibleTo(self.window()) and target.isEnabled():
                target.setFocus(Qt.TabFocusReason)  # the buttons are rebuilt as a game moves on, which leaves them out of the chain's order
            else:
                self.focusNextChild()
        elif e.key() == Qt.Key_Up:
            self.focusPreviousChild()
        else:
            super().keyPressEvent(e)


class ViewerPage(Page):
    """Full-size screenshot; Left/Right to flip, Back to return."""

    title = "Screenshots"

    def __init__(self, urls: list[str], pixmaps: dict[str, QPixmap], index: int):
        super().__init__()
        self.urls, self.pixmaps, self.index = urls, pixmaps, index
        self.setFocusPolicy(Qt.StrongFocus)
        self.label = QLabel()
        self.label.setAlignment(Qt.AlignCenter)
        QVBoxLayout(self).addWidget(self.label)

    def focus_default(self) -> None:
        self.setFocus()
        self._render()

    def resizeEvent(self, e) -> None:
        self._render()

    def _render(self) -> None:
        pix = self.pixmaps[self.urls[self.index]]
        self.label.setPixmap(pix.scaled(self.label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.title = f"Screenshot {self.index + 1} / {len(self.urls)}"

    def keyPressEvent(self, e: QKeyEvent) -> None:
        step = {Qt.Key_Right: 1, Qt.Key_Down: 1, Qt.Key_Left: -1, Qt.Key_Up: -1}.get(e.key())
        if step:
            self.index = (self.index + step) % len(self.urls)
            self._render()
        else:
            super().keyPressEvent(e)


def run_uninstall(
    win: "MainWindow", rec: InstalledGame, and_server_cache: bool = False, on_change=lambda: None, all_copies: bool = False
) -> None:
    """Take a game off this device: the saves are backed up and questions asked first, then the files go. `on_change` runs
    whenever the state of the game's job changes (it began, ended or was called off), for the page that shows it."""
    app = win.app
    if rec.imported:  # a game from outside MOG is taken out of MOG, never deleted
        win.importing.remove(rec, on_change)
        return
    if rec.copies and not all_copies:  # the game was copied: which one goes is asked
        def picked(folder: str | None) -> None:
            if folder is None:  # all of them
                run_uninstall(win, rec, and_server_cache, on_change, all_copies=True)
            else:
                uninstall_one_copy(win, rec, folder, on_change)

        win.pick_copy(rec, "Which copy do you want to uninstall?", picked, with_all=True)
        return

    def start() -> None:
        """From the first Yes the main button shows it: the saves are backed up and questions asked before the
        files go, and the button should not look idle meanwhile."""
        app.jobs[rec.game_id] = "uninstall"
        on_change()
        win.saves.final_backup(rec, after_files, on_abort=stop)

    def stop() -> None:
        app.jobs.pop(rec.game_id, None)
        on_change()

    def remove(delete_prefix: bool) -> None:
        app.jobs[rec.game_id] = "uninstall"
        on_change()

        def work() -> None:
            leftovers = manager.uninstall(rec, delete_prefix)
            cache_error = ""
            had_cache = True
            if and_server_cache:
                try:
                    had_cache = app.client().clear_cache(rec.game_id)
                except Exception as e:  # noqa: BLE001 - reported below
                    cache_error = str(e)
            app.bridge.call.emit(lambda: finish(leftovers, cache_error, had_cache))

        def finish(leftovers: list[str], cache_error: str, had_cache: bool = True) -> None:
            app.jobs.pop(rec.game_id, None)
            try:
                if cache_error:
                    app.bridge.error.emit(f"Could not delete the server cache: {cache_error}")
                if leftovers:
                    win.message(f"Could not remove everything, delete by hand: {', '.join(leftovers)}", "error")
                else:
                    cache = " and its server cache deleted" if had_cache else " (it had no cache on the server)"
                    win.message(f"{rec.name} uninstalled" + (cache if and_server_cache and not cache_error else ""), "info")
                win.refresh_items()
            finally:
                on_change()  # whatever went wrong above, the button must stop saying "Uninstalling..."

        def failed(message: str) -> None:
            app.jobs.pop(rec.game_id, None)
            win.message(f"Could not uninstall {rec.name}: {message}", "error")
            on_change()

        app.run_bg(work, on_error=failed)

    def after_files() -> None:
        if rec.prefix and Path(rec.prefix).exists():
            win.ask(
                "Also delete the local Wine prefix?\nIt may contain your save files. This cannot be undone.",
                lambda: remove(True),
                on_no=lambda: remove(False),
                danger=True,
                game=rec.game_id,
                on_cancel=stop,
            )
        else:
            remove(False)

    what = "its shortcuts and the install cache on the server" if and_server_cache else "its shortcuts"
    win.ask(
        f"Delete the game files of {rec.name}, {what}?",
        start,
        danger=True,
        game=rec.game_id,
    )


def uninstall_one_copy(win: "MainWindow", rec: InstalledGame, folder: str, on_change=lambda: None) -> None:
    """Delete one of the copies of a game that has several. The game stays: its record, entries and saves are kept, and when
    the copy in use goes another takes its place."""
    app = win.app
    view = manager.copy_view(rec, folder)

    def remove(delete_prefix: bool) -> None:
        app.jobs[rec.game_id] = "uninstall"
        on_change()

        def work() -> None:
            leftovers = manager.uninstall_copy(rec, folder, delete_prefix, app.settings.launcher)
            app.bridge.call.emit(lambda: finish(leftovers))

        def finish(leftovers: list[str]) -> None:
            app.jobs.pop(rec.game_id, None)
            if leftovers:
                win.message(f"Could not remove everything, delete by hand: {', '.join(leftovers)}", "error")
            else:
                win.message(f"The copy of {rec.name} in {folder} was deleted", "info")
            win.refresh_items()
            on_change()

        def failed(message: str) -> None:
            app.jobs.pop(rec.game_id, None)
            win.message(f"Could not delete the copy in {folder}: {message}", "error")
            on_change()

        app.run_bg(work, on_error=failed)

    def after_yes() -> None:
        if view.prefix and Path(view.prefix).exists() and Path(view.prefix).is_relative_to(folder):
            win.ask(
                "Also delete the Wine prefix of this copy?\nIt may contain your save files. This cannot be undone.",
                lambda: remove(True),
                on_no=lambda: remove(False),
                danger=True,
                game=rec.game_id,
            )
        else:
            remove(False)

    win.ask(f"Delete the copy of {rec.name} in {folder}? The other copies stay.", after_yes, danger=True, game=rec.game_id)


class GamePage(Page):
    """Install/play screen. Stays alive across navigation so an install keeps
    reporting into it while the user browses the library."""

    def __init__(self, win: "MainWindow", game: dict):
        super().__init__()
        self.win, self.app, self.game = win, win.app, game
        self.title = game["name"]
        self.cover = CoverLabel(COVER_SIZE)
        self.cover.setFocusPolicy(Qt.TabFocus)  # the Tab rotation stops on the game's cover, back to it from the buttons
        self.has_hltb = False
        self._built = False  # the page is complete (see _fit_to_room)
        self._full_min = QSize(0, 0)  # what the page needs with everything showing, as last seen
        self._short = self._narrow = False  # whether the description and screenshots, or the HowLongToBeat table, are dropped
        self._set_cover(win.cover_for(game["id"]))
        info_col = QVBoxLayout()
        self.version_label = QLabel()
        self.version_label.setWordWrap(True)
        info_col.addWidget(self.version_label)
        form = QFormLayout()
        # Some desktop styles keep a field at its size hint, and a word-wrapped label's hint is a
        # narrow guess: the text then wraps early and its row is cut off.
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignTop)
        form.setHorizontalSpacing(28)
        form.setVerticalSpacing(5)

        def row(label: str, widget: QLabel) -> None:
            key = QLabel(label.upper())  # the name small, dim and capitalised, its value large and bright
            key.setObjectName("metaKey")
            key.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            widget.setObjectName("metaValue")
            form.addRow(key, widget)

        # Wrapped labels here are ParagraphLabels: a plain word-wrapped one makes the header's height depend on its
        # width, and when the window is short the form rows are squeezed under their own height.
        for label, value in metadata_lines(game):
            row(label, ParagraphLabel(value, max_lines=3, min_lines=1))
        self.controller_icon, self.controller_label = QLabel(), QLabel()
        self.controller_icon.setFixedSize(30, 30)
        pad = QWidget()
        pad_row = QHBoxLayout(pad)
        pad_row.setContentsMargins(0, 0, 0, 0)
        pad_row.setSpacing(8)
        pad_row.addWidget(self.controller_icon)
        pad_row.addWidget(self.controller_label, 1)
        self.controller_label.setObjectName("metaValue")
        self.controller_key = QLabel("GAMEPAD")
        self.controller_key.setObjectName("metaKey")
        self.controller_key.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        form.addRow(self.controller_key, pad)
        self.info_form, self.controller_row = form, pad
        self._show_controller()
        self.size_label = QLabel("...")
        row("Size on server", self.size_label)
        self.played_label = QLabel()
        row("Last played", self.played_label)
        self.playtime_label = QLabel()
        row("Time played", self.playtime_label)
        self.sync_label = ParagraphLabel(max_lines=2, min_lines=1)
        row("Last save sync", self.sync_label)
        self.sync_key = form.labelForField(self.sync_label)
        info_col.addLayout(form)
        text = game.get("summary") or (game.get("igdb_metadata") or {}).get("summary") or ""
        self.summary = ParagraphLabel(text, min_lines=3)
        self.summary.setObjectName("summary")
        info_col.addSpacing(12)
        info_col.addWidget(self.summary)
        info_col.addStretch()
        head = QHBoxLayout()
        self.head = head
        head.setContentsMargins(14, 14, 14, 14)
        head.setSpacing(24)
        head.addWidget(self.cover)
        head.addLayout(info_col, 1)
        self.hltb_box = QFrame()
        self.hltb_box.setObjectName("hltbBox")
        QGridLayout(self.hltb_box).setContentsMargins(16, 12, 16, 12)
        head.addWidget(self.hltb_box, 0, Qt.AlignTop)
        self._show_hltb()
        self.header = HeaderArt()
        self.header.setLayout(head)

        self.shots = StripList()
        self.shots.setFixedHeight(SHOT_SIZE.height() + 30)
        self.shots.below = lambda: self.first
        self.shot_urls = screenshot_urls(game)
        self.shot_pix: dict[str, QPixmap] = {}
        self._videos = 0  # video thumbnails at the front of the strip
        self.shots.setVisible(bool(self.shot_urls))
        self.shots.itemActivated.connect(self._open_shot)

        self.status = QLabel()
        self._status_red = False
        self.bar = QProgressBar()
        self.buttons = QHBoxLayout()
        self.first: QPushButton | None = None
        lay = QVBoxLayout(self)
        lay.addWidget(self.header)
        lay.addWidget(self.shots)
        lay.addSpacing(6)
        for w in (self.status, self.bar):
            lay.addWidget(w)
        lay.addSpacing(14)  # lifts the bar, and the screenshots above it, off the buttons
        lay.addLayout(self.buttons)
        b = self.app.bridge
        b.progress.connect(self._on_progress)
        b.log.connect(self._on_log)
        b.finished.connect(self._on_finished)
        b.image.connect(self._on_image)
        b.video.connect(self._on_video)
        b.game_size.connect(self._on_size)
        b.game_sizes.connect(self._on_sizes)
        b.mods_loaded.connect(self._on_mods)
        b.played.connect(self._on_played)
        b.header_art.connect(self._on_header_art)
        b.cover.connect(lambda gid, _blob: gid == self.game["id"] and self._set_cover(win.cover_for(gid)))
        b.activity.connect(self._sync_buttons)  # an install that began or ended elsewhere
        if not local_only(game):  # the server has nothing to say about a game it has no entry for
            self.app.fetch_images(self.shot_urls, game["id"])
            self.app.fetch_videos(game["id"])
            self.app.fetch_header_art(game)
        self._update_version_label()
        if not local_only(game):
            self.app.load_size(game["id"])
            self.app.load_mods(game["id"])
        self._show_play_rows()
        self.rebuild()
        self._built = True
        self._fit_to_room()

    def resizeEvent(self, e) -> None:  # noqa: N802 - Qt's name
        super().resizeEvent(e)
        self._fit_to_room()

    def _fit_to_room(self) -> None:
        """A small window keeps the cover (smaller), the status, the bar and the buttons, and drops the description, the
        screenshots and the HowLongToBeat table, which a larger one shows again. Each goes when the page has less room than it
        needs with everything showing (plus a little, so the choice is made above what the full page can shrink to and the two
        layouts never fight over a size)."""
        if not self._built:
            return
        if not (self._short or self._narrow):
            self._full_min = self.minimumSizeHint()  # everything shows: this is what it takes
        short = self.height() < self._full_min.height() + ROOM_SLACK
        narrow = self.width() < self._full_min.width() + ROOM_SLACK
        self._short, self._narrow = short, narrow
        self.shots.setVisible(bool(self.shot_urls or self._videos) and not short)
        self.summary.setVisible(not short)
        self.hltb_box.setVisible(self.has_hltb and not narrow)
        self.head.setContentsMargins(*((8, 8, 8, 8) if short else (14, 14, 14, 14)))

    def _show_controller(self) -> None:
        """What the server says of gamepad support, with the crossed-out gamepad for a game that has none (it is played with
        keyboard and mouse); no row at all when it does not know."""
        text = controller_line(self.game) if self.app.settings.controller_support else ""
        self.info_form.setRowVisible(self.controller_row, bool(text))  # the row goes whole, with its spacing
        self.controller_label.setText(text)
        icon = bool(text) and keyboard_only(self.game)
        self.controller_icon.setPixmap(no_gamepad_icon(30) if icon else QPixmap())
        self.controller_icon.setVisible(icon)

    def _show_hltb(self) -> None:
        """The HowLongToBeat times as a small table at the right of the header; no table when there are none."""
        grid = self.hltb_box.layout()
        while grid.count():
            grid.takeAt(0).widget().deleteLater()
        rows = hltb_lines(self.game)
        self.has_hltb = bool(rows)
        self._fit_to_room()
        if not rows:
            return
        title = QLabel("HOW LONG TO BEAT")
        title.setObjectName("hltbTitle")
        grid.addWidget(title, 0, 0, 1, 2)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(6)
        for i, (label, value) in enumerate(rows, start=1):
            name, time = QLabel(label), QLabel(value)
            name.setObjectName("hltbLabel")
            time.setObjectName("hltbTime")
            time.setAlignment(Qt.AlignRight)
            grid.addWidget(name, i, 0)
            grid.addWidget(time, i, 1)

    def _on_mods(self, gid: int, found: list) -> None:
        if gid == self.game["id"] and found:  # the Mods button appears; a game with none changes nothing
            self.rebuild()

    def open_mods(self) -> None:
        self.win.push(ModsPage(self.win, self.game, self.app.mods.get(self.game["id"], [])))

    def _on_size(self, gid: int, size: int) -> None:
        if gid == self.game["id"]:
            self.size_label.setText(fmt_bytes(size))

    def _on_sizes(self, gid: int, held: dict) -> None:
        if gid == self.game["id"]:
            parts = [
                f"{name} {fmt_bytes(held[key])}"
                for name, key in (("Installer", "installer"), ("Cache", "cache"), ("Saves", "saves"))
                if held[key]
            ]
            total = fmt_bytes(held["total"])
            self.size_label.setText(f"{total} ({', '.join(parts)})" if len(parts) > 1 else total)

    def _on_played(self, gid: int) -> None:
        group = self._group()
        if gid == self.game["id"] or (group is not None and any(m["id"] == gid for m in group.members)):
            self._show_play_rows()

    def _show_play_rows(self) -> None:
        """When this machine last started the game, and whether its saves were synced when it was closed."""
        gid = self.game["id"]
        group = self._group()
        members = group.members if group else [self.game]
        device = devices.known_device()
        played, machine = ordering.last_played_on(
            Group(members=members, versions=members), played_at.history(), device.name if device else None
        )
        text = sync_ui.when_epoch(played) if played else "Never"
        self.played_label.setText(f"{text} on {machine}" if played and machine else text)
        self.playtime_label.setText(playtime.describe(ordering.playtime(Group(members=members, versions=members))))
        rec = load_library().get(gid)
        enabled = bool(rec) and sync.enabled(rec, self.app.settings)
        self.sync_key.setVisible(enabled)
        self.sync_label.setVisible(enabled)
        if enabled:
            self.sync_label.set_paragraph(sync_ui.describe_check(load_state(gid)))

    def _on_header_art(self, gid: int, blob: bytes) -> None:
        pix = QPixmap()
        if gid == self.game["id"] and pix.loadFromData(blob):
            self.header.set_image(pix)

    def _set_cover(self, pix: QPixmap | None) -> None:
        if pix:
            self.cover.setPixmap(pix)

    def _group(self) -> Group | None:
        return self.app.group_of.get(self.game["id"])

    def _update_version_label(self) -> None:
        group = self._group()
        many = group is not None and len(group.versions) > 1
        self.version_label.setVisible(many)
        if many:
            self.version_label.setText(
                f"Version: {version_label(self.game, self.win.library.libraries)}  ({len(group.versions)} versions available)"
            )

    def switch_version(self, game: dict) -> None:
        """Show another version of the same title (its install state, cover and files)."""
        self.game = game
        self.title = game["name"]
        self._set_cover(self.win.cover_for(game["id"]))
        self._update_version_label()
        self.size_label.setText("...")
        self._show_controller()
        self._show_hltb()
        self.header.set_image(None)
        self.app.fetch_header_art(game)
        self.app.load_size(game["id"])
        self.app.load_mods(game["id"])
        self._show_play_rows()
        self.rebuild()

    def start_with(
        self, version: dict, installer: dict | None, extract: bool = False, steps: list[dict] | None = None
    ) -> None:
        self.switch_version(version)
        if steps:
            self.win.install_game(version, installer, self._installing, steps=steps)
        elif extract:
            self.win.install_game(version, installer, self._installing, extract=True)
        else:
            self.win.install_game(version, installer, self._installing)

    def _on_image(self, url: str, blob: bytes) -> None:
        pix = QPixmap()
        if url not in self.shot_urls or url in self.shot_pix or not pix.loadFromData(blob):
            return
        self.shot_pix[url] = pix
        item = QListWidgetItem()
        item.setData(Qt.DecorationRole, pix.scaled(SHOT_SIZE, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        item.setData(Qt.UserRole, url)
        self.shots.addItem(item)
        self._show_strip()

    def _on_video(self, game_id: int, entry: dict, blob: bytes) -> None:
        pix = QPixmap()
        if game_id != self.game["id"] or not pix.loadFromData(blob):
            return
        item = QListWidgetItem()
        item.setData(Qt.DecorationRole, with_play_badge(pix, videos.LABELS[entry["kind"]], SHOT_SIZE))
        item.setData(VIDEO_ROLE, entry["video_id"])
        item.setToolTip(entry["title"])
        self.shots.insertItem(self._videos, item)  # before the screenshots, after the videos already there
        self._videos += 1
        self._show_strip()

    def _show_strip(self) -> None:
        if self.shots.count() == 1:
            self.shots.setCurrentRow(0)
        if not self.shots.isVisibleTo(self) and not self._short:
            self.shots.setVisible(True)  # a game with videos and no screenshots
            self._fit_to_room()

    def _open_shot(self, item: QListWidgetItem) -> None:
        video_id = item.data(VIDEO_ROLE)
        if video_id:
            QDesktopServices.openUrl(QUrl(videos.watch_url(video_id)))
            return
        ordered = [u for u in self.shot_urls if u in self.shot_pix]
        self.win.push(ViewerPage(ordered, self.shot_pix, ordered.index(item.data(Qt.UserRole))))

    def focus_default(self) -> None:
        self.rebuild()
        if self.first:
            self.first.setFocus()

    def _on_progress(self, gid: int, written: int, total: int, label: str) -> None:
        if gid != self.game["id"]:
            return
        self._sync_buttons()
        if total:
            pct = max(0.0, min(1.0, written / total))
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(1000 * pct))
            self.bar.setFormat(f"{pct * 100:.1f}%")
        else:
            self.bar.setRange(0, 0)
        self._set_status_red(gid in self.app.no_space)
        self.status.setText(label)

    def _set_status_red(self, red: bool) -> None:
        """The line above the bar is red while the install waits for room on the disk."""
        if red != self._status_red:
            self._status_red = red
            self.status.setStyleSheet("color: #e2574c; font-weight: bold;" if red else "")

    def _on_log(self, gid: int, msg: str) -> None:
        if gid == self.game["id"]:
            logstore.info(f"{self.game['name']}: {msg}")

    def _on_finished(self, gid: int, err: str) -> None:
        if gid != self.game["id"]:
            return
        if err.startswith(manager.NEEDS_PICK):
            self.rebuild()
            self._ask_for_installer()
            return
        if err:
            self.win.message(f"{self.game['name']}: {err}", "error")
        self.rebuild()
        rec = load_library().get(gid)
        if rec and rec.state == "awaiting_executable" and not err:
            if self.win.current_page() is self:
                self.choose_executable(rec)
            else:
                self.win.message(
                    f"{self.game['name']} finished installing: choose the executable to finish the setup", "info", gid,
                    action=("Choose executable", lambda: (self.win.show_game(gid), self.choose_executable(rec))),
                )

    def _ask_for_installer(self) -> None:
        """The server could not choose the installer: the person does, here, from the list of what it found."""
        group = self._group()
        if self.win.current_page() is not self or group is None:
            self.win.message(
                f"{self.game['name']}: the server could not tell which installer to run. Open the game's page to choose which installer to run.",
                "warning",
            )
            return
        self.win.push(InstallerPickerPage(self.win, self, group, needed=True))

    def _check_again(self) -> None:
        self.win.app.relink_games()  # the folder may have been moved: the games are looked for in the install folders
        self.rebuild()
        self.win.library.update_presence()
        if self.first:
            self.first.setFocus()

    def walk(self, focus: QWidget, key: int) -> bool:
        """The arrows on a game's page, as it is laid out: the cover on top, the media strip under it, the buttons at the
        bottom. Left and Right go round the buttons, never out to the window's header; Up from the buttons goes to the
        media, or the cover where there are none, and Down comes back. True when the key was taken."""
        buttons = [
            w
            for w in (self.buttons.itemAt(i).widget() for i in range(self.buttons.count()))
            if isinstance(w, QPushButton) and w.isVisibleTo(self) and w.isEnabled()
        ]
        media = self.shots if self.shots.isVisibleTo(self) and self.shots.count() else None
        if focus in buttons:
            if key in (Qt.Key_Left, Qt.Key_Right):
                buttons[(buttons.index(focus) + (1 if key == Qt.Key_Right else -1)) % len(buttons)].setFocus(Qt.TabFocusReason)
            elif key == Qt.Key_Up:
                (media or self.cover).setFocus(Qt.TabFocusReason)
            return True
        if focus is self.cover:
            if key == Qt.Key_Down:
                target = media or (buttons[0] if buttons else None)
                if target is not None:
                    target.setFocus(Qt.TabFocusReason)
            return True
        return False

    def focus_default(self) -> None:
        # Entering a game lands on its first button (Play, Install, Resume...), as the pad expects.
        if self.first:
            self.first.setFocus()
        else:
            self.setFocus()

    def _button(self, text: str, fn, default: bool = False, danger: bool = False) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("danger", danger)
        btn.clicked.connect(fn)
        if default:
            btn.setDefault(True)
        self.buttons.addWidget(btn)
        return btn

    _rebuilding = False
    _rebuild_again = False
    _starting = False  # Play was pressed and the game is not up yet (see `play`)

    def rebuild(self) -> None:
        """Make the buttons again. Asked while they are being made (filling them reads the progress, which looks at
        whether they are stale), it is done once more afterwards: made in the middle, they would be added twice."""
        if self._rebuilding:
            self._rebuild_again = True
            return
        self._rebuilding = True
        # The window's own record of what has the focus, which holds while the window is not the active one: a button
        # that is made again must keep it, or the pad's A afterwards reaches nothing.
        old = [self.buttons.itemAt(i).widget() for i in range(self.buttons.count())]
        old = [w for w in old if w is not None]
        focused = self.window().focusWidget()
        place = old.index(focused) if focused in old else None
        was_first = place is not None and old[place] is self.first
        try:
            while True:
                self._rebuild_again = False
                while self.buttons.count():
                    w = self.buttons.takeAt(0).widget()
                    if w:
                        w.hide()  # until it is gone it must not take the focus (a message closing hands it back to what had it)
                        w.deleteLater()
                self.buttons.addStretch()  # the buttons sit in the middle, none wider than the stylesheet allows
                self.play_ring = None
                self._fill_buttons()
                self.buttons.addStretch()
                self.update_transfer()
                if not self._rebuild_again:
                    break
        finally:
            self._rebuilding = False
        if place is not None:
            now = [self.buttons.itemAt(i).widget() for i in range(self.buttons.count())]
            now = [w for w in now if w is not None and w.isEnabled()]
            target = self.first if was_first or place >= len(now) else now[place]
            if target is not None:
                target.setFocus()

    def _buttons_key(self) -> tuple:
        """What the buttons depend on: when it changes, the ones shown are stale."""
        gid = self.game["id"]
        rec = load_library().get(gid)
        app = self.app
        return (gid in app.installs, gid in app.stopping, gid in app.vnc, app.jobs.get(gid), rec.state if rec else None)

    def _sync_buttons(self) -> None:
        """An install started, ended or changed from elsewhere (resumed at start, a link from the web, the sidebar):
        the buttons of a page that was already built follow."""
        if self._built and self._buttons_key() != self._shown_key:
            self.rebuild()

    def _fill_buttons(self) -> None:
        gid = self.game["id"]
        rec = load_library().get(gid)
        self._shown_key = self._buttons_key()
        self.first = None
        if gid not in self.app.installs:
            self._set_status_red(False)
        if job := self.app.jobs.get(gid):
            doing = JOB_TEXT[job]
            self.status.setText(doing)
            self.bar.setRange(0, 0)  # the bar moves too: no figure, but it is going on
            if job == "repair":
                self.show_repair()
            busy = self._button(doing, lambda: None, True)
            busy.setEnabled(False)
            self.play_ring = SpinRing(busy)
            self.play_ring.set_active(True)
            return
        if gid in self.app.installs:
            self.status.setText("Installing... you can go back, it keeps running")
            written, total, label = self.app.progress.get(gid, (0, 0, ""))
            self._on_progress(gid, written, total, label or self.status.text())
            if gid in self.app.vnc:
                self._button("Open installer display", lambda: QDesktopServices.openUrl(QUrl(self.app.vnc[gid])))
            pause = self._button("Pausing..." if gid in self.app.stopping else "Pause", self.pause, True)
            pause.setEnabled(gid not in self.app.stopping)
            self.first = pause if pause.isEnabled() else None
            self._button("Cancel local install", self.cancel_local, danger=True)
            self._button("Cancel server install", self.cancel_server, danger=True)
            return
        if rec and rec.state in ("installed", "awaiting_executable") and not installdirs.present(rec):
            self.status.setText(f"Not available: {rec.install_dir} is not connected")
            self.bar.setRange(0, 1)
            self.bar.setValue(1)
            self.first = self._button("Check again", self._check_again, True)
            self._button("Options", lambda: self.show_options(rec))
        elif rec and rec.state == "installed":
            self.status.setText(
                self._external_status_text(LAUNCHERS[rec.external_launcher], (rec.external_port or {}).get("port_name")) if rec.external_launcher in LAUNCHERS
                else "Installed by an external launcher" if rec.external_id
                else "Added from outside MOG: its saves are synced" if rec.imported
                else "Installed" + self._copies_note(rec)
            )
            self.bar.setRange(0, 1)
            self.bar.setValue(1)
            if rec.imported and not rec.executable:  # only its saves are kept until a launcher is added
                self.first = self._button("Add a launcher...", lambda: self.choose_executable(rec), True)
            else:
                self.first = self._button("Play", self.play, True)
                self.play_ring = SpinRing(self.first)
                if self._starting:  # the buttons were made again while the game is on its way
                    self.first.setText("Starting...")
            self._button("Options", lambda: self.show_options(rec))
            if not rec.imported and not self.game.get("gone"):
                self._button("Addons", lambda: self.win.push(AddonsPage(self.win, self.game, rec)))
        elif rec and rec.state == "awaiting_executable":
            self.status.setText("Awaiting executable info")
            self.first = self._button("Choose executable", lambda: self.choose_executable(rec), True)
            self._button("Options", lambda: self.show_options(rec))
        elif not rec and external.is_virtual(gid):
            launcher = LAUNCHERS.get(self.game.get("external"))
            self.status.setText(self._external_status_text(launcher, self.game.get("fs_name")) if launcher else "Installed by an external launcher")
            self.bar.setRange(0, 1)
            self.bar.setValue(1)
            self.first = self._button("Play", self.play_external, True)
            self.play_ring = SpinRing(self.first)
            if self._starting:
                self.first.setText("Starting...")
        elif not rec and has_no_files(self.game):
            self.status.setText("No installation files on the server")  # nothing to install from: no Install button
            self.bar.setRange(0, 1)
            self.bar.setValue(0)
            # Still an entry to act on: a game added from this computer whose adding was left half way ends up here.
            self.first = self._button("Options", lambda: self.show_options(None), True)
        else:
            self.status.setText("Partially downloaded, can resume" if rec else "Not installed")
            self.bar.setRange(0, 1)
            self.bar.setValue(0)
            self.first = self._button("Resume" if rec else "Install", self.install, True)
            self._button("Options", lambda: self.show_options(rec))
        if self.game.get("gone"):
            self.status.setText("Not on the server (the cloud): it stays here until you remove it")
        if self.app.mods.get(gid):
            self._button("Mods", self.open_mods)

    def install(self) -> None:
        if has_no_files(self.game) and self.game["id"] not in load_library():
            self.win.message(f"{self.game['name']} has no installation files on the server.", "info")
            return
        if self.game.get("installed"):
            # The server holds the finished install: it is only streamed, so there is no installer to choose or archive to ask about.
            self.win.install_game(self.game, None, self._installing)
            return
        group = self._group()
        local = load_library()
        fresh = group is not None and not any(m["id"] in local for m in group.members)
        if group is not None and len([v for v in group.versions if not has_no_files(v)]) > 1 and fresh:
            self._choose_version(group)
            return
        if self.game["id"] not in local:
            self._install_or_order()
            return
        self.win.install_game(self.game, None, self._installing)

    def _choose_version(self, group: Group) -> None:
        """A title with several versions asks which one only; which installer to run is the server's to decide (and the
        installer list opens only when it cannot, or when there are several to put in order)."""
        libraries = self.win.library.libraries
        current = self.game["id"]
        versions = sorted((v for v in group.versions if not has_no_files(v)), key=lambda v: v["id"] != current)  # the page's own first
        options = [(version_label(v, libraries), v) for v in versions]

        def chosen(version: dict | None) -> None:
            if version is None:
                return
            self.switch_version(version)
            self._install_or_order()

        self.win.choose("Choose a version", "This title has more than one version. Which one do you want to install?", options, chosen)

    def _install_or_order(self) -> None:
        """A new game with more than one installer to choose from (patches next to the installer, installers inside a
        disc) opens the installer picker by itself, with the server's remembered order ticked. A game with one installer
        starts at once, and a lookup that fails never gets in the way: the install starts as usual."""
        gid = self.game["id"]
        app = self.win.app
        group = self._group()
        if self.game.get("installed"):  # a finished install on the server has no installer left to choose
            self._start_plain()
            return

        def work() -> None:
            client = app.client()
            data = client.candidates(gid)
            found = data.get("candidates", [])
            # The installers of a disc are in it: look inside, so they count as choices too.
            inside = {}
            for source in addons.sources(found):
                try:
                    inside[source["path"]] = client.candidates(gid, source["path"]).get("candidates", [])
                except Exception:  # noqa: BLE001 - a disc that cannot be read is left as it is
                    continue
            if group is None or len(addons.chainable(addons.with_inside(found, inside))) < 2:
                app.bridge.call.emit(self._start_plain)
            else:
                saved = data.get("order") or []
                app.bridge.call.emit(lambda: self.win.push(InstallerPickerPage(self.win, self, group, saved=saved)))

        app.run_bg(work, on_error=lambda _m: app.bridge.call.emit(self._start_plain))

    def _start_plain(self) -> None:
        self.win.install_game(self.game, None, self._installing)

    def _installing(self) -> None:
        self.rebuild()
        if self.first:
            self.first.setFocus()

    def pause(self) -> None:
        self.app.pause_install(self.game["id"])
        self.rebuild()

    def cancel_local(self) -> None:
        self.win.ask(
            "Stop downloading and delete the files downloaded so far? The install keeps running on the server.",
            lambda: self.app.cancel_local_install(self.game["id"]),
            danger=True,
            game=self.game["id"],
        )

    def cancel_server(self) -> None:
        self.win.ask(
            "Stop the installer on the server? What was already downloaded here is kept for a later resume.",
            lambda: self.app.cancel_server_install(self.game["id"]),
            danger=True,
            game=self.game["id"],
        )

    def show_repair(self) -> None:
        """The install's bar is the repair's while the files are checked: it fills as the files are looked at (it only moves
        back and forth until the first figure, when the server is still making the install again)."""
        percent = self.win.library.repairs.get(self.game["id"])
        if not percent:
            self.bar.setRange(0, 0)
            return
        self.bar.setRange(0, 100)
        self.bar.setValue(percent)
        self.bar.setFormat("%p%")
        self.status.setText(f"Repairing... checking the files, {percent}%")

    def update_transfer(self) -> None:
        """While this game's saves are being downloaded or uploaded: a pie on the cover (how far a download is) and a ring
        turning round Play."""
        groups = self.app.group_of
        mine = groups.get(self.game["id"])
        kind, percent = None, None
        for gid, job in self.win.saves.restoring.items():
            if groups.get(gid) is mine:
                kind, percent = "download", 100 if job.applying else job.percent
        if kind is None:
            for gid in self.win.saves.uploading | self.win.library.syncing:
                if groups.get(gid) is mine:
                    kind = "upload"
        if kind is None:
            if hasattr(self, "_pie"):
                self._pie.clear()
        else:
            if not hasattr(self, "_pie"):
                self._pie = TransferPie(self.header)
            self._pie.show_transfer(self.cover, kind, percent)
        ring = getattr(self, "play_ring", None)
        if ring is not None:
            try:
                ring.set_active(kind is not None or self._starting or self.game["id"] in self.app.jobs)
            except RuntimeError:  # the button it sat on was rebuilt and is gone
                self.play_ring = None

    def pulse(self) -> None:
        """A task was queued for this game: the cover flashes and a ring spreads out from it."""
        if not hasattr(self, "_ring"):
            self._ring = RingPulse(self.header)
        self._ring.fire(self.cover)

    @staticmethod
    def _copies_note(rec: InstalledGame) -> str:
        return f" ({len(rec.copies) + 1} copies)" if rec.copies else ""

    def play(self) -> None:
        if self._starting:
            return
        rec = load_library()[self.game["id"]]
        if rec.copies:  # the game was copied: which one starts is asked every time
            self.win.pick_copy(rec, "Which copy do you want to play?", lambda folder: self._play_copy(rec, folder))
            return
        self._launch(rec)

    @staticmethod
    def _external_status_text(launcher, port: str | None) -> str:
        """"Installed by Recomp Launcher: TotK Recomp": which port it is, since the game is shown under its own name."""
        return f"{launcher.status_text}: {port}" if port else launcher.status_text

    def play_external(self) -> None:
        """The first start of a game of an external launcher from here: it gets its entry on the server (what its saves and playing time
        hang off; a port is its own entry, a version of the original game's title), a record that leaves the launcher's folder alone,
        and the shortcuts; then it starts like any other game."""
        if self._starting:
            return
        wanted = (self.game.get("external"), self.game.get("external_id"))
        game = next((g for g in self.app.external_games if (g.launcher, g.id) == wanted), None)
        if game is None or not game.present or game.executable is None:
            name = LAUNCHERS[wanted[0]].name if wanted[0] in LAUNCHERS else "its launcher"
            self.win.message(f"{self.game['name']} is not where {name} put it: open {name} to repair it.", "error")
            return
        self._set_starting(True)
        settings = self.app.settings

        def work() -> None:
            entry = manager.register_external_game(self.app.client(), game)
            users = selfsteam.accounts(settings) if settings.steam_decided else []
            rec = manager.adopt_external_game(game, entry, users, settings.launcher)
            manager.send_external_whitelist(self.app.client(), [game])  # its save places, for the server and the other computers
            self.app.bridge.call.emit(lambda: self._external_ready(rec, entry))

        def failed(message: str) -> None:
            self._set_starting(False)
            self.win.message(f"Could not add {game.name}: {message} MOG Server is needed the first time a game of {LAUNCHERS[game.launcher].name} is started from here.", "error")

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.call.emit(lambda: failed(m)))  # the error comes from the worker

    def _external_ready(self, rec: InstalledGame, entry: dict) -> None:
        old = self.game["id"]
        if all(g["id"] != entry["id"] for g in self.app.server_games):
            self.app.server_games = [*self.app.server_games, entry]  # the server's next list has it; until then this does
        self.app.set_games(self.app.server_games)  # the stand-in goes, the record's entry takes its place
        self.win.game_pages.pop(old, None)
        self.win.back()
        self.win.library.populate(self.win.search.text().lower())
        self.win.show_game(rec.game_id)
        page = self.win.game_pages.get(rec.game_id)
        if page is not None:
            page._launch(rec)

    def _play_copy(self, rec: InstalledGame, folder: str) -> None:
        self._set_starting(True)

        def work() -> None:
            manager.use_copy(rec, folder, self.app.settings.launcher)  # the entries and the Steam shortcut follow the choice
            self.app.bridge.call.emit(lambda: self._launch(load_library()[rec.game_id], starting=True))

        self.app.run_bg(work, on_error=lambda m: (self._set_starting(False), self.win.message(f"Could not switch to that copy: {m}", "error")))

    def _launch(self, rec: InstalledGame, starting: bool = False) -> None:
        if not starting:
            self._set_starting(True)

        def go() -> None:
            self._set_starting(False)
            self._play(rec)

        self.offer_web_game(rec, lambda: self.pull_launch_settings(rec, go))

    def offer_web_game(self, rec: InstalledGame, then) -> None:
        """Before a game starts for the first time: when it runs in the browser (see webgame.py), say so and ask whether MOG should keep
        its progress. Asked once; Options > Browser game... is the way back to it."""
        if sys.platform == "win32" or rec.web_origin or rec.web_asked or rec.external_id:
            then()
            return

        def work() -> None:
            found = webgame.detect(Path(rec.install_dir))
            self.app.bridge.call.emit(lambda: self._web_game_found(rec, found, then))

        self.app.run_bg(work, on_error=lambda _m: self.app.bridge.call.emit(then))

    def _web_game_found(self, rec: InstalledGame, found: "webgame.WebGame | None", then) -> None:
        if found is None:
            manager._update(rec, web_asked=True)  # nothing to ask about; Options > Browser game... looks again
            then()
            return
        if webgame.find_browser(webgame.profile_dir(rec), rec.web_browser) is None:
            then()  # no Chromium browser to open it in: the game opens its own, and the question waits for one
            return
        answered = [False]

        def yes() -> None:
            answered[0] = True
            manager.enable_web_game(rec, found, self.app.settings.launcher)
            self.win.message(f"{rec.name} will open in a browser of MOG's own, and its progress is backed up with its saves.", "info")
            then()

        def cancelled() -> None:  # No, Esc and B: the game starts as it always did, and the question is not asked again
            if not answered[0]:
                manager._update(rec, web_asked=True)
                then()

        self.win.ask(
            f"{rec.name} looks like a game that runs in your browser ({found.origin}), where its progress is kept. Open it in a "
            "browser of MOG's own, so that its progress is backed up with its saves and follows you between devices? Progress "
            "already made in your own browser is not moved there.",
            yes, yes_default=True, game=rec.game_id, on_cancel=cancelled,
        )

    def web_game_options(self, rec: InstalledGame) -> None:
        """Options > Browser game...: turn it off for a game that uses it, or look for it (and ask) in one that does not."""
        if rec.web_origin:
            self.win.ask(
                f"{rec.name} opens {rec.web_origin} in a browser of MOG's own. Go back to the game opening its own browser? "
                "What was backed up stays on the server.",
                lambda: (manager.disable_web_game(rec, preference=self.app.settings.launcher), self.win.message(f"{rec.name} opens its own browser again.", "info")),
                game=rec.game_id,
            )
            return

        def work() -> None:
            found = webgame.detect(Path(rec.install_dir))
            self.app.bridge.call.emit(lambda: self._web_game_option_found(rec, found))

        self.app.run_bg(work, on_error=lambda m: self.win.message(f"Could not look: {m}", "error"))

    def _web_game_option_found(self, rec: InstalledGame, found: "webgame.WebGame | None") -> None:
        if found is None:
            self.win.message(
                f"{rec.name} does not look like a browser game: MOG needs a launcher that serves it at a fixed address on this computer "
                "(http://127.0.0.1:port) and takes an option such as --no-browser.", "warning",
            )
        elif webgame.find_browser(webgame.profile_dir(rec), rec.web_browser) is None:
            self.win.message("No Chromium-based browser (Chrome, Chromium, Brave, Edge) was found to open it in.", "warning")
        else:
            self.win.ask(
                f"Open {rec.name} ({found.origin}) in a browser of MOG's own and back its progress up with its saves?",
                lambda: (manager.enable_web_game(rec, found, self.app.settings.launcher), self.win.message(f"{rec.name} will open in a browser of MOG's own.", "info")),
                yes_default=True, game=rec.game_id,
            )

    def _start_note(self, text: str, percent: int | None = None) -> None:
        """What the wait of "Starting..." is doing (downloading a Proton build, installing a verb, applying settings), under the
        cover in place of "Installed", with the bar following a download and running back and forth for the rest."""
        if not self._starting:
            return
        try:
            self.status.setText(text)
            self.bar.setRange(0, 100 if percent is not None else 0)
            if percent is not None:
                self.bar.setValue(percent)
        except RuntimeError:  # the page is gone
            pass

    def _set_starting(self, starting: bool) -> None:
        """Pressing Play answers at once: the ring turns round the button, which says "Starting...", for as long as the
        launch settings are taken from the server (the wait that otherwise shows nothing). After it come the questions of
        the save sync, or the "Playing" message."""
        self._starting = starting
        try:
            if not starting:  # what was said under the cover goes back to what it is
                self.status.setText("Installed")
                self.bar.setRange(0, 1)
                self.bar.setValue(1)
            if self.first is not None and self.first.text() in ("Play", "Starting..."):
                self.first.setText("Starting..." if starting else "Play")
        except RuntimeError:  # the button was rebuilt and is gone
            return
        self.update_transfer()

    def _play(self, rec: InstalledGame) -> None:
        if self.win.saves.wait_for_restore(rec, lambda: self.start(rec)):
            return  # its saves are still coming: the user was told, and can cancel that and play anyway
        self.win.saves.before_launch(rec, lambda: self.start(rec))

    def pull_launch_settings(self, rec: InstalledGame, then) -> None:
        """Take the Proton build and winecfg settings the server keeps for the game before it starts; the game starts
        whatever happens to that."""
        if sys.platform == "win32" or rec.native:  # no Proton build or prefix to bring along; the arguments are kept by `App.sync_launch_args`
            then()
            return

        def say(text: str) -> None:
            self.app.bridge.note.emit(text)
            self.app.bridge.call.emit(lambda: self._start_note(text))

        last = [-1]

        def progress(done: int, total: int) -> None:
            percent = done * 100 // total if total else 0
            if percent != last[0]:  # one update per percent, not per chunk
                last[0] = percent
                self.app.bridge.call.emit(lambda: self._start_note(f"Downloading {rec.proton}: {percent}%", percent))

        def work() -> None:
            went_wrong = False
            try:
                launchsettings.pull(self.app.client(), rec, self.app.settings.launcher, say, progress)
            except Exception as e:  # noqa: BLE001 - an unreachable server or a refused import never stops a game from starting
                went_wrong = True
                logstore.warning(f"Could not take the launch settings of {rec.name} from the server: {e}")
                self.app.bridge.message.emit("warning", f"Could not take the launch settings from the server: {e}")
            for problem in selection_problems(rec, self.app.settings.launcher):  # what was set elsewhere and is not here
                went_wrong = True
                self.app.bridge.message.emit("warning", problem)
            if went_wrong:  # the game is about to start without them: the log says why, from a device out of reach too
                logsend.send_for_game(self.app.client(), self.app.settings, rec.game_id)
            self.app.bridge.call.emit(then)

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.call.emit(then))

    def start(self, rec: InstalledGame) -> None:
        try:
            proc = launch(rec, self.app.settings.launcher)
        except (RuntimeError, OSError) as e:
            self.win.message(str(e), "error")
            return
        self.win.notify(f"Starting {rec.name}...")
        self.win.sounds.play(PLAY)
        self.win.begin_play(rec, proc)

    def show_options(self, rec: InstalledGame | None) -> None:
        self.win.push(OptionsPage(self.win, self, rec or load_library().get(self.game["id"])))  # the page may be older than the record

    def set_save_sync(self, rec: InstalledGame, wanted: bool) -> None:
        manager._update(rec, save_sync=None if wanted == self.app.settings.sync_saves else wanted)
        self.win.message(f"Save sync for {rec.name} is {'on' if wanted else 'off'}", "info")

    def refresh_metadata(self, rec: InstalledGame) -> None:
        """Fetch the game's metadata and artwork from the server again and rebuild its icons, entries and
        Steam shortcut from them (the shortcut is edited, not recreated)."""

        def work() -> None:
            game, _changed = manager.refresh_metadata(rec, self.app.client(), self.app.settings.launcher)
            self.app.games[rec.game_id] = game
            self.app.bridge.message.emit(*steam_outcome(rec, f"Metadata of {rec.name} refreshed"))
            self.app.bridge.call.emit(self.app.refresh)

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(f"Could not refresh: {m}"))

    def repair(self, rec: InstalledGame) -> None:
        """Check every file the server installed against its hash, as a task in the sidebar, and fetch again the ones that
        differ or are missing. The check is made against the install cache on the server: when that is gone, you are asked
        whether to have the server make it again first (it runs the installer again), and the check follows."""
        gid = rec.game_id
        library = self.win.library
        if gid in library.repairs:
            self.win.message(f"The files of {rec.name} are already being checked", "info")
            return
        if gid in self.app.jobs:
            self.win.message(f"{rec.name} is busy; try again when it is done", "info")
            return

        def listed(percent: int | None) -> None:
            # The game's page shows it as a job: Repairing... in place of Play, and the bar following the check.
            if percent is None:
                library.repairs.pop(gid, None)
                if self.app.jobs.get(gid) == "repair":
                    self.app.jobs.pop(gid)
            else:
                library.repairs[gid] = percent
                self.app.jobs.setdefault(gid, "repair")
            self.win.refresh_tasks()
            if self.app.jobs.get(gid) == "repair":
                if self._built and self._buttons_key() != self._shown_key:
                    self.rebuild()  # Play gives way to Repairing...
                else:
                    self.show_repair()
            elif percent is None:
                self.rebuild()  # and comes back

        def check(regenerate: bool) -> None:
            last = [-1]

            def progress(done: int, total: int) -> None:
                percent = done * 100 // total if total else 100
                if percent != last[0]:  # one update per percent, not per file
                    last[0] = percent
                    self.app.bridge.call.emit(lambda: listed(percent))

            def work() -> None:
                self.app.bridge.call.emit(lambda: listed(0))
                try:
                    if regenerate:
                        self.app.bridge.message.emit(
                            "info",
                            f"The server is making the install of {rec.name} again, which can take a while. "
                            "The files are checked when it is done.",
                        )
                        if not manager.regenerate_cache(rec, self.app.client(), threading.Event(), logstore.info):
                            return
                    result = manager.repair(rec, self.app.client(), threading.Event(), logstore.info, progress)
                finally:
                    self.app.bridge.call.emit(lambda: listed(None))
                if result.failed:
                    text = f"{len(result.failed)} file(s) of {rec.name} could not be repaired, see the Logs tab"
                    self.app.bridge.message.emit("error", text)
                elif result.repaired:
                    kept = f", {len(result.kept)} save(s) left as they are" if result.kept else ""
                    self.app.bridge.message.emit("info", f"{rec.name}: {result.repaired} file(s) repaired{kept}")
                elif result.kept:
                    self.app.bridge.message.emit("info", f"{rec.name}: nothing to repair, {len(result.kept)} save(s) left as they are")
                else:
                    self.app.bridge.message.emit("info", f"All {result.checked} files of {rec.name} are as the server has them")

            self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(f"Could not check the files: {m}"))

        def go() -> None:
            def look() -> None:
                try:
                    held = manager.holds_install(self.app.client(), gid)
                except RuntimeError:
                    held = True  # the check itself will say what is wrong
                self.app.bridge.call.emit(lambda: check(False) if held else regenerate())

            self.app.run_bg(look, on_error=lambda m: self.app.bridge.error.emit(f"Could not check the files: {m}"))

        def regenerate() -> None:
            self.win.ask(
                f"The server no longer holds the install of {rec.name} (its install cache), so there is nothing to check the "
                "files against. Have the server make it again, then check the files? It runs the installer again, which can "
                "take a while and uses room on the server until its cache is deleted. Nothing is changed here until it is done.",
                lambda: check(True),
                game=rec.game_id,
            )

        self.win.ask(
            f"Check every file of {rec.name} against the server's copy? Files that differ or are missing are downloaded again "
            "(a file you changed yourself is replaced). If the server's install cache is gone, you are asked whether to make "
            "it again first.",
            go,
            game=rec.game_id,
        )

    def delete_server_cache(self) -> None:
        gid = self.game["id"]

        def go() -> None:
            def work():
                gone = self.app.client().clear_cache(gid)
                self.app.bridge.message.emit(
                    "info",
                    "The install cache on the server was deleted" if gone else "There was no install cache on the server",
                )

            self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(f"Could not delete the server cache: {m}"))

        self.win.ask(
            "Delete this game's install cache on the server? The copy on this device is not touched.",
            go,
            danger=True,
            game=self.game["id"],
        )

    def _keep_on_server(self, rec: InstalledGame, changes: dict, what: str) -> None:
        """Ask whether `changes` hold for all of the game's devices or this one, and keep them on the server."""

        def chosen(answer) -> None:
            def work() -> None:
                kept = launchsettings.push(self.app.client(), rec, changes, everywhere=answer == "all")
                where = "all devices" if answer == "all" else "this device"
                if kept:
                    self.app.bridge.message.emit("info", f"{what} for {rec.name} kept on the server for {where}")
                elif connectivity.is_offline():
                    self.app.bridge.message.emit("info", f"{what} for {rec.name} kept here: it is sent to the server once it is reachable")
                else:
                    self.app.bridge.message.emit(
                        "warning", f"{what} for {rec.name} could not reach the server: it is kept here and sent as soon as the server takes it"
                    )

            self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(m))

        self.win.choose(
            "Which devices?",
            f"Use this on every device that plays {rec.name}, or only on this one? Another device takes it the next time you play there.",
            [("All devices", "all"), ("Only this device", "device")],
            chosen,
            game=rec.game_id,
        )

    def choose_engine(self, rec: InstalledGame) -> None:
        """Pick the launch engine and one of the versions it can run, then apply both."""

        def done(engine: str, version: str) -> None:
            def work() -> None:
                preference = self.app.settings.launcher
                try:
                    if engine != rec.launcher:
                        manager.set_launcher(rec, engine, preference)
                    kind = detect_launcher(effective_launcher(rec, preference))
                    proton_changed = kind in ("faugus", "umu", "proton") and (version or None) != rec.proton
                    if proton_changed:
                        manager.set_proton(rec, version or None, preference)
                    elif kind == "wine" and (version or None) != rec.wine:
                        manager.set_wine(rec, version or None, preference)
                except (RuntimeError, OSError) as e:
                    self.app.bridge.error.emit(str(e))
                    return
                if launchsettings.needs_download(rec, preference) and not connectivity.internet_ok():
                    self.app.bridge.message.emit(
                        "warning", f"There is no internet connection: {rec.proton} is fetched the next time you play with one"
                    )
                elif launchsettings.needs_download(rec, preference):
                    self.app.jobs[rec.game_id] = "proton"
                    self.app.bridge.call.emit(self.rebuild)
                    try:
                        launchsettings.ensure_build(rec, preference, lambda m: self.app.bridge.note.emit(m))
                    except RuntimeError as e:
                        self.app.bridge.error.emit(f"Could not fetch {rec.proton}: {e}")
                    finally:
                        self.app.jobs.pop(rec.game_id, None)
                what = launcher_label(engine) if engine != "auto" else "the default engine"
                self.app.bridge.message.emit(*steam_outcome(rec, f"{rec.name} now launches through {what}" + (f", {version}" if version else "")))
                for problem in selection_problems(rec, preference):
                    self.app.bridge.message.emit("warning", problem)
                self.app.bridge.finished.emit(rec.game_id, "")
                if proton_changed:
                    self.app.bridge.call.emit(lambda: self._keep_on_server(rec, {"proton": rec.proton}, "The Proton version"))

            self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(m))

        def show() -> None:
            releases = protonge.available(data_dir() / "proton-ge.json", proton_fetch)
            self.app.bridge.call.emit(
                lambda: self.win.push(
                    EnginePage(self.win, rec, done, releases, on_all=lambda page: self.win.choose_proton_build(page.add_version))
                )
            )

        self.app.run_bg(show, on_error=lambda m: self.app.bridge.error.emit(m))

    def open_winetricks(self, rec: InstalledGame) -> None:
        """The winetricks page, with what the server keeps for the game on it: that is read first, so what was set on the
        server's web page or on another device shows here before it has been applied (it is applied when the game starts, or
        when Done is pressed). When the server cannot be reached the page shows what the prefix has."""
        fresh_record(rec)

        def look() -> None:
            rows: dict[str, list[str]] = {"shared": [], "device": []}
            answer = None
            try:
                client = self.app.client()
                answer = client.launch_settings(rec.game_id, launchsettings.device_id(client))
                for row in rows:
                    rows[row] = winetricks.clean(((answer or {}).get(row) or {}).get("winetricks"))
            except Exception as e:  # noqa: BLE001 - no server: the page shows the prefix's own
                logstore.info(f"Could not read the winetricks the server keeps for {rec.name}: {e}")
            reg = launchsettings.winecfg_to_keep(rec.game_id, answer)
            self.app.bridge.call.emit(lambda: self._show_winetricks(rec, rows, reg))

        self.app.run_bg(look, on_error=lambda _m: self.app.bridge.call.emit(lambda: self._show_winetricks(rec, {}, None)))

    def _show_winetricks(self, rec: InstalledGame, rows: dict[str, list[str]], winecfg_reg: str | None) -> None:
        """A list of the usual winetricks verbs and settings (`vd=1280x1024`). Ticked are the ones the game should have: those
        in the prefix and those the server keeps for it (marked, until they are applied); the newly ticked are applied to the
        prefix, and what the prefix has is kept on the server, so a reinstall or another device gets it too. A setting has one
        value: ticking another value of it takes the tick off the first, and a value of your own is added with Add settings.
        What is unticked is taken out: a setting from the registry, a verb by making the prefix again (winetricks cannot
        uninstall), and both from the server's lists."""
        applied = winetricks.clean(rec.winetricks)  # an entry that is none (`vcrun2015=true`) is dropped
        wanted = winetricks.clean([*rows.get("shared", []), *rows.get("device", [])])
        should = winetricks.normalize([*applied, *wanted])  # one value for a name: the server's replaces the prefix's
        later = " (on the server, not applied yet)"

        def entry(label: str, value: str) -> tuple[str, str, bool]:
            return (label + (later if value in should and value not in applied else ""), value, value in should)

        items = [entry(f"{verb}: {text}", verb) for verb, text in winetricks.CATALOG]
        known = {verb for verb, _text in winetricks.CATALOG}
        for name, text, values in winetricks.SETTINGS:
            for value in values:
                items.append(entry(f"{name}={value}: {text}", f"{name}={value}"))
                known.add(f"{name}={value}")
        items += [
            (f"{verb} ({'set elsewhere' if verb in applied else 'from the server, not applied yet'})", verb, True)
            for verb in should
            if verb not in known
        ]

        def add_settings(page: ChecklistPage) -> None:
            def added(entries: list[str]) -> None:
                for entry in entries:
                    page.add_entry(f"{entry} (added)", entry)

            self.win.push(SettingPage(self.win, added))

        def done(picked: list[str]) -> None:
            keep = winetricks.resolve(picked, applied)
            todo = winetricks.missing(keep, applied)
            gone = winetricks.removed(keep, applied)
            reset = [v for v in gone if winetricks.registry_reset(v) is not None]
            rebuild = [v for v in gone if v not in reset]
            # The server's rows without what was unticked: each row that had it, or the union would bring it back.
            server = {row: [v for v in verbs if v not in winetricks.removed(keep, verbs)] for row, verbs in rows.items()}
            server = {row: verbs for row, verbs in server.items() if verbs != rows[row]}
            if not (todo or gone or server):
                self.win.message("Nothing changed: what is ticked is already in the prefix", "info")
                return
            if rec.game_id in self.app.jobs:
                self.win.message(f"{rec.name} is busy; try again when it is done", "info")
                return
            if not rebuild:
                self._change_winetricks(rec, "winetricks", todo, reset, server, lambda: self._apply_winetricks(rec, todo, reset))
                return
            if watcher.running_pids(Path(rec.install_dir)):
                self.win.message(f"{rec.name} is running: close it, then untick again", "warning")
                return
            self.win.ask(
                f"winetricks cannot uninstall {', '.join(rebuild)}. The prefix of {rec.name} will be deleted and made again with "
                "only what is ticked. Your files under drive_c/users (where most saves are) are copied into the new one, but "
                "settings the game keeps in the Wine registry are lost. Rebuild the prefix?",
                lambda: self._rebuild_after_backup(
                    rec, lambda: self._change_winetricks(
                        rec, "rebuild", todo, gone, server,
                        lambda: launchsettings.rebuild_prefix(rec, self.app.settings.launcher, keep, winecfg_reg, logstore.info),
                    )
                ),
                danger=True,
                game=rec.game_id,
            )

        self.win.checklist(
            "Winetricks",
            "Tick what the game needs. Ticked ones are in this prefix or kept for the game on the server; the ones not in the "
            "prefix yet are installed when you press Done (it can take a while, and some need the internet). Unticked ones are "
            "taken out: a verb only by making the prefix again. A setting such as vd=1280x1024 has one value: ticking another "
            "takes the tick off the first.",
            items,
            done,
            exclusive=winetricks.key_of,
            extra=("Add settings...", add_settings),
            search=True,
        )

    def _apply_winetricks(self, rec: InstalledGame, todo: list[str], reset: list[str]) -> None:
        preference = self.app.settings.launcher
        launchsettings.run_winetricks(rec, preference, todo)
        launchsettings.reset_settings(rec, preference, reset)

    def _change_winetricks(
        self, rec: InstalledGame, job: str, todo: list[str], taken: list[str], server: dict[str, list[str]], change
    ) -> None:
        """Run `change` (it changes the prefix: `todo` in, `taken` out) as the game's job, then send the server's rows that
        lost an entry once it is out of the prefix, and ask where what was added holds."""
        if rec.game_id in self.app.jobs:
            self.win.message(f"{rec.name} is busy; try again when it is done", "info")
            return
        self.app.jobs[rec.game_id] = job
        self.rebuild()
        if job == "rebuild":
            self.win.message(f"Rebuilding the prefix of {rec.name}. This can take a while.", "info")
        elif todo:
            self.win.message(f"Installing {', '.join(todo)} with winetricks. This can take a while.", "info")

        def work() -> None:
            try:
                change()
                ok = True
            except (RuntimeError, OSError) as e:
                self.app.bridge.error.emit(f"{'Rebuilding the prefix' if job == 'rebuild' else 'winetricks'}: {e}")
                ok = False
            finally:
                self.app.jobs.pop(rec.game_id, None)
                self.app.bridge.finished.emit(rec.game_id, "")
            if job == "rebuild" and ok:
                self.app.bridge.message.emit("info", f"The prefix of {rec.name} was made again with only what is ticked")
            elif ok and (todo or taken):
                done = [f"{', '.join(todo)} installed into" if todo else "", f"{', '.join(taken)} taken out of" if taken else ""]
                self.app.bridge.message.emit("info", f"{' and '.join(d for d in done if d)} the prefix of {rec.name}")
            if not ok and any(v in rec.winetricks for v in taken):
                return  # still in the prefix, so the server keeps it (a rebuild that failed after the swap did take it out)
            for row, verbs in server.items():  # it must go where it was, so nothing is asked
                launchsettings.queue(rec.game_id, {"winetricks": verbs}, everywhere=row == "shared")
            if server:
                try:
                    launchsettings.flush(self.app.client(), rec.game_id)
                except Exception as e:  # noqa: BLE001 - it waits in the outbox and is sent at the next look
                    logstore.info(f"The winetricks of {rec.name} wait to be sent to the server: {e}")
            if ok and todo:
                self.app.bridge.call.emit(lambda: self._keep_on_server(rec, {"winetricks": list(rec.winetricks)}, "The winetricks verbs"))

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(f"winetricks: {m}"))

    def _rebuild_after_backup(self, rec: InstalledGame, then) -> None:
        """Back the game's saves up before its prefix is deleted, when its save sync is on, then `then()`. When they cannot be
        backed up, whether to go on is asked."""
        if not sync_enabled(rec, self.app.settings):
            then()
            return

        def anyway(reason: str | None) -> None:
            self.win.ask(
                f"The saves of {rec.name} could not be backed up first ({reason or 'save sync is not ready'}). Rebuild the prefix "
                "anyway? Your files under drive_c/users are still copied into the new one.",
                then,
                danger=True,
                game=rec.game_id,
            )

        def backup(ctx: sync.Context) -> None:
            try:
                status = sync.backup(ctx, sync.MANUAL, force=True).status
            except Exception as e:  # noqa: BLE001 - asked about
                status = str(e)
            if status in ("uploaded", "unchanged", "nothing", "duplicate"):
                self.app.bridge.call.emit(then)
            else:
                self.app.bridge.call.emit(lambda: anyway(status))

        self.win.saves.with_context(rec, backup, anyway, ask=True)

    def nuke_settings(self, rec: InstalledGame) -> None:
        """Take away everything the game has set beyond its files and saves, here and on the server, after a list of all of
        it and a question (see `launchsettings.clear_custom`)."""
        fresh_record(rec)
        if rec.game_id in self.app.jobs:
            self.win.message(f"{rec.name} is busy; try again when it is done", "info")
            return

        def look() -> None:
            answer = None
            try:
                client = self.app.client()
                answer = client.launch_settings(rec.game_id, launchsettings.device_id(client))
            except Exception as e:  # noqa: BLE001 - what is here is listed, and the server is cleared when it can be
                logstore.info(f"Could not read the launch settings the server keeps for {rec.name}: {e}")
            self.app.bridge.call.emit(lambda: self._confirm_nuke(rec, answer))

        self.app.run_bg(look, on_error=lambda _m: self.app.bridge.call.emit(lambda: self._confirm_nuke(rec, None)))

    def _confirm_nuke(self, rec: InstalledGame, answer: dict | None) -> None:
        lines = launchsettings.custom_settings(rec, answer)
        rows = [row for row in ("shared", "device") if any(v is not None for k, v in ((answer or {}).get(row) or {}).items() if k in launchsettings.CLEARED)]
        rebuild = not rec.native and sys.platform != "win32" and launchsettings.prefix_of(rec).exists()
        if not lines and not rows and not rebuild:
            self.win.message(f"{rec.name} has no custom settings", "info")
            return
        if watcher.running_pids(Path(rec.install_dir)):
            self.win.message(f"{rec.name} is running: close it, then try again", "warning")
            return
        text = ([f"You have set for {rec.name}:"] + [f"- {line}" for line in lines]) if lines else [f"{rec.name} has no settings of its own."]
        if rebuild:
            text.append(
                "The prefix is deleted and made again, empty: whatever was installed or changed in it goes too. Your files "
                "under drive_c/users (where most saves are) are copied into the new one."
            )
        if "shared" in rows:
            text.append("The settings are cleared on the server too, also those for all devices: your other devices lose them as well.")
        elif rows:
            text.append("The settings this device keeps on the server are cleared too.")
        text.append("Continue?")

        def nuke() -> None:
            if rec.game_id in self.app.jobs:
                self.win.message(f"{rec.name} is busy; try again when it is done", "info")
                return
            self.app.jobs[rec.game_id] = "nuke"
            self.rebuild()

            def work() -> None:
                try:
                    launchsettings.clear_custom(rec, self.app.settings.launcher, rows, logstore.info)
                    ok = True
                except (RuntimeError, OSError) as e:
                    self.app.bridge.error.emit(f"Clearing the custom settings of {rec.name}: {e}")
                    ok = False
                finally:
                    self.app.jobs.pop(rec.game_id, None)
                    self.app.bridge.finished.emit(rec.game_id, "")
                if rows:
                    try:
                        launchsettings.flush(self.app.client(), rec.game_id)
                    except Exception as e:  # noqa: BLE001 - it waits in the outbox and is sent at the next look
                        logstore.info(f"Clearing the server's launch settings of {rec.name} waits for the server: {e}")
                if ok:
                    self.app.bridge.message.emit("info", f"The custom settings of {rec.name} were cleared")

            self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(m))

        self.win.ask("\n".join(text), lambda: self._rebuild_after_backup(rec, nuke) if rebuild else nuke(), danger=True, game=rec.game_id)

    def choose_language(self, rec: InstalledGame) -> None:
        """The game's system language: its locale and code pages in the prefix, and the LC_ALL and LANG it is started with
        (some games only show their own language, or show it readably, under the system's). Kept as a `locale=` entry beside
        the winetricks settings, so the server and the game's other devices have it too."""
        fresh_record(rec)

        def look() -> None:
            rows: dict[str, list[str]] = {"shared": [], "device": []}
            try:
                client = self.app.client()
                answer = client.launch_settings(rec.game_id, launchsettings.device_id(client))
                for row in rows:
                    rows[row] = winetricks.clean(((answer or {}).get(row) or {}).get("winetricks"))
            except Exception as e:  # noqa: BLE001 - no server: it is changed here, and sent when it can be
                logstore.info(f"Could not read the winetricks the server keeps for {rec.name}: {e}")
            self.app.bridge.call.emit(lambda: self._language_page(rec, rows))

        self.app.run_bg(look, on_error=lambda _m: self.app.bridge.call.emit(lambda: self._language_page(rec, {})))

    def _language_page(self, rec: InstalledGame, rows: dict[str, list[str]]) -> None:
        current = winetricks.locale_of(rec.winetricks)
        options = [("The launcher's own (the default)" + (" - now" if current is None else ""), "")]
        options += [(f"{name} ({code})" + (" - now" if code == current else ""), code) for code, name, *_rest in winetricks.LANGUAGES]
        self.win.choose(
            "System language",
            f"The language {rec.name} sees as the system's. Pick the one its text is in when it shows boxes or the wrong "
            "language. The prefix's locale and code pages are set, and the game is started with it.",
            options,
            lambda code: self._set_language(rec, code or None, rows),
            game=rec.game_id,
        )

    def _set_language(self, rec: InstalledGame, code: str | None, rows: dict[str, list[str]]) -> None:
        fresh_record(rec)
        old = next((e for e in rec.winetricks if winetricks.key_of(e) == "locale"), None)
        if (f"locale={code}" if code else None) == old:
            self.win.message(f"{rec.name} already has that system language", "info")
            return
        if rec.game_id in self.app.jobs:
            self.win.message(f"{rec.name} is busy; try again when it is done", "info")
            return
        # What the server keeps of it goes from its rows, so the other one does not bring an older language back.
        server = {row: [v for v in verbs if winetricks.key_of(v) != "locale"] for row, verbs in rows.items() if any(winetricks.key_of(v) == "locale" for v in verbs)}
        name = next((n for c, n, *_rest in winetricks.LANGUAGES if c == code), "the default")
        self.app.jobs[rec.game_id] = "winetricks"
        self.rebuild()

        def work() -> None:
            try:
                if code:
                    launchsettings.run_winetricks(rec, self.app.settings.launcher, [f"locale={code}"])
                elif old:
                    launchsettings.reset_settings(rec, self.app.settings.launcher, [old])
                ok = True
            except (RuntimeError, OSError) as e:
                self.app.bridge.error.emit(f"System language: {e}")
                ok = False
            finally:
                self.app.jobs.pop(rec.game_id, None)
                self.app.bridge.finished.emit(rec.game_id, "")
            if not ok:
                return
            self.app.bridge.message.emit("info", f"The system language of {rec.name} is now {name.lower() if not code else name}")
            for row, verbs in server.items():
                launchsettings.queue(rec.game_id, {"winetricks": verbs}, everywhere=row == "shared")
            if server:
                try:
                    launchsettings.flush(self.app.client(), rec.game_id)
                except Exception as e:  # noqa: BLE001 - it waits in the outbox and is sent at the next look
                    logstore.info(f"The winetricks of {rec.name} wait to be sent to the server: {e}")
            if code:
                self.app.bridge.call.emit(lambda: self._keep_on_server(rec, {"winetricks": list(rec.winetricks)}, "The system language"))

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(f"System language: {m}"))

    def launch_in_prefix(self, rec: InstalledGame) -> None:
        """Run a program in the game's prefix: one of Wine's own tools, one of the game's executables (those offered for its
        shortcut first, then the rest of its .exe files), or any .exe browsed for."""
        root = Path(rec.install_dir)
        options = [(label, ("tool", tool)) for label, tool in PREFIX_TOOLS]
        try:
            candidates = [p for p in list_executables(root) if p.suffix.lower() in (".exe", *BATCH_SUFFIXES)]
            others = [p for p in all_executables(root) if p not in candidates]
        except OSError:
            candidates, others = [], []
        current = Path(rec.executable) if rec.executable else None
        for path in [*candidates, *others]:
            label = str(path.relative_to(root)) + ("  (the game's executable)" if path == current else "")
            options.append((label, ("exe", str(path))))
        options.append(("Browse...", ("browse", None)))

        def chosen(value) -> None:
            if value[0] == "browse":
                self.win.push(BrowsePage(self.win, root, lambda path: self._run_in_prefix(rec, ("exe", str(path)))))
            else:
                self._run_in_prefix(rec, value)

        self.win.choose("Launch executable", f"Run a program in the prefix of {rec.name}.", options, chosen, game=rec.game_id)

    def _run_in_prefix(self, rec: InstalledGame, value: tuple[str, object]) -> None:
        """Start a program of `launch_in_prefix` and keep the game busy until it is closed. What regedit changed among the
        winecfg settings is kept on the server (all devices or this one, asked); the other programs change this device only."""
        if rec.game_id in self.app.jobs:
            self.win.message(f"{rec.name} is busy; try again when it is done", "info")
            return
        fresh_record(rec)
        kind, target = value
        if kind == "tool":
            program, args = target[0], tuple(target[1:])
            name, cwd = (args[0] if args else program), None
        else:
            exe = Path(str(target))
            program, args, name, cwd = str(exe), (), exe.name, exe.parent
        self.app.jobs[rec.game_id] = "tool"
        self.rebuild()
        logstore.info(f"Running {name} in the prefix of {rec.name}")

        def work() -> None:
            settings = None
            try:
                if program == "regedit":  # what it changes in the settings winecfg keeps is kept on the server as winecfg's are
                    before = launchsettings.prefix_settings(rec)
                    text = launchsettings.run_winecfg(rec, self.app.settings.launcher, program="regedit")
                    settings = text if text != before else None
                else:
                    proc = start_tool(rec, self.app.settings.launcher, program, args, cwd=cwd)
                    if not watcher.wait_for_tool(name.casefold(), pfx_dir(rec), abort_before_start=lambda: proc.poll() not in (None, 0)):
                        failure = launch_failure(proc)
                        if failure:
                            self.app.bridge.error.emit(f"{name}: {failure}")
            finally:
                self.app.jobs.pop(rec.game_id, None)
                self.app.bridge.finished.emit(rec.game_id, "")
            if settings is not None:
                manager._update(rec, winecfg_applied=launchsettings.digest(settings) if settings else None)
                self.app.bridge.call.emit(lambda: self._keep_on_server(rec, {"winecfg_reg": settings or None}, "The registry settings"))

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(f"{name}: {m}"))

    def open_winecfg(self, rec: InstalledGame) -> None:
        """Open winecfg in the game's prefix; when it is closed, what it changed is kept on the server."""
        if rec.game_id in self.app.jobs:
            self.win.message(f"{rec.name} is busy; try again when it is done", "info")
            return
        fresh_record(rec)
        self.app.jobs[rec.game_id] = "winecfg"
        self.rebuild()
        self.win.message(f"winecfg is open for {rec.name}. Close it when you are done.", "info")

        def work() -> None:
            try:
                text = launchsettings.run_winecfg(rec, self.app.settings.launcher)
            finally:
                self.app.jobs.pop(rec.game_id, None)
                self.app.bridge.finished.emit(rec.game_id, "")
            manager._update(rec, winecfg_applied=launchsettings.digest(text) if text else None)
            self.app.bridge.call.emit(lambda: self._keep_on_server(rec, {"winecfg_reg": text or None}, "The Wine settings"))

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(f"winecfg: {m}"))

    def choose_executable(self, rec: InstalledGame) -> None:
        """The executable and shortcuts of a game. Straight after an install the saves other machines left are offered
        next; from a game's Options, where it is only the shortcuts being changed, they are not."""

        def done(exe: str, steam_users: list[Path], desktop: bool, on_desktop: bool) -> None:
            logstore.info(f"{rec.name}: updating entries and fetching artwork...")
            just_installed = rec.state != "installed"
            self.app.jobs[rec.game_id] = "setup"
            self.rebuild()

            def work():
                manager.finish_setup(
                    rec, self.game, exe, steam_users, desktop, self.app.settings.launcher, self.app.client(), on_desktop
                )
                try:  # the game is set up: not being able to tell the server must not keep the rest from happening
                    launchsettings.remember_executable(self.app.client(), rec)
                except (OSError, RuntimeError) as e:
                    logstore.warning(f"Could not keep the executable of {rec.name} on the server: {e}")
                if rec.steam_pending:
                    self.app.bridge.message.emit(*steam_outcome(rec, f"{rec.name} is ready"))
                self.app.jobs.pop(rec.game_id, None)
                self.app.bridge.finished.emit(rec.game_id, "")
                if just_installed:
                    self.app.bridge.call.emit(lambda: self.win.saves.offer_after_install(rec))

            def failed(message: str) -> None:
                self.app.jobs.pop(rec.game_id, None)
                self.app.bridge.finished.emit(rec.game_id, message)

            self.app.run_bg(work, on_error=failed)

        # Setting a game up for the first time with one executable in it: nothing to choose (the Steam accounts are still asked first).
        auto = rec.state == "awaiting_executable" and not selfsteam.undecided(self.app.settings)
        page = ExecutablePage(self.win, rec, done, auto)
        self.win.push(page)
        if selfsteam.undecided(self.app.settings):  # the first install: ask which accounts, over the page
            self.win.open_steam_integration(then=page.refresh_steam)

    def uninstall(self, rec: InstalledGame, and_server_cache: bool = False) -> None:
        run_uninstall(self.win, rec, and_server_cache, self.rebuild)


ROLE_COVER, ROLE_PROGRESS, ROLE_INSTALLED, ROLE_CORNER, ROLE_ABSENT, ROLE_PULSE, ROLE_BUSY, ROLE_SETUP, ROLE_UPLOAD = (Qt.UserRole + n for n in range(1, 10))
_GREY: dict[int, QPixmap] = {}  # a cover's grey twin, by the cover's cache key


def greyed(pix: QPixmap | None) -> QPixmap | None:
    """The cover without its colour, for a game whose folder is not there."""
    if pix is None or pix.isNull():
        return pix
    if pix.cacheKey() not in _GREY:
        _GREY[pix.cacheKey()] = QPixmap.fromImage(pix.toImage().convertToFormat(QImage.Format_Grayscale8))
    return _GREY[pix.cacheKey()]
BADGE_SIZE = 56


def paint_installed_badge(painter: QPainter, cover: QRect) -> None:
    """Blue gradient corner with a check, bottom-right of the cover."""
    right, bottom = cover.right() + 1, cover.bottom() + 1
    corner = QPolygonF(
        [QPointF(right, bottom - BADGE_SIZE), QPointF(right, bottom), QPointF(right - BADGE_SIZE, bottom)]
    )
    painter.setPen(Qt.NoPen)
    painter.setBrush(accent_gradient(right - BADGE_SIZE, bottom - BADGE_SIZE, right, bottom))
    painter.drawPolygon(corner)
    check = QPainterPath()
    check.moveTo(right - 25, bottom - 14)
    check.lineTo(right - 19, bottom - 8)
    check.lineTo(right - 8, bottom - 20)
    pen = QPen(QColor("white"), 3.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(check)



def paint_setup_badge(painter: QPainter, cover: QRect) -> None:
    """Orange corner with a gear, bottom-right of the cover: the files are here and an executable is still to be
    chosen."""
    right, bottom = cover.right() + 1, cover.bottom() + 1
    corner = QPolygonF(
        [QPointF(right, bottom - BADGE_SIZE), QPointF(right, bottom), QPointF(right - BADGE_SIZE, bottom)]
    )
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#e8590c"))
    painter.drawPolygon(corner)
    centre = QPointF(right - 17, bottom - 17)
    painter.save()
    painter.translate(centre)
    painter.setPen(QPen(QColor("white"), 2.4, Qt.SolidLine, Qt.RoundCap))
    painter.setBrush(Qt.NoBrush)
    for _ in range(8):  # the teeth
        painter.drawLine(QPointF(0, -8.5), QPointF(0, -12))
        painter.rotate(45)
    painter.drawEllipse(QPointF(0, 0), 7.5, 7.5)
    painter.drawEllipse(QPointF(0, 0), 2.6, 2.6)
    painter.restore()


def paint_gone_badge(painter: QPainter, cover: QRect) -> None:
    """A red corner at the top right with a white cloud: the server has no entry for this game (it is not there, in the cloud)."""
    right, top = cover.right() + 1, cover.top()
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#d64545"))
    painter.drawPolygon(QPolygonF([QPointF(right, top), QPointF(right - BADGE_SIZE, top), QPointF(right, top + BADGE_SIZE)]))
    x, y = right - 26, top + 8
    cloud = QPainterPath()
    cloud.addRoundedRect(QRectF(x, y + 7, 20, 8), 4, 4)  # the flat bottom
    cloud.addEllipse(QRectF(x + 2, y + 3, 8, 8))
    cloud.addEllipse(QRectF(x + 6, y, 10, 10))
    cloud.addEllipse(QRectF(x + 12, y + 4, 7, 7))
    painter.setBrush(QColor("white"))
    painter.drawPath(cloud.simplified())


def paint_state_badge(painter: QPainter, cover: QRect, state: str) -> None:
    """A colored corner on the left of the cover: amber with a floppy disk (only the saves are
    left, top), green with a floppy disk (a game added from outside MOG, never had files here), violet with a puzzle piece
    (only add-ons, bottom)."""
    left, top, bottom = cover.left(), cover.top(), cover.bottom() + 1
    if state == GONE:
        paint_gone_badge(painter, cover)
        return
    saves = state in (SAVES_ONLY, SAVES_IMPORTED)
    if saves:
        corner = QPolygonF([QPointF(left, top), QPointF(left + BADGE_SIZE, top), QPointF(left, top + BADGE_SIZE)])
    else:
        corner = QPolygonF([QPointF(left, bottom - BADGE_SIZE), QPointF(left + BADGE_SIZE, bottom), QPointF(left, bottom)])
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#3fb97a" if state == SAVES_IMPORTED else "#d9962b" if saves else "#8b5cf6"))
    painter.drawPolygon(corner)
    white = QColor("white")
    glyph = QPainterPath()
    if saves:
        x, y = left + 8, top + 8
        glyph.addRoundedRect(QRectF(x, y, 17, 17), 2, 2)  # the disk
        glyph.addRect(QRectF(x + 4, y, 8, 5))  # shutter
        glyph.addRect(QRectF(x + 3, y + 10, 11, 7))  # label
        painter.setPen(QPen(white, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
    else:
        x, y = left + 7, bottom - 26
        glyph.addRoundedRect(QRectF(x, y + 5, 14, 14), 2, 2)  # the piece
        glyph.addEllipse(QRectF(x + 3.5, y, 7, 7))  # a knob on top
        glyph.addEllipse(QRectF(x + 11, y + 8.5, 7, 7))  # and one on the right
        painter.setPen(Qt.NoPen)
        painter.setBrush(white)
    painter.drawPath(glyph)


def no_gamepad_icon(size: int = 36) -> QPixmap:
    """A gamepad crossed out in red on a dark disc with a light rim: the game has no gamepad support, so it is played with the
    keyboard and the mouse. Drawn on a 30 unit grid, at `size` pixels."""
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size / 30, size / 30)
    painter.setPen(QPen(QColor(255, 255, 255, 200), 1.2))
    painter.setBrush(QColor(14, 16, 20, 235))
    painter.drawEllipse(QRectF(0.6, 0.6, 28.8, 28.8))
    white = QColor("white")
    painter.setPen(QPen(white, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.setBrush(Qt.NoBrush)
    body = QPainterPath()
    body.addRoundedRect(QRectF(5, 10, 20, 11), 5.5, 5.5)
    painter.drawPath(body)
    painter.drawLine(QPointF(9, 15.5), QPointF(13, 15.5))  # the d-pad
    painter.drawLine(QPointF(11, 13.5), QPointF(11, 17.5))
    painter.setPen(Qt.NoPen)
    painter.setBrush(white)
    painter.drawEllipse(QPointF(19, 14.5), 1.3, 1.3)  # two buttons
    painter.drawEllipse(QPointF(21.5, 17), 1.3, 1.3)
    painter.setPen(QPen(QColor("#ff4d4d"), 2.6, Qt.SolidLine, Qt.RoundCap))
    painter.drawLine(QPointF(6, 24), QPointF(24, 6))  # the slash
    painter.end()
    return pix


def grid_scale(room: int) -> float:
    """How much to scale the games' cells so a whole number of columns fills `room` pixels: the nearest number of
    columns, so the scale stays close to 1 (at most about 15% either way) and nothing is left over on the right."""
    if room <= 0:
        return 1.0
    columns = max(1, int(room / CELL_SIZE.width() + 0.5))
    return max(MIN_GRID_SCALE, min(MAX_GRID_SCALE, (room // columns) / CELL_SIZE.width()))


class CoverDelegate(QStyledItemDelegate):
    """Cover art with an install progress bar along its bottom edge, then the title. A game with a task going on has a
    pie filling over its cover (see paint_pie). `scale` sizes the cell and the cover to fit the columns (see
    grid_scale); the title stays the same size."""

    scale = 1.0

    def cell_size(self) -> QSize:
        return QSize(round(CELL_SIZE.width() * self.scale), round(COVER_SIZE.height() * self.scale) + 80)

    def sizeHint(self, option, index) -> QSize:
        return self.cell_size()

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        cell = option.rect.adjusted(6, 6, -6, -6)
        if option.state & QStyle.State_Selected:
            painter.setPen(QColor("#4c8dff"))
            painter.setBrush(QColor("#1e2733"))
            painter.drawRoundedRect(cell, 10, 10)
        width, height = round(COVER_SIZE.width() * self.scale), round(COVER_SIZE.height() * self.scale)
        cover = QRect(cell.left() + (cell.width() - width) // 2, cell.top() + 8, width, height)
        painter.fillRect(cover, QColor("#1e232b"))
        pix = index.data(ROLE_COVER)
        if pix:
            shown = QRect(0, 0, round(pix.width() * self.scale), round(pix.height() * self.scale))
            shown.moveCenter(cover.center())
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(shown, pix)
        progress = index.data(ROLE_PROGRESS)
        if progress is not None:
            bar = QRect(cover.left(), cover.bottom() - 9, cover.width(), 10)
            painter.fillRect(bar, QColor(0, 0, 0, 170))
            filled = bar.adjusted(0, 0, int((progress - 1000) * bar.width() / 1000), 0)
            painter.fillRect(filled, accent_gradient(bar.left(), bar.top(), bar.right(), bar.bottom()))
        absent = bool(index.data(ROLE_ABSENT))
        if absent:
            painter.fillRect(cover, QColor(14, 16, 20, 150))
        painter.setClipRect(cover)
        if index.data(ROLE_SETUP):
            paint_setup_badge(painter, cover)
        elif index.data(ROLE_INSTALLED):
            paint_installed_badge(painter, cover)
        if state := index.data(ROLE_CORNER):
            paint_state_badge(painter, cover, state)
        painter.setClipping(False)
        if index.data(ROLE_BUSY):  # dimmed, with a pie as full as the task is; nothing turns (see _refresh_rings)
            progress = index.data(ROLE_PROGRESS)
            uploading = bool(index.data(ROLE_UPLOAD)) and not progress  # the arrow goes up: the server is above
            paint_pie(painter, cover, "upload" if uploading else "download", progress // 10 if progress else None)
        if (pulse := index.data(ROLE_PULSE)) is not None:
            paint_ring(painter, cover, pulse)
        painter.setPen(QColor("#6b7380" if absent else "#e8eaed"))
        text = QRect(cell.left() + 4, cover.bottom() + 6, cell.width() - 8, cell.bottom() - cover.bottom() - 6)
        painter.drawText(text, Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, index.data(Qt.DisplayRole))
        painter.restore()


def paint_ring(painter: QPainter, rect: QRect, progress: float, spread: int = CARD_RING) -> None:
    """A task has just started for what is in `rect`: it flashes and a ring spreads out from it and fades."""
    fade = 1.0 - progress
    painter.save()
    painter.fillRect(rect, QColor(255, 255, 255, int(110 * fade)))
    grow = int(spread * progress)
    gradient = accent_gradient(rect.left() - grow, rect.top(), rect.right() + grow, rect.bottom())
    painter.setOpacity(fade)
    painter.setPen(QPen(QBrush(gradient), 3 + spread // 6))
    painter.setBrush(Qt.NoBrush)
    painter.drawRoundedRect(rect.adjusted(-grow, -grow, grow, grow), 6, 6)
    painter.restore()


class RingPulse(QWidget):
    """The same ring over a widget that is not in the grid (the cover on a game's page), where there is no sidebar to
    show that a task was queued."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.progress = 1.0
        self.target: QWidget | None = None
        self.animation = QVariantAnimation(self)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.setDuration(CARD_PULSE_MS)
        self.animation.setEasingCurve(QEasingCurve.OutCubic)
        self.animation.valueChanged.connect(self._frame)
        self.animation.finished.connect(self.hide)
        self.hide()

    def fire(self, target: QWidget) -> None:
        self.target = target
        room = PAGE_RING + 6
        self.setGeometry(target.geometry().adjusted(-room, -room, room, room))
        self.show()
        self.raise_()
        self.animation.stop()
        self.animation.start()

    def _frame(self, progress: float) -> None:
        self.progress = progress
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        room = PAGE_RING + 6
        paint_ring(painter, self.rect().adjusted(room, room, -room, -room), self.progress, PAGE_RING)


class TransferPie(QWidget):
    """Over a game's cover while its saves are being downloaded or uploaded: the cover dims and a pie fills clockwise as
    the download goes; an upload, which has no figure to show, is a wedge going round."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.kind = "download"
        self.percent: int | None = None
        self.angle = 0.0
        self.spin = QVariantAnimation(self)
        self.spin.setStartValue(0.0)
        self.spin.setEndValue(360.0)
        self.spin.setDuration(SPIN_MS)
        self.spin.setLoopCount(-1)
        self.spin.valueChanged.connect(self._turn)
        self.hide()

    def show_transfer(self, target: QWidget, kind: str, percent: int | None) -> None:
        self.kind, self.percent = kind, percent
        self.setGeometry(target.geometry())
        if not self.isVisible():
            self.show()
        self.raise_()
        if percent is None and self.spin.state() != QAbstractAnimation.Running:
            self.spin.start()
        elif percent is not None:
            self.spin.stop()
        self.update()

    def clear(self) -> None:
        self.spin.stop()
        self.hide()

    def _turn(self, angle: float) -> None:
        self.angle = angle
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        paint_pie(painter, self.rect(), self.kind, self.percent, self.angle)


def paint_pie(painter: QPainter, rect: QRect, kind: str, percent: int | None, angle: float = 0.0) -> None:
    """The dimmed cover with a pie on it: filled clockwise to `percent`, or a wedge at `angle` when there is no figure,
    an arrow in the middle for which way the saves go, and the percent beneath."""
    painter.save()
    painter.fillRect(rect, QColor(0, 0, 0, 120))
    radius = int(min(rect.width(), rect.height()) * 0.28)
    disc = QRect(rect.center().x() - radius, rect.center().y() - radius, radius * 2, radius * 2)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(20, 24, 32, 225))
    painter.drawEllipse(disc.adjusted(-5, -5, 5, 5))
    painter.setBrush(QBrush(accent_gradient(disc.left(), disc.top(), disc.right(), disc.bottom())))
    if percent is None:
        painter.drawPie(disc, int((90 - angle) * 16), -100 * 16)  # a wedge going round, clockwise
    else:
        painter.drawPie(disc, 90 * 16, -int(360 * 16 * max(0, min(percent, 100)) / 100))
    painter.setPen(QPen(QColor(20, 24, 32, 230), 3))  # the arrow keeps a dark edge over the pie, filled or not
    painter.setBrush(QColor("white"))
    c, h = disc.center(), disc.height() / 4.5
    shaft, head, flip = h * 0.3, h * 0.8, -1 if kind == "upload" else 1
    outline = [(-shaft, -h), (shaft, -h), (shaft, 0.1 * h), (head, 0.1 * h), (0, h), (-head, 0.1 * h), (-shaft, 0.1 * h)]
    painter.drawPolygon(QPolygonF([QPointF(c.x() + x, c.y() + flip * y) for x, y in outline]))
    if percent is not None:
        painter.setPen(QColor("white"))
        label = QRect(rect.left(), disc.bottom() + 12, rect.width(), 30)
        painter.drawText(label, Qt.AlignHCenter | Qt.AlignTop, f"{percent}%")
    painter.restore()


class SpinRing(QWidget):
    """A ring that turns round the edge of the Play button while the game's saves are on the move."""

    def __init__(self, button: QWidget) -> None:
        super().__init__(button)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.angle = 0.0
        self.spin = QVariantAnimation(self)
        self.spin.setStartValue(0.0)
        self.spin.setEndValue(360.0)
        self.spin.setDuration(SPIN_MS)
        self.spin.setLoopCount(-1)
        self.spin.valueChanged.connect(self._turn)
        button.installEventFilter(self)
        self.hide()

    def set_active(self, active: bool) -> None:
        if active:
            self.setGeometry(self.parentWidget().rect())
            self.show()
            self.raise_()
            if self.spin.state() != QAbstractAnimation.Running:
                self.spin.start()
        else:
            self.spin.stop()
            self.hide()

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Resize and self.isVisible():
            self.setGeometry(self.parentWidget().rect())
        return False

    def _turn(self, angle: float) -> None:
        self.angle = angle
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        paint_spin_ring(painter, self.rect(), self.angle)


def paint_spin_ring(painter: QPainter, rect: QRect, angle: float) -> None:
    """A bright arc with a fading tail, round the inside of a rounded button; `angle` is where its head is."""
    painter.save()
    gradient = QConicalGradient(QPointF(rect.center()), -angle)
    gradient.setColorAt(0.0, QColor(255, 255, 255, 255))
    gradient.setColorAt(0.4, QColor(255, 255, 255, 0))
    gradient.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.setPen(QPen(QBrush(gradient), 3))
    painter.setBrush(Qt.NoBrush)
    painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), 8, 8)
    painter.restore()


class LibraryPage(Page):
    title = "Library"
    searchable = True

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.grid = QListWidget()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setItemDelegate(CoverDelegate(self.grid))
        self.grid.setGridSize(CELL_SIZE)
        self.grid.setVerticalScrollMode(QListView.ScrollPerPixel)  # a notch of the wheel moves a part of a row, not three
        self.grid.verticalScrollBar().setSingleStep(WHEEL_STEP)
        self._fit_due = False
        self.grid.installEventFilter(self)  # its width changes with the window and the sidebar: see fit_grid
        self.grid.itemActivated.connect(win.open_game)
        self.grid.itemClicked.connect(win.open_game)  # one click opens it; Enter and A go through itemActivated
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)  # a right click on a game is its Options, from the list too
        self.grid.customContextMenuRequested.connect(self._grid_menu)
        self.items: dict[int, QListWidgetItem] = {}
        self.library_filter: int | None = win.app.settings.library_filter  # the last one chosen, until the server's list says it is gone
        self.libraries: list[dict] = []
        self.server_libraries: list[dict] = []  # the same without the External Launchers library

        # The sidebar sits on the left, beside the grid, not inside it, so scrolling the games leaves it where it is.
        self.sidebar = QWidget()
        self.sidebar.setFixedWidth(SIDEBAR_WIDTH)
        self.libs = EdgeList()
        self.libs.setObjectName("sideList")
        self.libs.keep(LIBS_KEEP_HEIGHT)
        self.libs.setItemDelegate(OptionDelegate(self.libs))  # a radio on the chosen library: the row the pad is on is another thing
        self.libs.itemActivated.connect(self._library_picked)
        self.libs.itemClicked.connect(self._library_picked)
        self.installs = EdgeList()
        self.installs.setObjectName("sideList")
        self.installs.keep(300)  # whole while the window allows: the first to keep its room
        self.installs.setIconSize(ACTIVE_ICON)
        self.installs.setWordWrap(True)  # a long game or mod name goes over lines, never cut
        self.installs.setTextElideMode(Qt.ElideNone)
        self.installs.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.installs.itemActivated.connect(self._open_install)
        self.installs.itemClicked.connect(self._open_install)
        # Running installs sit above the libraries, and the section is only there while one runs.
        self.installs_box = QWidget()
        self.installs_box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        box = QVBoxLayout(self.installs_box)
        box.setContentsMargins(0, 0, 0, 0)
        self.installs_section = SidebarSection("installs", "Active installs", self.installs, win.app.settings, self._share_room)
        box.addWidget(self.installs_section)
        self.sorts = EdgeList()
        self.sorts.setObjectName("sideList")
        self.sorts.setItemDelegate(OptionDelegate(self.sorts))
        for side_list in (self.libs, self.sorts):  # the sidebar has a width of its own: a list never scrolls sideways
            side_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sorts.itemActivated.connect(self._sort_chosen)
        self.sorts.itemClicked.connect(self._sort_chosen)
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(0, 0, 0, 0)
        self.libs_section = SidebarSection("libraries", "Libraries", self.libs, win.app.settings, self._share_room)
        self.sorts_section = SidebarSection("sorts", "Sort and filter", self.sorts, win.app.settings, self._share_room)
        for control in (self.installs, self.libs, self.sorts, self.installs_section.heading, self.libs_section.heading, self.sorts_section.heading):
            control.step = self.side_step
        # Where there is not room for everything the active installs have it first, then the libraries, then the sorts.
        self.side = side
        side.addWidget(self.installs_box, SIDEBAR_SHARES["installs"])
        side.addWidget(self.libs_section, SIDEBAR_SHARES["libraries"])
        side.addWidget(self.sorts_section, SIDEBAR_SHARES["sorts"])
        side.addStretch(0)
        self.space = QLabel()
        self.space.setStyleSheet("color: #9aa3b0; font-size: 14px; padding: 8px 4px;")
        side.addWidget(self.space)
        self.space_timer = QTimer(self)
        self.space_timer.timeout.connect(self.refresh_space)
        self._ranks: dict[int, tuple[bool, bool, bool]] = {}
        self.syncing: set[int] = set()  # games whose saves are being backed up after they closed
        self.repairs: dict[int, int] = {}  # games whose files are being checked against the server's, with how far (percent)
        self._task_keys: set = set()  # the tasks listed the last time, to notice a new one
        self._card_pulses: dict[int, QVariantAnimation] = {}
        self._cards_due: set[int] = set()  # the games whose task started while this page was not in front
        self._busy_gids: set[int] = set()  # the games with a task going on: their covers carry the turning ring
        self._labels_due: set[int] = set()  # games whose download moved since the grid was last redrawn
        self._labels_timer = QTimer(self)
        self._labels_timer.setSingleShot(True)
        self._labels_timer.timeout.connect(self._flush_labels)
        self._task_rows: list[tuple] = []  # the sidebar's list of tasks as it was last drawn
        self._fill_sorts()
        self.installs_box.setVisible(False)  # only while an install runs (see update_active)
        self.sidebar.setVisible(win.app.settings.show_sidebar)
        self._share_room()

        self.loading = LoadingPanel()
        self.shelf = QStackedLayout()  # the grid, or Mog at work while the games are being fetched
        self.shelf.addWidget(self.grid)
        self.shelf.addWidget(self.loading)
        lay = QHBoxLayout(self)
        lay.addWidget(self.sidebar)
        lay.addLayout(self.shelf, 1)
        self._fill_libraries()

    def _share_room(self) -> None:
        """A folded section asks for no more than its heading: the room goes to the open ones, by priority."""
        for section, widget in (
            (self.installs_section, self.installs_box),
            (self.libs_section, self.libs_section),
            (self.sorts_section, self.sorts_section),
        ):
            self.side.setStretchFactor(widget, 0 if section.folded else SIDEBAR_SHARES[section.key if section.key != "libraries" else "libraries"])

    @staticmethod
    def _heading(text: str) -> QLabel:
        label = QLabel(text.upper())
        label.setStyleSheet("color: #9aa3b0; font-size: 14px; font-weight: bold; padding-top: 8px;")
        return label

    def _fill_libraries(self) -> None:
        self.libs.blockSignals(True)
        self.libs.clear()
        for name in ("All games", *(lib["name"] for lib in self.libraries)):
            item = QListWidgetItem(name)
            item.setData(ROLE_KIND, "radio")
            self.libs.addItem(item)
        row = 0
        if self.library_filter is not None and self.libraries:  # no list yet (offline, an older server): the choice waits
            row = next((i + 1 for i, lib in enumerate(self.libraries) if lib["id"] == self.library_filter), 0)
            self.library_filter = self.libraries[row - 1]["id"] if row else None
            self._remember_library()
        self._mark_library(row)
        self.libs.setCurrentRow(row)
        self.libs.blockSignals(False)
        # At least a few rows tall and as tall as its rows up to a limit, so "Sort and filter" sits right under it and the space left is at the bottom.
        self.libs.set_natural_height(min(LIBS_MAX_HEIGHT, self.libs.sizeHintForRow(0) * self.libs.count() + 12))

    def set_libraries(self, libraries: list[dict]) -> None:
        self.server_libraries = libraries
        # The games of the external launchers are one library of this computer's, after the server's; with no game in it (no launcher on,
        # or none has anything installed) it is not listed.
        if any(g.get("library_id") == external.LIBRARY_ID for g in self.win.app.games.values()):
            libraries = [*libraries, {"id": external.LIBRARY_ID, "name": external.LIBRARY_NAME}]
        # The server's list arrives with every refresh (a scrape changes the games all the time). The same list is not built
        # again: a click whose row is replaced between the press and the release never changes the library.
        if libraries == self.libraries and self.libs.count() == len(libraries) + 1:
            return
        self.libraries = libraries
        self._fill_libraries()

    def _rank(self, group: Group, lib: dict) -> tuple[bool, bool, bool]:
        """(being installed, waiting for its executable, installed): what puts a title ahead in the order. A game
        that is only waiting for its executable to be chosen has its files but is not playable, so it does not count
        as installed here."""
        installing = any(m["id"] in self.win.app.installs for m in group.members)
        awaiting = any(lib.get(m["id"]) and lib[m["id"]].state == "awaiting_executable" for m in group.members)
        installed = any(lib.get(m["id"]) and lib[m["id"]].state == "installed" for m in group.members)
        return installing, awaiting, bool(installed)

    def _fill_sorts(self) -> None:
        """The switches (last played first, installed first, cached first, got saves, got mods) and the orders, one of
        which is the chosen one."""
        settings = self.win.app.settings
        row = max(self.sorts.currentRow(), 0)
        self.sorts.blockSignals(True)
        self.sorts.clear()
        switches = (
            ("last_played", "Last played first", settings.sort_last_played),
            ("installed", "Installed first", settings.sort_installed_first),
            ("cached", "Cached first", settings.sort_cached_first),
            ("saves", "Got saves", settings.filter_saves),
            ("mods", "Got mods", settings.filter_mods),
        )
        for key, text, on in switches:
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, ("switch", key))
            item.setData(ROLE_KIND, "switch")
            item.setData(ROLE_ON, on)
            self.sorts.addItem(item)
        for number, (key, text) in enumerate(ordering.ORDERS.items()):
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, ("order", key))
            item.setData(ROLE_KIND, "radio")
            item.setData(ROLE_ON, settings.sort_order == key)
            item.setData(ROLE_DIVIDER, number == 0)
            self.sorts.addItem(item)
        self.sorts.setCurrentRow(min(row, self.sorts.count() - 1))
        self.sorts.blockSignals(False)
        self.sorts.set_natural_height(self.sorts.sizeHintForRow(0) * self.sorts.count() + 12)

    def _sort_chosen(self, item: QListWidgetItem) -> None:
        kind, key = item.data(Qt.UserRole)
        settings = self.win.app.settings
        if kind == "switch":
            attribute = {
                "last_played": "sort_last_played",
                "installed": "sort_installed_first",
                "cached": "sort_cached_first",
                "saves": "filter_saves",
                "mods": "filter_mods",
            }[key]
            setattr(settings, attribute, not getattr(settings, attribute))
        else:
            settings.sort_order = key
        self._fill_sorts()
        self.populate(self.win.search.text().lower())
        logstore.best_effort("Could not save the sort and filter choice", save_settings, settings)  # after: a full disk must not undo it

    def _open_install(self, item: QListWidgetItem) -> None:
        """An install or a sync row opens the game's page; a mod row opens that game's mods, with Back to its page."""
        gid = item.data(Qt.UserRole)
        if gid is None:
            return
        self.win.show_game(gid)
        if item.data(ROLE_MOD_ROW) is not None:
            page = self.win.current_page()
            if isinstance(page, GamePage):
                page.open_mods()

    def _mark_library(self, row: int) -> None:
        for i in range(self.libs.count()):
            self.libs.item(i).setData(ROLE_ON, i == row)

    def _library_picked(self, item: QListWidgetItem) -> None:
        """A on a row (or a click): that library is the one shown. Moving over the rows chooses nothing."""
        self._library_chosen(self.libs.row(item))

    def _library_chosen(self, row: int) -> None:
        if not 0 <= row < self.libs.count():
            return
        self._mark_library(row)
        library = self.libraries[row - 1]["id"] if row > 0 else None
        if library == self.library_filter:
            return
        self.library_filter = library
        self._remember_library()
        self.populate(self.win.search.text().lower())

    def _side_controls(self) -> list[QWidget]:
        """What the pad walks in the sidebar, from the top: each heading and, below an open one, its list."""
        controls: list[QWidget] = []
        for section in (self.installs_section, self.libs_section, self.sorts_section):
            if not section.isVisibleTo(self.sidebar):
                continue
            controls.append(section.heading)
            if not section.folded and section.body.count():
                controls.append(section.body)
        return controls

    def side_step(self, widget: QWidget, direction: int) -> bool:
        """Down past the last control of the sidebar is its first again, and Up past the first is the last."""
        controls = self._side_controls()
        if widget not in controls:
            return False
        target = controls[(controls.index(widget) + direction) % len(controls)]
        if isinstance(target, QListWidget):
            target.setCurrentRow(0 if direction > 0 else target.count() - 1)
        target.setFocus(Qt.TabFocusReason)
        return True

    def _remember_library(self) -> None:
        settings = self.win.app.settings
        if settings.library_filter != self.library_filter:
            settings.library_filter = self.library_filter
            logstore.best_effort("Could not save the chosen library", save_settings, settings)

    def show_loading(self, loading: bool) -> None:
        self.shelf.setCurrentWidget(self.loading if loading else self.grid)
        self.schedule_fit()
        if not loading and self.isVisible():
            self.grid.setFocus()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        """The cover the grid is on is drawn selected only while the grid has the focus: with it elsewhere (Tab went to the
        search or the sidebar) it is only remembered, and selected again when the focus comes back to the grid."""
        if obj is self.grid:
            if event.type() == QEvent.FocusOut and event.reason() not in (Qt.ActiveWindowFocusReason, Qt.PopupFocusReason):
                self.grid.clearSelection()  # the current item stays: that is what is remembered
            elif event.type() == QEvent.FocusIn and self.grid.currentItem() is not None:
                self.grid.currentItem().setSelected(True)
        return super().eventFilter(obj, event)

    def selected_game(self) -> int | None:
        """The game the grid has selected while the grid has the focus: what Select opens the Options of."""
        item = self.grid.currentItem() if self.grid.hasFocus() else None
        return item.data(Qt.UserRole) if item is not None else None

    def _grid_menu(self, pos: QPoint) -> None:
        item = self.grid.itemAt(pos)
        if item is not None:
            self.win.open_game_options(item.data(Qt.UserRole))

    def fit_grid(self) -> None:
        """Size the cells so whole columns fill the grid, whether the sidebar is out or not."""
        self._fit_due = False
        grid = self.grid
        room = grid.width() - 2 * grid.frameWidth() - grid.verticalScrollBar().sizeHint().width()  # the bar's room is kept
        delegate = grid.itemDelegate()
        scale = grid_scale(room)
        if abs(scale - delegate.scale) < 0.004:
            return
        delegate.scale = scale
        grid.setGridSize(delegate.cell_size())
        grid.doItemsLayout()

    def schedule_fit(self) -> None:
        """Fit the grid once the layout has settled, however many resizes it took to get there."""
        if not self._fit_due:
            self._fit_due = True
            QTimer.singleShot(0, self.fit_grid)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.schedule_fit()

    def toggle_sidebar(self) -> None:
        shown = not self.sidebar.isVisible()
        self.sidebar.setVisible(shown)
        self.schedule_fit()
        self.win.refresh_legend()
        settings = self.win.app.settings
        settings.show_sidebar = shown
        save_settings(settings)
        (self.libs if shown else self.grid).setFocus()

    def focus_in_sidebar(self) -> bool:
        focus = QApplication.focusWidget()
        return self.sidebar.isVisibleTo(self) and focus is not None and self.sidebar.isAncestorOf(focus)

    def cycle_sidebar(self) -> None:
        """L2: a closed sidebar opens, an open one the pad is not on takes the focus, and one the pad is on closes."""
        if not self.sidebar.isVisibleTo(self) or self.focus_in_sidebar():
            self.toggle_sidebar()
            return
        target = next((w for w in (self.installs, self.libs, self.sorts) if w.isVisibleTo(self.sidebar)), self.libs_section.heading)
        target.setFocus(Qt.TabFocusReason)
        self.win.refresh_legend()

    def focus_default(self) -> None:
        self.grid.setFocus()

    def _progress(self, gid: int) -> int | None:
        """0..1000 while installing (0 until the size is known), None otherwise."""
        if gid not in self.win.app.installs:
            return None
        written, total, _ = self.win.app.progress.get(gid, (0, 0, ""))
        return 1000 * written // total if total else 0

    def _install_text(self, gid: int) -> str:
        """What the sidebar says of a running install: its percent of the download, or the step it is at after it."""
        stage = self.win.app.stages.get(gid)
        if gid in self.win.app.no_space:
            return "Paused: no space left on device"
        if stage == manager.STAGE_VERIFY:
            return f"Verifying files... {(self._progress(gid) or 0) // 10}%"
        if stage:
            return "Finishing up..."
        return f"Installing... {(self._progress(gid) or 0) // 10}%"

    def label(self, gid: int, rec: InstalledGame | None, versions: int = 1, absent: bool = False) -> str:
        name = self.win.app.games[gid]["name"]
        badges = []
        if versions > 1:
            badges.append(f"{versions} versions")
        badge = {"awaiting_executable": "Setup needed", "installing": "Partial"}.get(
            rec.state if rec else "", ""
        )
        progress = self._progress(gid)
        if progress is not None:
            stage = self.win.app.stages.get(gid)
            badge = (
                "No space" if gid in self.win.app.no_space
                else f"Verifying {progress // 10}%" if stage == manager.STAGE_VERIFY and progress
                else "Verifying" if stage == manager.STAGE_VERIFY
                else "Finishing" if stage
                else f"Installing {progress // 10}%"
            )
        if absent:
            badge = "Not available"
        if badge:
            badges.append(badge)
        return name + (f"\n[{' | '.join(badges)}]" if badges else "")

    def _absent(self, group: Group, lib: dict) -> bool:
        """Installed, but its folder is not there now (a drive that is not connected)."""
        recs = [lib[m["id"]] for m in group.members if lib.get(m["id"]) and lib[m["id"]].state in ("installed", "awaiting_executable")]
        return bool(recs) and not any(installdirs.present(r) for r in recs) and not any(m["id"] in self.win.app.installs for m in group.members)

    def update_presence(self) -> None:
        """Grey out the games whose folder went away, and bring back those whose drive came back."""
        lib = load_library()
        for item in {id(i): i for i in self.items.values()}.values():
            group = self.win.app.group_of.get(item.data(Qt.UserRole))
            if group is not None and self._absent(group, lib) != bool(item.data(ROLE_ABSENT)):
                self._fill_item(item, group, lib)
        self.grid.viewport().update()

    def _fill_item(self, item: QListWidgetItem, group: Group, lib: dict) -> None:
        gid = self.win.app.active_version(group)["id"]
        absent = self._absent(group, lib)
        item.setText(self.label(gid, lib.get(gid), len(group.versions), absent))
        item.setData(Qt.UserRole, gid)
        item.setData(ROLE_ABSENT, absent)
        item.setData(ROLE_COVER, greyed(self.win.cover_for(gid)) if absent else self.win.cover_for(gid))
        item.setData(ROLE_PROGRESS, self._progress(gid))
        item.setData(ROLE_INSTALLED, any(lib.get(g["id"]) and lib[g["id"]].state == "installed" for g in group.members))
        item.setData(ROLE_SETUP, any(lib.get(g["id"]) and lib[g["id"]].state == "awaiting_executable" for g in group.members))
        item.setData(ROLE_CORNER, corner_state(self.win.app.active_version(group)))
        item.setData(ROLE_BUSY, any(m["id"] in self._busy_gids for m in group.members))
        item.setData(ROLE_UPLOAD, self._uploading(group))

    def queue_label(self, gid: int) -> None:
        """A download moved: redraw its game soon, once for however many reports come before then."""
        self._labels_due.add(gid)
        if not self._labels_timer.isActive():
            self._labels_timer.start(LABELS_EVERY_MS)

    def _flush_labels(self) -> None:
        due, self._labels_due = self._labels_due, set()
        if not due:
            return
        lib = load_library()
        for gid in due:
            self._update_label(gid, lib)
        self.update_active()

    def update_label(self, gid: int) -> None:
        self._update_label(gid, load_library())
        self.update_active()

    def _update_label(self, gid: int, lib: dict) -> None:
        item = self.items.get(gid)
        group = self.win.app.group_of.get(gid)
        if item is not None and group is not None:
            self._fill_item(item, group, lib)
            now = self._rank(group, lib)
            if self._ranks.get(id(group), now) != now:
                # Started or finished installing, or removed: the game belongs elsewhere in the order.
                QTimer.singleShot(0, lambda: self.populate(self.win.search.text().lower()))

    def refresh_space(self) -> None:
        free = installdirs.total_free(self.win.app.settings.install_roots)
        self.space.setText(f"{fmt_bytes(free)} free")

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.schedule_fit()
        self.refresh_space()
        self.space_timer.start(30_000)
        if self._cards_due:
            due, self._cards_due = self._cards_due, set()
            for gid in due & {gid for gid, _what in self._task_keys}:  # only what is still going on
                QTimer.singleShot(0, lambda gid=gid: self.pulse_card(gid))

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.space_timer.stop()

    def pulse_card(self, gid: int) -> None:
        """The ring around a game's cover in the grid, so a task that has just started for it is seen there too."""
        if gid in self._card_pulses or gid not in self.items:
            return
        animation = QVariantAnimation(self)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setDuration(CARD_PULSE_MS)
        animation.setEasingCurve(QEasingCurve.OutCubic)

        def frame(progress: float | None) -> None:
            if item := self.items.get(gid):  # the list may have been rebuilt meanwhile
                item.setData(ROLE_PULSE, progress)

        def done() -> None:
            frame(None)
            self._card_pulses.pop(gid, None)
            animation.deleteLater()

        animation.valueChanged.connect(frame)
        animation.finished.connect(done)
        self._card_pulses[gid] = animation
        animation.start()

    def _draw_tasks(self, rows: list[tuple]) -> None:
        """The sidebar's list of tasks. Drawn again only when it changed, and only its words when the same tasks are listed
        (a download's percent): rebuilding the list for every report made the whole window crawl."""
        if rows == self._task_rows:
            self._fill_icons(rows)
            return
        same_tasks = len(rows) == len(self._task_rows) and all(
            (a[0], a[2], a[3]) == (b[0], b[2], b[3]) for a, b in zip(rows, self._task_rows)
        )
        self._task_rows = list(rows)
        app = self.win.app
        if same_tasks:
            for index, (gid, doing, _mod_name, _kind) in enumerate(rows):
                self.installs.item(index).setText(f"{app.games[gid]['name']}\n{doing}")
            self._fill_icons(rows)
            return
        row = self.installs.currentRow()
        self.installs.clear()
        for gid, doing, mod_name, _kind in rows:
            game = app.games[gid]
            item = QListWidgetItem(f"{game['name']}\n{doing}")
            item.setData(Qt.UserRole, gid)
            item.setData(ROLE_MOD_ROW, mod_name)
            if gid in self.win.icons:
                item.setIcon(QIcon(self.win.icons[gid]))
            else:
                app.fetch_icon(game)
            self.installs.addItem(item)
        if rows and row >= 0:
            self.installs.setCurrentRow(min(row, len(rows) - 1))
        if not rows and self.installs_box.isAncestorOf(QApplication.focusWidget()):
            self.libs.setFocus()  # the list the focus was in is about to go
        self.installs.fit_rows(300)  # as tall as its rows, up to a limit
        self.installs_box.setVisible(bool(rows))

    def _fill_icons(self, rows: list[tuple]) -> None:
        """A game's icon that was fetched after its row was drawn goes onto the row."""
        for index, (gid, *_rest) in enumerate(rows):
            item = self.installs.item(index)
            if item is not None and item.icon().isNull() and gid in self.win.icons:
                item.setIcon(QIcon(self.win.icons[gid]))

    def update_active(self) -> None:
        """What is going on in the background, one row each: installs, saves being synced and mods being fetched."""
        app = self.win.app
        installing = [gid for gid in app.installs if gid in app.games]
        running = [gid for gid in installing if gid not in app.queued]
        rows = [(gid, self._install_text(gid), None, "install") for gid in running]
        rows += [
            (gid, "Syncing saves...", None, "sync") for gid in sorted(self.syncing) if gid in app.games and gid not in installing
        ]
        rows += [
            (gid, f"Checking files... {pct}%", None, "repair")
            for gid, pct in sorted(self.repairs.items())
            if gid in app.games and gid not in installing
        ]
        rows += [
            (gid, "Backing up saves...", None, "backup")
            for gid in sorted(self.win.saves.uploading)
            if gid in app.games and gid not in installing and gid not in self.syncing
        ]
        rows += [
            (gid, "Putting the saves back..." if job.applying else f"Restoring saves... {job.percent}%", None, "restore")
            for gid, job in self.win.saves.restoring.items()
            if gid in app.games and gid not in installing
        ]
        rows += [
            (gid, f"Mod {name}\n{stage}... {pct}%", name, "mod")
            for (gid, name), (stage, pct) in app.mod_jobs.items()
            if gid in app.games
        ]
        # Installs the server holds in its queue go last, below everything that is going on, in the order they will start.
        waiting = sorted((gid for gid in installing if gid in app.queued), key=lambda gid: app.queued[gid] or 1_000_000)
        rows += [
            (gid, f"Waiting in the queue, number {app.queued[gid]}" if app.queued[gid] else "Waiting in the queue", None, "queued")
            for gid in waiting
        ]
        keys = {(gid, mod_name or kind) for gid, _doing, mod_name, kind in rows}
        if keys != self._task_keys:
            QTimer.singleShot(0, self.refresh_space)  # an install or a removal moved the free space
        new_games = {gid for gid, _what in keys - self._task_keys}
        started = bool(keys - self._task_keys)
        self._task_keys = keys
        self._draw_tasks(rows)
        page = self.win.stack.currentWidget()
        if isinstance(page, GamePage):
            page.update_transfer()
        if started:
            if isinstance(page, GamePage):  # no sidebar here: the cover of the game it is for says it
                groups = self.win.app.group_of
                for gid in new_games:
                    if groups.get(gid) is not None and groups.get(gid) is groups.get(page.game["id"]):
                        page.pulse()
            if self.isVisible():
                for gid in new_games:
                    self.pulse_card(gid)
            else:
                self._cards_due |= new_games
        self._busy_gids = {gid for gid, _what in keys}
        self._refresh_rings()

    def _uploading(self, group: Group) -> bool:
        sending = self.syncing | self.win.saves.uploading
        return any(m["id"] in sending for m in group.members)

    def _refresh_rings(self) -> None:
        """Mark the covers of the games with a task going on (an install or download, mods, saves moving): they are dimmed
        and show how far it is (see CoverDelegate). Nothing turns: an animation redraws the grid every frame."""
        for item in {id(i): i for i in self.items.values()}.values():
            group = self.win.app.group_of.get(item.data(Qt.UserRole))
            on = group is not None and any(m["id"] in self._busy_gids for m in group.members)
            if bool(item.data(ROLE_BUSY)) != on:
                item.setData(ROLE_BUSY, on)
            up = group is not None and self._uploading(group)
            if bool(item.data(ROLE_UPLOAD)) != up:
                item.setData(ROLE_UPLOAD, up)

    def populate(self, needle: str) -> None:
        current = self.grid.currentItem().data(Qt.UserRole) if self.grid.currentItem() else None
        lib = load_library()
        self.grid.clear()
        self.items = {}
        shown = [
            g
            for g in self.win.app.games.values()
            if (not needle or needle in g["name"].lower())
            and (self.library_filter is None or not self.libraries or g.get("library_id") == self.library_filter)
            and (not self.win.app.settings.filter_saves or ordering.has_saves(self.win.app.group_of[g["id"]]))
            and (not self.win.app.settings.filter_mods or ordering.has_mods(self.win.app.group_of[g["id"]]))
        ]
        groups: dict[int, Group] = {}
        for game in shown:
            group = self.win.app.group_of[game["id"]]
            groups[id(group)] = group  # a title shows once, with all its versions
        settings = self.win.app.settings
        played = played_at.history()

        ordered = ordering.sort_groups(
            list(groups.values()),
            order=settings.sort_order,
            installing=lambda g: self._rank(g, lib)[0],
            awaiting=lambda g: self._rank(g, lib)[1],
            installed=lambda g: self._rank(g, lib)[2],
            played=lambda g: ordering.last_played(g, played),
            last_played_first=settings.sort_last_played,
            installed_first=settings.sort_installed_first,
            cached_first=settings.sort_cached_first,
        )
        self._ranks = {id(g): self._rank(g, lib) for g in ordered}

        for group in ordered:
            item = QListWidgetItem()
            self._fill_item(item, group, lib)
            self.grid.addItem(item)
            for member in group.members:
                self.items[member["id"]] = item
            if item.data(Qt.UserRole) == current or any(m["id"] == current for m in group.members):
                self.grid.setCurrentItem(item)
        if not self.grid.currentItem() and self.grid.count():
            self.grid.setCurrentRow(0)
        self.update_active()


class MainWindow(QMainWindow):
    """One window, a stack of pages. Back (button, Esc or gamepad B) pops the
    stack; installs run on worker threads, so they continue while navigating."""

    steam_changed = Signal()  # MOG Client was added to or taken out of Steam's library (or the request was changed)

    def __init__(self, app: App):
        super().__init__()
        self.app = app
        self.setWindowTitle("MOG")
        self.setWindowIcon(QIcon(str(ASSETS / "icon.png")))
        self.resize(1320, 800)
        self.back_btn = QPushButton("< Back")
        self.back_btn.clicked.connect(self.back)
        self.title = ElidedLabel()
        self.title.setStyleSheet("font-size: 24px; font-weight: bold;")
        self.logo = QLabel()
        self.logo.setPixmap(asset_pixmap("title.png", 44))
        self.search = SearchBox()
        self.search.setPlaceholderText("Search")
        self.search.textChanged.connect(self.refresh_items)
        # Who is signed in, with their picture, as on MOG-Server; the unread notifications count on its corner.
        self.user_btn = BadgeButton(app.settings.user)
        self.user_btn.setObjectName("userButton")
        self.user_btn.setIcon(avatar_icon(None, app.settings.user))
        self.user_btn.setIconSize(QSize(28, 28))
        self.user_btn.setToolTip("Settings, notifications, refresh and sign out")
        self.user_btn.setAccessibleName("Account")
        self.user_btn.clicked.connect(self.open_user_menu)
        self.user_btn.setVisible(bool(app.settings.user))
        # Next to the account: MOG Server cannot be reached (or the user chose to work without it).
        self.offline_badge = QLabel("Offline mode")
        self.offline_badge.setObjectName("offlineBadge")
        self.offline_badge.setVisible(False)
        self.user_menu = QMenu(self)
        self.user_menu.addAction("Settings", self.open_settings)
        self.notifications_action = self.user_menu.addAction("Notifications", self.open_notifications)
        self.user_menu.addAction("Refresh library", lambda: self.app.refresh())
        self.user_menu.addAction("Add local game", self.importing_start)
        self.offline_action = self.user_menu.addAction("Go offline", self.toggle_offline)
        self.user_menu.addSeparator()
        self.user_menu.addAction("About", self.open_about)
        self.user_menu.addSeparator()
        self.user_menu.addAction("Sign out", self.sign_out)
        self.notifications: list[dict] = []  # what the list shows: this client's own notices, then the server's
        self.server_notifications: list[dict] = []
        self.local_notifications: list[dict] = []  # notices the server could not keep (an older one), lost with the session
        self._server_unread = 0
        self.seen_notification_id: int | None = None
        self._resumed = False  # what was running when the client last closed is carried on once, at the first list
        top = QHBoxLayout()
        top.addWidget(self.back_btn)
        top.addWidget(self.logo)
        top.addWidget(self.title)
        top.addWidget(self.search, 1)
        top.addStretch(1)
        top.addWidget(self.offline_badge)
        top.addWidget(self.user_btn)
        top.setContentsMargins(0, 0, 0, 0)
        self.top_bar = QWidget()  # a height of its own: swapping the logo for the title must not move the page below
        self.top_bar.setLayout(top)
        self.top_bar.setFixedHeight(TOP_BAR_HEIGHT)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)  # a page's own minimum never keeps the window from shrinking
        self.library = LibraryPage(self)
        self.stack.addWidget(self.library)
        self.history: list[Page] = [self.library]
        self.game_pages: dict[int, GamePage] = {}
        self.legend = QLabel()
        self.legend.setAlignment(Qt.AlignCenter)
        self.legend.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # never makes the window wider
        self.pad_family: str | None = None
        self.input_mode = "pad"  # which guide to show while a controller is connected: it follows the last device used
        QApplication.instance().installEventFilter(InputWatcher(self.set_input_mode, self))
        self._pending_link: str | None = None  # a mog:// link that arrived before the games were loaded
        self._link_refreshed_for: str | None = None  # the link the games were reloaded for, once
        central = QWidget()
        lay = QVBoxLayout(central)
        lay.addWidget(self.top_bar)
        lay.addWidget(self.stack, 1)
        lay.addWidget(self.legend)
        self.setCentralWidget(central)
        self.playing = PlayingOverlay(central, suspended=lambda: self.overlay.isVisible())
        self.playing.changed.connect(self.refresh_legend)
        self.playing.stop_clicked.connect(self.stop_playing)
        self.busy = BusyOverlay(central, suspended=lambda: self.overlay.isVisible())
        self.busy.changed.connect(self.refresh_legend)
        self.playing.ended.connect(self.refocus_page)
        self.busy.ended.connect(self.refocus_page)
        QApplication.instance().focusChanged.connect(lambda *_: self.refresh_legend())  # Options shows once the grid has a game
        self.modal = ModalHost(
            central, suspended=lambda: self.overlay.isVisible() or self.playing.isVisible() or self.busy.isVisible()
        )  # a modal page's card, under any message
        self.modal.dismissed.connect(self.back)
        self.overlay = MessageOverlay(central)  # created last: a message is shown over everything
        self.overlay.changed.connect(self.refresh_legend)
        self.overlay.closed.connect(lambda restored: None if restored else self.refocus_page())
        self.covers: dict[int, QPixmap] = {}
        self.icons: dict[int, QPixmap] = {}
        self.icon_art: dict[int, QPixmap] = {}
        b = app.bridge
        b.call.connect(lambda fn: fn())
        self._steam_settled = False
        self._adopting = False  # the install folders are being looked at for games with no record
        self._playing = None
        self.saves = SaveSync(self)
        self.importing = ImportFlow(self)
        self.external_saves = ExternalSaves(self)
        self.define_saves = DefineSaves(self)
        self.sounds = SoundPlayer(lambda: app.settings.sounds)
        self.nav_sounds = NavigationSounds(self.sounds)
        QApplication.instance().installEventFilter(self.nav_sounds)
        QApplication.instance().installEventFilter(self)  # Up from the first entry of a card: see eventFilter
        QApplication.instance().aboutToQuit.connect(self.sounds.close)
        b.games.connect(self.set_games)
        b.error.connect(self._on_error)
        b.message.connect(lambda level, text: self.message(text, level))  # the signal says level first
        b.note.connect(self.notify)
        b.cover.connect(self.set_cover)
        b.icon.connect(self.set_icon)
        b.user.connect(self.set_user)
        b.activity.connect(self.library.update_active)
        b.finished.connect(lambda *_: self.refresh_items())
        b.progress.connect(lambda gid, *_: self.library.queue_label(gid))
        b.pad.connect(self.on_pad_event)
        b.pad_connected.connect(self.set_pad)
        b.update_checked.connect(self.on_update_checked)
        b.notifications.connect(self.on_notifications)
        b.libraries.connect(self.library.set_libraries)
        b.connectivity.connect(self.on_connectivity)
        b.offline_shown.connect(lambda: self.library.show_loading(False))
        b.back_online.connect(self.on_back_online)
        b.relinked.connect(self.on_relinked)
        b.adopted.connect(self.on_adopted)
        self.notif_timer = QTimer(self)
        self.notif_timer.timeout.connect(app.poll_notifications)
        self.notif_timer.start(15000)
        self.osk = osk.OnScreenKeyboard(self.open_keyboard)
        self._add_shortcuts()
        self.pad_stop = gamepad.start(b.pad.emit, b.pad_connected.emit)
        self.library.show_loading(app.settings.configured)
        self._show_snapshot()
        self.library_timer = QTimer(self)
        self.library_timer.timeout.connect(app.poll_library)
        self.library_timer.start(20000)
        self.recover_timer = QTimer(self)  # while MOG Server is out of reach: is it back? (never when offline is by choice)
        self.recover_timer.timeout.connect(self.look_for_server)
        self.recover_timer.start(RECOVER_EVERY_MS)
        self._update_offline_ui()
        self._show(self.library)

    def _update_offline_ui(self) -> None:
        offline = connectivity.is_offline() and self.app.settings.configured
        forced = connectivity.forced()
        self.offline_badge.setVisible(offline)
        if forced:
            self.offline_badge.setToolTip("Offline mode, turned on by you: MOG Server is not asked for anything. Go online in the account menu.")
        elif connectivity.state() == connectivity.NO_INTERNET:
            self.offline_badge.setToolTip("There is no internet connection. MOG looks again now and then.")
        else:
            self.offline_badge.setToolTip("MOG Server cannot be reached. MOG looks again now and then.")
        self.offline_action.setText("Go online" if connectivity.is_offline() else "Go offline")
        self.offline_action.setVisible(self.app.settings.configured)

    def on_connectivity(self, _state: str, _forced: bool) -> None:
        self._update_offline_ui()
        if connectivity.is_offline() and not connectivity.forced() and not self.app._confirmed_offline:
            self.app.check_connection()  # a request failed: is the server really out of reach?

    def look_for_server(self) -> None:
        if connectivity.is_offline() and not connectivity.forced():
            self.app.check_connection()

    def toggle_offline(self) -> None:
        if connectivity.is_offline() and not connectivity.forced():  # offline on its own: look for the server now, not in 30 seconds
            self.message("Looking for MOG Server...", "info")
            self.app.check_connection(
                lambda offline: self.message("MOG Server cannot be reached: staying in Offline mode", "warning") if offline else None
            )
            return
        going_offline = not connectivity.forced()
        self.app.set_offline_forced(going_offline)
        self.message(
            "Offline mode: MOG Server is not asked for anything until you go online again."
            if going_offline
            else "Going online: looking for MOG Server...",
            "info",
        )

    def on_relinked(self, names: list) -> None:
        """Games found again in the folder they were moved to: their cards are no longer greyed, their entries are written."""
        self.library.update_presence()
        page = self.current_page()
        if isinstance(page, GamePage):
            page.rebuild()
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        library = load_library()
        choose = [r.name for r in library.values() if r.name in names and r.state == "awaiting_executable"]
        text = f"Found again in their new folder: {shown}"
        if choose:  # the program they started is not there any more
            text += f". Open {', '.join(choose[:3])} to choose its executable again."
        self.message(text, "info")

    def on_adopted(self, names: list) -> None:
        """Games found in an install folder and taken into the library: they wait for their executable, as after an install."""
        self.refresh_items()
        page = self.current_page()
        if isinstance(page, GamePage):
            page.rebuild()
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        self.message(f"Found in your game folders: {shown}. Open each to choose its executable.", "info")

    def on_back_online(self) -> None:
        """MOG Server answers again: take up what waited for it."""
        self.notify("MOG Server is reachable again")
        self.app.refresh()
        self.app.poll_notifications()
        self.saves.back_online()

    def _show_snapshot(self) -> None:
        """What the server last sent, so the window shows the library and the user at once, before the real list
        arrives (and is the same when nothing changed)."""
        settings = self.app.settings
        if not settings.configured:
            return
        games, libraries = snapshot.load_library(settings.base)
        if games:
            self.app.set_games(games)
            self.library.set_libraries(libraries)
            self.library.show_loading(False)
            self.refresh_items()
            self.app.load_cached_covers(list(self.app.games.values()))  # the external games too, whose covers are not the server's
        user = snapshot.load_user(settings.base)
        if user:
            self.set_user(*user)
        kept = snapshot.load_notifications(settings.base)
        if kept:
            self._show_notifications(kept)  # shown, not announced: the first real answer settles what is new

    def closeEvent(self, e):
        self.pad_stop.set()
        self.sounds.close()
        super().closeEvent(e)

    def current_page(self) -> Page:
        return self.history[-1]

    def _show(self, page: Page) -> None:
        # Nothing is drawn while the window changes page and the layouts settle: one paint at the end, not a few
        # in different sizes (a window manager that resizes as it goes made the page seem to zoom twice).
        central = self.centralWidget()
        central.setUpdatesEnabled(False)
        try:
            self._switch_to(page)
        finally:
            QTimer.singleShot(0, lambda: central.setUpdatesEnabled(True))

    def raise_layers(self) -> None:
        """What is laid over the pages stays over them, in this order: showing a modal page raises its card, which would
        otherwise cover a message that is up (the one a Proton or winetricks change gives while its menu closes)."""
        for layer in (self.playing, self.busy, self.overlay):
            if layer.isVisible():
                layer.raise_()

    def _switch_to(self, page: Page) -> None:
        # A modal page is drawn over the nearest page that is not one, which is the one the window's header is for.
        base = next(p for p in reversed(self.history) if not p.modal) if page.modal else page
        self.stack.setCurrentWidget(base)
        if page.modal:
            self.modal.show_page(page, page.title, back=len(self.history) >= 2 and self.history[-2].modal)
        else:
            self.modal.hide_page()
        self.raise_layers()
        page, shown = base, page
        on_library = page is self.library
        self.back_btn.setVisible(not on_library)
        self.search.setVisible(page.searchable)
        self.user_btn.setVisible(bool(self.app.settings.user) and (on_library or isinstance(page, GamePage)))
        self.logo.setVisible(on_library)
        self.title.setVisible(not on_library)
        self.title.setText(page.title)
        self.refresh_legend()
        if isinstance(shown, GamePage):
            ActivateOnEnter.page_entered()
        shown.focus_default()

    def push(self, page: Page) -> None:
        if not page.modal and self.stack.indexOf(page) < 0:
            self.stack.addWidget(page)
        self.history.append(page)
        self._show(page)

    def back(self) -> None:
        if len(self.history) <= 1:
            return
        page = self.history.pop()
        if page.modal:
            self.modal.release(page)
            page.deleteLater()
            if isinstance(page, ConfirmPage) and not page.yes_pressed and page.on_cancel is not None:
                page.on_cancel()
        elif not isinstance(page, GamePage):
            self.stack.removeWidget(page)
            page.deleteLater()
        self._show(self.history[-1])
        self.refresh_items()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if self.overlay.showing or self.playing.showing or self.busy.showing:
            return
        if e.key() == Qt.Key_Escape:
            if self.current_page() is self.library and self.library.sidebar.isVisibleTo(self.library):
                if self.library.focus_in_sidebar():
                    self.library.grid.setFocus()  # Back from the sidebar is back to the games
                else:
                    self.library.toggle_sidebar()  # from the games it closes the sidebar before it would leave the library
            else:
                self.back()
        else:
            super().keyPressEvent(e)

    def notify(self, text: str, level: str = "info") -> None:
        """Something worth keeping but not worth interrupting for: it goes to the log."""
        getattr(logstore, "warning" if level == "warning" else "error" if level == "error" else "info")(text)

    def cover_for(self, game_id: int) -> QPixmap:
        """The game's cover, or the grey controller with the game's title while it has none (or it has not come yet)."""
        if cover := self.covers.get(game_id):
            return cover
        rec = load_library().get(game_id)
        name = (self.app.games.get(game_id) or {}).get("name") or (rec.name if rec else "")
        return cover_placeholder(COVER_SIZE, name)

    def message(
        self, text: str, level: str = "error", game_id: int | None = None,
        action: tuple[str, Callable[[], None]] | None = None, keep: bool = True,
    ) -> None:
        """The one way to tell the user something: a message laid over the window until OK is pressed (with the
        option to act on it, when `action` is given), kept in the log and listed in the notifications. `keep=False`
        for what is not worth a line in the notifications."""
        self.notify(text, level)
        picture = (self.icon_art.get(game_id) or self.icons.get(game_id) or self.cover_for(game_id)) if game_id is not None else None
        self.overlay.show_message(text, level, action, picture)
        if keep:
            self._keep_message(text, level, game_id)

    def _keep_message(self, text: str, level: str, game_id: int | None) -> None:
        if self.local_notifications and self.local_notifications[0]["title"] == text and not self.local_notifications[0]["read"]:
            return  # the same thing said again before it was read
        title = text if len(text) <= 90 and "\n" not in text else text.split("\n")[0][:90].rstrip(".")
        self.add_local_notification(f"client_{level}", title, text if text != title else None, game_id, log=False)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.modal.fit_to_parent()
        self.overlay.fit_to_parent()
        self.playing.fit_to_parent()
        self.busy.fit_to_parent()
        self.refresh_legend()  # its size follows the window

    def refresh_tasks(self) -> None:
        """The sidebar's list of what is going on, after a task started, moved on or ended."""
        self.library.update_active()

    def show_busy(self, title: str, name: str, game_id: int | None = None, on_cancel=None) -> None:
        """Cover the window with what is under way (a restore, a backup). Cancel is offered when `on_cancel` is."""
        if getattr(self, "_busy_cancel", None) is not None:
            self.busy.cancel_clicked.disconnect(self._busy_cancel)
            self._busy_cancel = None
        if on_cancel is not None:
            self._busy_cancel = lambda: (self.busy.cancelling(), on_cancel())
            self.busy.cancel_clicked.connect(self._busy_cancel)
        self.busy.show_busy(title, name, self.cover_for(game_id) if game_id is not None else None, on_cancel is not None)

    def busy_progress(self, done: int, total: int, detail: str | None = None) -> None:
        self.busy.set_progress(done, total, detail)

    def busy_waiting(self, detail: str) -> None:
        self.busy.set_waiting(detail)

    def hide_busy(self) -> None:
        self.busy.end()

    def choose(
        self, title: str, text: str, options: list, on_choose, skip: str | None = None, game: int | None = None,
    ) -> None:
        self.push(ChoicePage(self, title, text, options, on_choose, skip, game))

    def install_proton_build(self, name: str, on_done=None) -> None:
        """Download the Proton-GE or UMU-Proton release `name` into the folder every launcher looks in, with a bar over the
        window; `on_done(name)` runs once it is there (at once when it already is)."""
        if name in list_proton_builds():
            if on_done:
                on_done(name)
            return
        if not connectivity.internet_ok():
            self.message(f"There is no internet connection: {name} cannot be downloaded now", "warning")
            return
        self.show_busy("Downloading", name)
        last = [0.0]

        def progress(done: int, total: int) -> None:
            now = time.monotonic()
            if now - last[0] >= BUSY_EVERY or done >= total:
                last[0] = now
                self.app.bridge.call.emit(lambda: self.busy_progress(done, total, size_text(done, total)))

        def finished(error: str | None) -> None:
            self.hide_busy()
            if error:
                self.message(f"Could not fetch {name}: {error}", "error")
                return
            self.message(f"{name} is installed", "info")
            if on_done:
                on_done(name)

        def work() -> None:
            protondl.install(name, proton_install_root(), on_progress=progress)
            self.app.bridge.call.emit(lambda: finished(None))

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.call.emit(lambda: finished(m)))

    def choose_proton_build(self, on_installed) -> None:
        """The list of every Proton-GE and UMU-Proton release (all the minor versions), newest first. The one picked is installed
        when this device lacks it, and `on_installed(name)` follows."""

        if getattr(self, "_looking_up_versions", False):
            return  # a second press while the first is still asking GitHub
        self._looking_up_versions = True
        self.show_busy("Looking up versions", "Proton-GE and UMU-Proton")  # the first time it takes a few requests
        self.busy_waiting("Asking GitHub...")

        def pick(name: str) -> None:
            self.install_proton_build(name, on_installed)

        def shown(options: list) -> None:
            self._looking_up_versions = False
            self.hide_busy()
            self.choose(
                "All versions",
                "Every Proton-GE and UMU-Proton release. One that is not on this device is downloaded when you pick it.",
                options,
                pick,
            )

        def failed(message: str) -> None:
            self._looking_up_versions = False
            self.hide_busy()
            self.message(message, "error")

        def work() -> None:
            names = protonge.every(data_dir() / "proton-all.json", proton_fetch)
            here = list_proton_builds()
            options = [(f"{name}   (installed)" if name in here else name, name) for name in reversed(names)]
            self.app.bridge.call.emit(lambda: shown(options))

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.call.emit(lambda: failed(m)))

    def pick_copy(self, rec: InstalledGame, title: str, on_pick, with_all: bool = False) -> None:
        """Ask which of a game's copies an action is about (the one in use first); `on_pick` gets the folder, or None for "All of
        them" when `with_all`. A game with one folder is not asked."""
        folders = [rec.install_dir, *rec.copies]
        options = [(folder + ("  (in use)" if folder == rec.install_dir else ""), folder) for folder in folders]
        if with_all:
            options.append((f"All {len(folders)} copies", None))
        self.choose(title, f"{rec.name} is in {len(folders)} folders.", options, on_pick, game=rec.game_id)

    def checklist(self, title: str, text: str, items: list, on_done, exclusive=None, extra=None, search=False) -> None:
        self.push(ChecklistPage(self, title, text, items, on_done, exclusive, extra, search))

    def browse_folder(self, start: Path, on_pick, text: str = "") -> None:
        self.push(BrowsePage(self, start, on_pick, folders=True, text=text))

    def browse_any(self, start: Path, on_pick, text: str = "") -> None:
        self.push(BrowsePage(self, start, on_pick, anything=True, text=text))

    def show_define_saves(self, flow, rec: InstalledGame, ctx, rules) -> None:
        self.push(DefineSavesPage(self, flow, rec, ctx, rules))

    def show_save_files(self, flow, rec: InstalledGame, ctx, version: dict, rules, parent=None) -> None:
        self.push(SaveFilesPage(self, flow, rec, ctx, version, rules, parent))

    def ask_text(self, title: str, text: str, default: str, on_done) -> None:
        self.push(NamePage(self, title, text, default, on_done))

    def importing_start(self) -> None:
        self.importing.start()

    def ask(
        self, text: str, on_yes, on_no=None, danger: bool = False, yes_default: bool = False, game: int | None = None,
        on_cancel=None, rich: bool = False,
    ) -> None:
        """A yes/no question; `game` (an id) puts that game's icon and name above it. `on_cancel` runs when it closes
        without a Yes, however it was closed. `rich`: the text is HTML (what is not ours goes through `html.escape`)."""

        def no():
            if on_no:
                on_no()

        page = ConfirmPage(self, text, on_yes, danger=danger, yes_default=yes_default, game=game, rich=rich)
        page.on_cancel = on_cancel
        page.no.clicked.connect(no)
        self.push(page)

    def install_game(
        self, game: dict, installer: dict | None = None, then=None, extract: bool = False, steps: list[dict] | None = None
    ) -> None:
        """Start installing `game`. One that was begun carries on where it is (its drive has to be back); a new
        one goes into the first install folder that is connected and has room, and when an earlier folder is
        full the user is asked, folder by folder, before it goes into a later one. `then` runs once started."""
        gid = game["id"]
        if gid in self.app.installs:
            return
        rec = load_library().get(gid)
        if rec and not installdirs.resumable(rec):
            self.message(f"{rec.name} was being installed in {rec.install_dir}, which is not available now. Connect it and try again.")
            return

        def go(root: Path | None = None, extract: bool | None = None, confirmed: bool = False) -> None:
            def start() -> None:
                if steps:
                    self.app.start_install(game, installer, root, extract, steps)
                else:
                    self.app.start_install(game, installer, root, extract)
                if then:
                    then()

            # `confirmed`: the person was just asked about this folder's room (see `_place`), once is enough.
            start() if confirmed else self._check_space(game, installer, root, start)

        if rec and rec.extract_only:
            go()  # decided when it began
            return

        def place(extract: bool) -> None:
            self._place(game, self.app.sizes.get(gid) or 0, lambda root=None, confirmed=False: go(root, extract, confirmed))

        def size_then_place(extract: bool) -> None:
            if gid in self.app.sizes:
                place(extract)
                return

            def ask_size() -> None:
                size = self.app.client().game_size(gid)
                if size is not None:
                    self.app.sizes[gid] = size
                self.app.bridge.call.emit(lambda: place(extract))

            self.app.run_bg(ask_size, on_error=lambda _m: self.app.bridge.call.emit(lambda: place(extract)))

        if extract:  # asked for in the picker: nothing left to ask
            go(None, True) if rec else size_then_place(True)
            return
        if steps:  # a chain of installers chosen in the picker: nothing to extract, nothing left to ask
            go(None, False) if rec else size_then_place(False)
            return
        proceed = (lambda extract: go(None, extract)) if rec else size_then_place
        if game.get("installed"):  # the server's finished install is streamed as it is: nothing to ask
            proceed(None)
            return
        # A game that was begun is asked too when its session is not running (an attempt that failed
        # leaves its record behind, and starting it again would only fail the same way).
        self._ask_extraction(game, installer, proceed)

    def _check_space(self, game: dict, installer: dict | None, root: Path | None, start) -> None:
        """Before an install starts or resumes: when the disk it goes to is estimated too small (see `spacecheck`), say
        so and let the person go on anyway or not. The look never gets in the way: when it fails the install starts."""
        gid = game["id"]
        rec = load_library().get(gid)
        folder = Path(rec.files_dir or rec.install_dir) if rec else (root or installdirs.default_root(self.app.settings))

        def work() -> None:
            found = spacecheck.check(self.app.client(), gid, folder, installer)
            self.app.bridge.call.emit(lambda: self._space_answer(game, folder, found, start))

        self.app.run_bg(work, on_error=lambda _m: self.app.bridge.call.emit(start))

    def _space_answer(self, game: dict, folder: Path, found, start) -> None:
        if found is None:
            start()
            return
        have = f" ({fmt_bytes(found.have)} of it already downloaded)" if found.have else ""
        if found.basis == spacecheck.BASIS_CACHE:
            what = f"{game['name']} takes {fmt_bytes(found.needed)}{have}"
        else:
            what = f"The installer of {game['name']} weighs {fmt_bytes(found.needed)}{have}, and the installed game is usually larger"
        self.ask(
            f"{what}, but {folder} has only {fmt_bytes(found.free)} free. The install will stop when the disk is full "
            "and go on once there is room. Continue anyway?",
            start,
            game=game["id"],
        )

    def _ask_extraction(self, game: dict, installer: dict | None, proceed) -> None:
        """A game that is an archive with no installer in it (one that needs none) can be extracted as it is and
        taken as the install, nothing run. The server says whether an archive looks like that; when it does the user
        is asked, and `proceed(extract)` goes on with their answer. The lookup never gets in the way: when it fails
        the install goes on as usual."""

        def work() -> None:
            client = self.app.client()
            try:
                session = client.get_session(game["id"]) or {}
            except Exception:  # noqa: BLE001 - no session, or the server cannot say: look at the archive
                session = {}
            # A session that is running, or finished, already settled how this game is installed.
            live = session.get("state") in ("detecting", "queued", "installing", "streaming", "done")
            name = None if live else client.portable_archive(game["id"], installer)
            self.app.bridge.call.emit(lambda: self._extraction_answer(name, proceed))

        self.app.run_bg(work, on_error=lambda _m: self.app.bridge.call.emit(lambda: proceed(None)))

    def _extraction_answer(self, name: str | None, proceed) -> None:
        if name is None:
            proceed(None)  # nothing was asked: the server decides, and extracts an archive with no installer in it
            return
        self.ask(
            f"No installer was found in {name}: it looks like a game that needs none. Extract its contents and use "
            "them as they are? Yes unpacks them as the install, with nothing run. No still tries to install it "
            "by running what it finds inside.",
            lambda: proceed(True),
            lambda: proceed(False),
        )

    def _place(self, game: dict, needed: int, go) -> None:
        plan = installdirs.choose(self.app.settings.install_roots, needed)
        for slot in plan.slots:
            logstore.info(f"Install folder {slot.path}: {slot.state}, {fmt_bytes(slot.free)} free, {game['name']} needs about {fmt_bytes(needed)}")
        ready = plan.ready
        if not ready:
            full = [slot for slot in plan.slots if slot.state == "full"]
            if not full:
                self.message(
                    f"No install folder is available for {game['name']}. Connect a drive or add a folder in Settings."
                )
                return
            # The figure is the size of the game's whole folder on the server (every installer, version and extra),
            # which can be well above what this install writes, so a folder that looks too small is offered anyway.
            best = max(full, key=lambda slot: slot.free)
            self.ask(
                f"{game['name']} takes about {fmt_bytes(needed)} on the server (all of its folder), and {best.path} has "
                f"{fmt_bytes(best.free)} free. The install itself may need less. Install it there anyway?",
                lambda: go(best.path, confirmed=True),
                game=game["id"],
            )
            return
        full = plan.blocked_by
        if full is None:
            go(ready[0].path)
            return

        def offer(i: int) -> None:
            slot = ready[i]
            lead = (
                f"{full.path} has {fmt_bytes(full.free)} free and {game['name']} needs {fmt_bytes(needed)}. "
                if i == 0
                else ""
            )
            self.ask(
                f"{lead}Install it in {slot.path} instead? ({fmt_bytes(slot.free)} free)",
                lambda: go(slot.path),
                (lambda: offer(i + 1)) if i + 1 < len(ready) else None,
                game=game["id"],
            )

        offer(0)

    def on_update_checked(self, info, error: str, manual: bool) -> None:
        if error and not manual:
            self.notify(f"Update check failed: {error}", "warning")
        if info is None:
            return
        self.ask(
            f"MOG {info.version} is available (you have {__version__}). Update now? The app restarts when done.",
            lambda: self.push(UpdatePage(self, info)),
            yes_default=True,
        )

    def _shortcut_menu(self) -> None:
        page = self.current_page()
        if page is self.library or isinstance(page, (GamePage, UserMenuPage)):
            self.open_menu()

    def _add_shortcuts(self) -> None:
        def on_library(action):
            return lambda: action() if self.current_page() is self.library else None

        for keys, action in (
            ("F5", self.app.refresh),
            ("Ctrl+F", self.search.setFocus),
            ("Ctrl+B", self.library.toggle_sidebar),
            ("Ctrl+Backspace", self.search.clear),
            ("Ctrl+N", self.open_notifications),
        ):
            QShortcut(QKeySequence(keys), self, on_library(action))
        QShortcut(QKeySequence("Ctrl+,"), self, self._shortcut_menu)
        QShortcut(QKeySequence("Ctrl+Q"), self, self.quit_app)
        QShortcut(QKeySequence("Ctrl+U"), self, self._shortcut_menu)

    def set_pad(self, connected: bool, family: str) -> None:
        self.pad_family = family if connected else None
        self.refresh_legend()

    def set_input_mode(self, mode: str) -> None:
        """The last thing pressed was a controller button ("pad") or a keyboard key ("keys"): the guide follows."""
        if mode != self.input_mode:
            self.input_mode = mode
            self.refresh_legend()

    def legend_family(self) -> str | None:
        """The controller's family while one is connected and was the last thing used, None for the keyboard's guide."""
        return self.pad_family if self.input_mode == "pad" else None

    def refresh_legend(self) -> None:
        """The controller's guide while one is connected and in use, the keyboard's otherwise."""
        context = self.legend_context()
        family = self.legend_family()
        height, entries = legend.fit(context, family, legend.icon_height_for(self.height()), int(self.width() * 0.96))
        self.legend.setStyleSheet(f"color: #9aa3b0; font-size: {legend.font_px_for(height)}px;")
        self.legend.setText(legend.render(context, family, height, entries))
        self.legend.setVisible(True)

    def legend_context(self) -> str:
        page = self.current_page()
        if self.overlay.showing:
            return legend.MESSAGE
        if self.playing.showing:
            return legend.PLAYING
        if self.busy.showing:
            return legend.BUSY
        if isinstance(page, KeyboardPage):
            return legend.TYPING
        if isinstance(page, NotificationsPage):
            return legend.INBOX
        if isinstance(page, SettingsPage):
            return legend.LOGS if page.tabs.currentWidget() is page.logview else legend.SETTINGS
        if page is self.library:
            game = self.library.selected_game() is not None
            if self.library.sidebar.isVisibleTo(self.library):
                return legend.LIBRARY_GAME if game else legend.LIBRARY
            return legend.LIBRARY_ALONE_GAME if game else legend.LIBRARY_ALONE
        return legend.PAGE

    def open_keyboard(self, target: QWidget) -> None:
        if not isinstance(self.current_page(), KeyboardPage):
            self.push(KeyboardPage(self, target))

    def quit_app(self) -> None:
        if self.app.installs:
            self.ask(
                "An install is still running. Quit anyway? Downloaded files are kept for a later resume.",
                self.close,
                danger=True,
            )
        else:
            self.close()

    def refocus_page(self) -> None:
        """An overlay that held the focus is gone (the game ended, the backup is done, a message was read): the page gets
        its default control back, Play on a game's page, instead of nothing having the focus."""
        if self.overlay.showing or self.playing.showing or self.busy.showing:
            return  # what is still over the page has the focus
        self.current_page().focus_default()

    def on_pad_event(self, name: str) -> None:
        """What the pad reader reports. It reads the device whatever window has the focus, so while a
        game (or anything else) is in front these presses are not ours: ignoring them keeps the menus
        from reacting, and from making sounds, to someone playing."""
        if QApplication.activeWindow() is None:
            return
        self.set_input_mode("pad")
        self.on_pad(name)

    def on_pad(self, name: str) -> None:
        if self.overlay.showing and name != gamepad.QUIT:
            # A message is up: A and B answer it, nothing else reaches the page underneath.
            if name == gamepad.ACCEPT:
                self.overlay.accept()
            elif name == gamepad.BACK:
                self.overlay.dismiss()
            return
        if self.busy.showing and name != gamepad.QUIT:
            # Something is under way: A and B cancel it, nothing else reaches the page underneath.
            if name in (gamepad.ACCEPT, gamepad.BACK) and self.busy.cancel_button.isEnabled():
                self.busy.cancel_button.click()
            return
        if self.playing.showing and name != gamepad.QUIT:
            # A game is running: A stops it, nothing else reaches the page underneath.
            if name == gamepad.ACCEPT:
                self.playing.stop_button.click()
            return
        if name in (gamepad.UP, gamepad.DOWN, gamepad.LEFT, gamepad.RIGHT, gamepad.PAGE_PREV, gamepad.PAGE_NEXT):
            self.sounds.play(NAVIGATE)
        amount = gamepad.scroll_amount(name)
        if amount is not None:
            self._scroll(amount)
            return
        if self.osk.steam_visible:
            # Steam's keyboard owns the controller while it is up; B dismisses it.
            if name == gamepad.BACK:
                self.osk.hide_steam()
            return
        if name == gamepad.ACCEPT and self.osk.enabled and osk.is_text_input(QApplication.focusWidget()):
            self.osk.request(QApplication.focusWidget())
            return
        if name == gamepad.QUIT:
            self.quit_app()
            return
        page = self.current_page()
        if isinstance(page, KeyboardPage):
            if name == gamepad.PAGE_PREV:
                page.move_cursor(-1)
            elif name == gamepad.PAGE_NEXT:
                page.move_cursor(1)
            elif name == gamepad.TRIGGER_R:
                page.press(keyboard.DONE)
            elif name == gamepad.REFRESH:
                page.press(keyboard.BACKSPACE)
            elif name == gamepad.SEARCH:
                page.press(keyboard.SPACE)
            else:
                self._post_key(name)
            return
        if isinstance(page, NotificationsPage) and name == gamepad.REFRESH:
            page.delete_current()
            return
        if isinstance(page, (SettingsPage, AboutPage)) and name in (gamepad.PAGE_PREV, gamepad.PAGE_NEXT):
            page.switch_tab(-1 if name == gamepad.PAGE_PREV else 1)  # L1/R1 only: the triggers are not tab keys
            page.focus_default()  # the first entry of the new tab, wherever the focus was (even on the tab bar)
            self.sounds.play(NAVIGATE)
            return
        if name == gamepad.TRIGGER_L:
            if page is self.library:
                self.library.cycle_sidebar()
            return
        if name == gamepad.TRIGGER_R:
            if page is self.library:
                if self.library.focus_in_sidebar():
                    self.library.grid.setFocus()  # R2 from the sidebar is over to the games, which leaves the sidebar open
                else:
                    self.search.clear()
            return
        if name in (gamepad.REFRESH, gamepad.SEARCH):
            if self.current_page() is self.library:
                if name == gamepad.REFRESH:
                    self.app.refresh()
                else:
                    self.search.setFocus()
                    if self.osk.enabled:
                        self.osk.request(self.search)
            return
        if name == gamepad.ACCOUNT and page is self.library and (gid := self.library.selected_game()) is not None:
            self.open_game_options(gid)  # Select on a game in the list is its Options; elsewhere it is the user menu
            return
        if name in (gamepad.MENU, gamepad.ACCOUNT):  # Start, and Select as well: the user menu
            if page is self.library or isinstance(page, (GamePage, UserMenuPage)):
                self.open_menu()
            return
        popup = QApplication.activePopupWidget()
        focus = QApplication.focusWidget()
        if popup is None and isinstance(page, SettingsPage) and name in (gamepad.UP, gamepad.DOWN):
            if page.navigate(name == gamepad.DOWN):
                return
        if popup is None and focus is not None:
            if name in (gamepad.UP, gamepad.DOWN) and isinstance(focus, (QLineEdit, QComboBox, QPlainTextEdit)):
                # These widgets swallow Up/Down, so the pad would be stuck on them.
                focus.focusNextPrevChild(name == gamepad.DOWN)
                return
            if name == gamepad.ACCEPT and isinstance(focus, QComboBox):
                focus.showPopup()
                return
            if name == gamepad.ACCEPT and isinstance(focus, QLineEdit):
                focus.focusNextPrevChild(True)
                return
        self._post_key(name)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt's name
        """On a game's page the arrows walk its cover, media and buttons (`GamePage.walk`). Up from the first entry of a card (its list of buttons, as Linux Options is) goes to its last entry, not to the
        card's own buttons below: the keyboard's Up and the pad's, which is posted as the same key."""
        if (
            event.type() == QEvent.KeyPress
            and event.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right)
            and not event.modifiers()
            and not self.modal.showing
            and not (self.overlay.showing or self.playing.showing or self.busy.showing)
            and isinstance(page := self.current_page(), GamePage)
            and obj is QApplication.focusWidget()
            and QApplication.activePopupWidget() is None
            and page.isAncestorOf(obj)
            and page.walk(obj, event.key())
        ):
            return True
        if (
            event.type() == QEvent.KeyPress
            and event.key() == Qt.Key_Up
            and not event.modifiers()
            and self.modal.showing
            and QApplication.activePopupWidget() is None
        ):
            last = self._page_last_control(QApplication.focusWidget())
            if last is not None:
                last.setFocus()
                return True
        return super().eventFilter(obj, event)

    def _page_last_control(self, focus: QWidget | None) -> QWidget | None:
        """With the focus on a button that is the first control of the card's page, its last control; None anywhere
        else (a list or a field keeps Up for itself). The card's own buttons below are left out: Down reaches them."""
        page = self.modal.page
        if focus is None or page is None or not isinstance(focus, QAbstractButton) or not page.isAncestorOf(focus):
            return None

        def control(w: QWidget) -> bool:
            # a card's scroll area is in the chain too, but it holds the controls, it is not one of them
            return w.isVisibleTo(self) and w.isEnabled() and w.focusPolicy() != Qt.NoFocus and not isinstance(w, QScrollArea)

        before = focus.previousInFocusChain()
        first = True
        for _ in range(10000):
            if before is None or before is focus:
                break
            if control(before):
                first = not page.isAncestorOf(before)
                break
            before = before.previousInFocusChain()
        if not first:
            return None
        last, cur = focus, focus
        for _ in range(10000):
            nxt = cur.nextInFocusChain()
            if nxt is None or nxt is focus or not page.isAncestorOf(nxt):
                break
            if control(nxt):
                last = nxt
            cur = nxt
        return last

    def _scroll(self, amount: float) -> None:
        """The right stick: scroll the log in Settings, else the list or text that has the focus."""
        page = self.current_page()
        if isinstance(page, (SettingsPage, AboutPage)) and page.scroll_logs(amount):
            return
        area = QApplication.focusWidget()
        while area is not None and not isinstance(area, QAbstractScrollArea):
            area = area.parentWidget()
        if area is not None:
            bar = area.verticalScrollBar()
            bar.setValue(bar.value() + int(amount * 60))

    def _post_key(self, name: str) -> None:
        key = _KEYS.get(name)
        if key is None:
            return
        popup = QApplication.activePopupWidget()
        if popup is None and name == gamepad.ACCEPT and QApplication.focusWidget() is None:
            self.current_page().focus_default()  # nothing has the focus (a refresh took it): A presses the first control
        # A combo's popup is a frame around the list that has the focus and takes the keys.
        target = (popup.focusWidget() or popup) if popup is not None else (QApplication.focusWidget() or self.current_page())
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            QApplication.postEvent(target, QKeyEvent(kind, key, Qt.NoModifier))

    def open_menu(self) -> None:
        """The user menu as a card, whose first row (Settings) is ready for Enter; the same again closes it. Without a
        signed-in user there is no menu to show, and the key goes straight to Settings so the server can be set up."""
        if isinstance(self.current_page(), UserMenuPage):
            self.back()
        elif self.user_btn.isVisibleTo(self):
            self.push(UserMenuPage(self))
        elif self.current_page() is self.library:
            self.open_settings()

    def open_user_menu(self) -> None:
        """The menu under the user's picture, aligned to the window's right edge; the same again closes it."""
        if not self.user_btn.isVisible():
            return
        if self.user_menu.isVisible():
            self.user_menu.hide()
            return
        self.user_menu.adjustSize()
        corner = self.user_btn.mapToGlobal(QPoint(self.user_btn.width() - self.user_menu.sizeHint().width(), self.user_btn.height()))
        self.user_menu.popup(corner)
        first = self.user_menu.actions()[0]
        self.user_menu.setActiveAction(first)  # Enter (A) takes the first row at once, the arrows move on

    def sign_out(self) -> None:
        settings = self.app.settings
        self.ask(
            f"Sign out of {settings.base}? The saved password is forgotten and the library is emptied; the games "
            "installed here stay where they are.",
            self._signed_out,
        )

    def _signed_out(self) -> None:
        settings = self.app.settings
        settings.password = ""
        save_settings(settings)
        snapshot.forget()
        self.app.set_games([])
        self.library.set_libraries([])
        self.refresh_items()
        self.user_btn.setVisible(False)
        self.offline_badge.setVisible(False)
        self.user_btn.set_count(0)
        self.notify("Signed out")
        self.open_settings()

    def open_settings(self) -> None:
        self.push(SettingsPage(self))

    def open_first_run(self, rerun: bool = False) -> None:
        self.push(FirstRunPage(self, rerun))

    # --- Steam integration ---

    def open_steam_integration(self, then=None) -> None:
        """Ask which Steam accounts MOG and its installed games go into, and bring Steam in line with the answer. `then`
        runs once answered (not when the page is left with Back)."""
        users = selfsteam.users()
        if not users:
            self.message("Steam was not found on this computer.", "warning")
            return
        settings = self.app.settings

        def answered(accounts: list[str] | None) -> None:
            settings.steam_accounts = accounts
            settings.steam_decided = True
            settings.steam_asked_for = __version__
            save_settings(settings)
            self._apply_steam()
            if then:
                then()

        self.push(SteamAccountsPage(self, users, settings.steam_accounts, answered))

    def _apply_steam(self) -> None:
        """Write MOG's own entries and every installed game's shortcuts for the accounts chosen, in the background."""
        settings = self.app.settings

        def work() -> None:
            outcome = selfsteam.apply(settings)
            if settings.configured:
                manager.apply_steam_accounts(selfsteam.accounts(settings), self.app.client(), settings.launcher)
            self.app.bridge.call.emit(lambda: self._steam_applied(outcome))

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.error.emit(f"Steam integration: {m}"))

    def _steam_applied(self, outcome: str) -> None:
        if outcome == "no-steam":
            self.message("Steam was not found on this computer.", "warning")
        elif outcome in ("added", "added-open"):
            self.message("MOG and its games are in your Steam library. Restart Steam to see them.", "info")
        elif selfsteam.accounts(self.app.settings) == []:
            self.message("MOG and its games are out of Steam. If Steam is open, restart it to see that.", "info")
        self.steam_changed.emit()

    def offer_steam_client(self) -> None:
        """After an update (and at the first start with Steam), once per version until answered: ask which accounts."""
        settings = self.app.settings
        if not selfsteam.should_ask(settings, __version__):
            return
        settings.steam_asked_for = __version__
        save_settings(settings)
        self.open_steam_integration()

    def open_about(self, changelog_first: bool = False) -> None:
        self.push(AboutPage(changelog_first))

    def offer_external(self) -> None:
        """Once for each external launcher found on this computer: offer its games as a library. A no is kept (Settings > Library adds it
        later)."""
        settings = self.app.settings
        for launcher in LAUNCHERS.values():
            if settings.external_asked(launcher.key) or settings.external_library(launcher.key) or launcher.find(settings.external_dir(launcher.key)) is None:
                continue
            settings.set_external(launcher.key, asked=True)
            save_settings(settings)
            self.message(
                launcher.offer_text,
                "info",
                action=("Add the library", lambda key=launcher.key: self.use_external(key, True)),
                keep=False,
            )

    def offer_changelog(self) -> None:
        """After an update, once per version: open what changed in it."""
        settings = self.app.settings
        if not changelog.should_show(settings, __version__):
            return
        settings.changelog_seen = __version__
        save_settings(settings)
        self.open_about(changelog_first=True)

    def begin_play(self, rec: InstalledGame, proc, **timing) -> None:
        """A game was started from here: show that it is running, follow it to its end (a launcher that
        failed before the game showed up is reported), then back its saves up."""
        stop = threading.Event()
        self._playing = (rec, proc, stop)
        self.playing.show_game(rec.name, self.cover_for(rec.game_id), "Starting...")
        started_ns = time.time_ns()
        played_at.record(rec.game_id)

        def status(text: str) -> None:
            self.app.bridge.call.emit(lambda: stop.is_set() or self.playing.set_status(text))

        shown = [""]

        def waiting() -> None:
            """Before the game shows up: its prefix is being made by the launcher, then the game itself starts."""
            ready = rec.native or sys.platform == "win32" or any((pfx_dir(rec) / part).exists() for part in ("system.reg", "pfx/system.reg"))
            text = "Starting the game..." if ready else "Setting up the prefix..."
            if text != shown[0]:
                shown[0] = text
                status(text)

        def work() -> None:
            ctx = None
            if sync_enabled(rec, self.app.settings):
                ctx = runner.make_context(rec, self.app.settings, self.app.client(), log=logstore.warning)  # offline: only a machine already known
            recorder = runner.runtime_prefix_recorder(ctx) if ctx and not rec.native else None
            if ctx:
                runner.restore_when_made(ctx, lambda text: self.app.bridge.message.emit("info", text), stop.is_set)
            say = lambda text: logstore.info(f"{rec.name}: {text}")  # noqa: E731
            say("started, watching it until it ends")
            client = self.app.client()

            def ran(began: float, seconds: float) -> None:
                """The game has closed: its time is kept and sent at once, before the saves are backed up (which is not play time)."""
                if playtime.record(rec.game_id, began, seconds):
                    say(f"played for {seconds / 60:.0f} min")
                    group = self.app.group_of.get(rec.game_id)  # every version of the title carries the title's total
                    for known in (group.members if group else [self.app.games.get(rec.game_id)]):
                        if known is not None:  # the page shows it at once; the server's figure comes with the next list of games
                            known["playtime_seconds"] = (known.get("playtime_seconds") or 0) + int(seconds)
                    playtime.send_in_background(client, say=say)

            companion = webgame.Companion(rec, say)  # a browser game: its page opens when it starts and closes before the backup

            def playing() -> None:
                status("Playing")
                companion.start()

            try:
                started = gameplay.watch(
                    Path(rec.install_dir), proc, stop.is_set, on_prefix=recorder, native=rec.native, log=say,
                    on_started=playing, on_wait=waiting, on_session=ran, **timing,
                )
            finally:
                companion.close()
            if not stop.is_set() and (not started or (time.time_ns() - started_ns) / 1e9 < SHORT_RUN):
                say("the game ended within moments: sending the log, if that is allowed")
                logsend.send_for_game(self.app.client(), self.app.settings, rec.game_id)  # a crash at start saves nothing to back up
            if started and ctx:
                self.app.bridge.call.emit(lambda: self._sync_started(rec))
            result = sync.backup(ctx, sync.QUIT, since_ns=started_ns) if (started and ctx) else None
            if started and ctx is None and sync_enabled(rec, self.app.settings) and connectivity.is_offline():
                sync.defer(rec.game_id, sync.QUIT)  # this machine is not known to the server yet: that is for when it is back
                result = sync.BackupResult("offline")
            self.app.bridge.call.emit(lambda: self._play_ended(rec, proc, started, stop.is_set(), result))

        def failed(message: str) -> None:
            self.app.bridge.call.emit(lambda: (self.playing.end(), self.message(message, "error")))

        self.app.run_bg(work, on_error=failed)

    def stop_playing(self) -> None:
        playing = getattr(self, "_playing", None)
        if playing is None:
            return
        rec, proc, stop = playing
        stop.set()
        self.playing.stopping()
        logstore.info(f"Stopping {rec.name}")
        threading.Thread(
            target=lambda: gameplay.stop_game(Path(rec.install_dir), proc, native=rec.native), daemon=True, name="stop-game"
        ).start()

    def _sync_started(self, rec: InstalledGame) -> None:
        """The game has closed and its saves are being backed up: the window is free again, and the sidebar shows
        the sync the way it shows an install."""
        self._playing = None
        self.playing.end()
        self.library.syncing.add(rec.game_id)
        self.library.update_active()

    def _play_ended(self, rec: InstalledGame, proc, started: bool, stopped: bool, result) -> None:
        self._playing = None
        self.playing.end()
        self.library.syncing.discard(rec.game_id)
        self.library.update_active()
        self.app.bridge.played.emit(rec.game_id)
        if self.app.settings.sort_last_played:
            self.library.populate(self.search.text().lower())
        if not started and not stopped:
            self.message(launch_failure(proc) or f"{rec.name} did not start", "error")
        if result is not None:
            self.saves.after_backup(rec, result, lambda: None, quiet=True)

    def adopt_folders(self, games: list) -> None:
        """Take into the library the games that are in an install folder with no record here (see manager.adopt_found_folders)."""
        if self._adopting or not games:
            return
        self._adopting = True

        def work() -> None:
            try:
                found = manager.adopt_found_folders(games, self.app.settings, set(self.app.installs))
            finally:
                self._adopting = False
            if found:
                self.app.bridge.adopted.emit(found)

        def failed(message: str) -> None:
            self._adopting = False
            self.app.bridge.note.emit(f"Looking for games in the install folders failed: {message}")

        self.app.run_bg(work, on_error=failed)

    def settle_steam(self) -> None:
        """Once per session, with Steam closed: check the shortcuts written while it ran are still there."""
        if self._steam_settled or not self.app.settings.configured:
            return
        self._steam_settled = True

        def work() -> None:
            done = manager.settle_steam_shortcuts(self.app.client(), self.app.settings.launcher)
            if done:
                self.app.bridge.message.emit("info", "Steam shortcuts brought up to date: " + ", ".join(done))

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.note.emit(f"Steam shortcuts: {m}"))

    def set_keyboard_profiles(self) -> None:
        """The games the server says have no gamepad support get the Steam Deck's Keyboard and Mouse template in their Steam
        shortcuts (the gamepad support of a game can be learned after its shortcut was made)."""
        games = {g["id"]: g for g in self.app.games.values() if g.get("controller_support") == "none"}
        if not games or not self.app.settings.configured or not self.app.settings.controller_support:
            return

        def work() -> None:
            if done := manager.apply_keyboard_profiles(games):
                self.app.bridge.note.emit("Keyboard and Mouse controller profile in Steam for: " + ", ".join(done))

        self.app.run_bg(work, on_error=lambda m: self.app.bridge.note.emit(f"Steam controller profile: {m}"))

    def _on_error(self, text: str) -> None:
        self.message(text, "error")
        if self.library.shelf.currentWidget() is self.library.loading:
            self.library.show_loading(False)  # nothing is coming: do not leave Mog carrying boxes for good

    def set_games(self, games: list) -> None:
        self.library.show_loading(False)
        for said in self.app.set_games(games):
            self.message(said, "warning")
        self.app.poll_notifications()
        self.notify(f"{len(games)} games")
        self.library.set_libraries(self.library.server_libraries)  # the External Launchers library comes and goes with its games
        self.refresh_items()
        self.app.load_external_covers()
        self.app.register_pending_external()
        self.saves.check_all()
        self.adopt_folders(games)
        self.settle_steam()
        self.set_keyboard_profiles()
        self._resume_background()
        if self._pending_link:
            link, self._pending_link = self._pending_link, None
            self.handle_link(link)

    def _resume_background(self) -> None:
        """Carry on with what was running when the client closed, once per start: an install that stopped half way
        (its folder has to be reachable) and the mods that were being fetched. What cannot go on is forgotten."""
        if self._resumed:
            return
        self._resumed = True
        local = load_library()
        state = activity.load()
        for gid in state["installs"]:
            game, rec = self.app.games.get(gid), local.get(gid)
            if game and not game.get("gone") and rec and rec.state not in ("installed", "awaiting_executable") and installdirs.resumable(rec):
                self.install_game(game)
            else:
                activity.remove_install(gid)
        for entry in state["mods"]:
            game = self.app.games.get(entry["game_id"])
            if game and not game.get("gone"):
                self.app.download_mod(game, entry["mod"])
            else:
                activity.remove_mod(entry["game_id"], entry["mod"].get("name"))

    def set_user(self, name: str, avatar: bytes | None) -> None:
        self.user_btn.setText(name)
        self.user_btn.setIcon(avatar_icon(avatar, name))
        page = self.current_page()
        self.user_btn.setVisible(bool(name) and (page is self.library or isinstance(page, GamePage)))

    def set_icon(self, gid: int, blob: bytes) -> None:
        pix = largest_pixmap(blob)
        if not pix.isNull():
            self.icon_art[gid] = pix  # as it came, for where it is shown larger than in the sidebar
            self.icons[gid] = pix.scaled(ACTIVE_ICON, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.library.update_active()

    def set_cover(self, gid: int, blob: bytes) -> None:
        pix = QPixmap()
        if pix.loadFromData(blob):
            self.covers[gid] = pix.scaled(COVER_SIZE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            item = self.library.items.get(gid)
            if item is not None:
                item.setData(ROLE_COVER, greyed(self.covers[gid]) if item.data(ROLE_ABSENT) else self.covers[gid])
                self.library.grid.viewport().update()

    def handle_link(self, text: str) -> None:
        """What a later start, or the system, handed this one: a `mog://install/<id>` link from the web UI (or
        nothing, which only brings the window forward). A link for a game waits for the games to be loaded."""
        self.show()
        self.raise_()
        self.activateWindow()
        if not text:
            return
        link = protocol.parse(text)
        if link is None:
            self.message(f"This link is not one MOG understands: {text[:200]}", "warning")
            return
        settings = self.app.settings
        if not settings.configured:
            self.message("Set up the server in Settings first, then open the link again.", "warning")
            self.open_settings()
            return
        if not self.app.games:
            self._pending_link = text
            return
        game = self.app.games.get(link.game_id)
        if game is None and self._link_refreshed_for != text:
            # The library may have changed since it was loaded (a game added on the server, which the web page
            # already shows): look again before saying it is not there.
            self._link_refreshed_for = text
            self._pending_link = text
            logstore.info(f"Game {link.game_id} is not in the list yet, refreshing it")
            self.app.refresh()
            return
        self._link_refreshed_for = None
        if game is None:
            self.message(f"Game {link.game_id} is not on {settings.base}.", "error")
            return
        if link.server and not protocol.same_server(link.server, settings.base):
            # The same server under another name is common (a host name here, an address there), so ask.
            self.ask(
                f"The link came from {link.server}, but MOG is connected to {settings.base}. "
                f"Install {game['name']} from {settings.base}?",
                lambda: self._install_from_link(game),
                game=game["id"],
            )
            return
        self._install_from_link(game)

    def _install_from_link(self, game: dict) -> None:
        self.show_game(game["id"])
        rec = load_library().get(game["id"])
        if game["id"] in self.app.installs:
            return  # already on its way
        if rec and rec.state == "installed":
            self.message(f"{game['name']} is already installed.", "info")
            return
        page = self.current_page()
        if isinstance(page, GamePage):
            page.install()

    def refresh_items(self) -> None:
        self.library.populate(self.search.text().lower())

    def use_external(self, key: str, enabled: bool) -> None:
        """An external launcher's library on or off: its games come and go among the others and in the sidebar."""
        self.app.use_external(key, enabled)
        self.library.set_libraries(self.library.server_libraries)
        self.refresh_items()

    def changeEvent(self, e) -> None:  # noqa: N802 - Qt's name
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():
            self.library.update_presence()  # a drive may have been connected or removed meanwhile
            self.app.sync_launch_args(every=10.0)  # arguments edited elsewhere while the window was in the background

    def open_game(self, item: QListWidgetItem) -> None:
        self.show_game(item.data(Qt.UserRole))

    def open_game_options(self, gid: int) -> None:
        """The Options of a game from the library (right click, or Select on it): its page is made, not shown, so Back
        from the menu returns to the library."""
        game = self.app.games.get(gid)
        if game is None:
            return
        page = next((p for p in self.game_pages.values() if p.game["id"] == gid), None)
        if page is None:
            page = self.game_pages[gid] = GamePage(self, game)
        self.push(OptionsPage(self, page, load_library().get(gid)))

    def open_game_choice(self, gid: int) -> None:
        """The choice between this machine's saves and the newer ones from another (what starting the game asks), without
        starting it; a conflict's notification leads here."""
        rec = load_library().get(gid)
        if rec is None or rec.state != "installed":
            self.show_game(gid)
            return
        self.saves.before_launch(rec, lambda: None)

    def open_game_setup(self, gid: int) -> None:
        """What a game's saves still need from the user (the prefix, or which folders are its saves): the questions of
        Back up saves now, which then backs them up."""
        rec = load_library().get(gid)
        if rec is None or rec.state != "installed":
            self.show_game(gid)
            return
        self.saves.backup_now(rec)

    def open_game_saves(self, gid: int) -> None:
        """The Saves menu of a game (a notification about its saves leads here); Back returns to where it was opened from."""
        game, rec = self.app.games.get(gid), load_library().get(gid)
        if game is None or rec is None or rec.state != "installed":
            self.show_game(gid)
            return
        page = next((p for p in self.game_pages.values() if p.game["id"] == gid), None)
        if page is None:
            page = self.game_pages[gid] = GamePage(self, game)
        self.push(SavesOptionsPage(self, page, rec))

    def show_game(self, gid: int) -> None:
        game = self.app.games.get(gid)
        if game:
            # A page can have switched to another version of its title, so match on what it shows now.
            page = next((p for p in self.game_pages.values() if p.game["id"] == gid), None)
            if page is None:
                page = self.game_pages[gid] = GamePage(self, game)
            if self.current_page() is not page:  # a click and the activation it causes must open it once
                self.push(page)

    def open_notifications(self) -> None:
        self.push(NotificationsPage(self))

    def on_notifications(self, data: dict) -> None:
        items = data["notifications"]
        newest = max((n["id"] for n in items), default=0)
        if self.seen_notification_id is not None:
            added = False
            for n in items:
                if n["id"] > self.seen_notification_id and not n["read"]:
                    self.notify(f"Notification: {n['title']}")
                    added |= n.get("kind") == "games_added"
            if added:
                self.app.poll_library()  # the server says games came in: no waiting for the next look at the library
        self.seen_notification_id = newest
        self._show_notifications(data)
        if self.app.settings.configured:
            try:
                snapshot.save_notifications(self.app.settings.base, data)
            except OSError as e:
                logstore.warning(f"Could not keep the notifications for the next start: {e}")

    def _show_notifications(self, data: dict) -> None:
        self.server_notifications, self._server_unread = data["notifications"], data["unread"]
        self._merge_notifications()

    def _merge_notifications(self) -> None:
        self.notifications = self.local_notifications + self.server_notifications
        unread = self._server_unread + sum(not n["read"] for n in self.local_notifications)
        self.user_btn.set_count(unread)
        self._show_unread_in_menu(unread)
        page = self.current_page()
        if isinstance(page, NotificationsPage):
            page.populate()

    def _show_unread_in_menu(self, unread: int) -> None:
        """The count on the menu's Notifications row. Qt was seen to delete that action while the window lived, and the error
        reached whoever showed a message (winetricks never started, and the menu lost its row): it is made again, in its place."""
        text = f"Notifications ({unread})" if unread else "Notifications"
        try:
            self.notifications_action.setText(text)
            return
        except RuntimeError:
            logstore.warning("The Notifications row of the account menu was deleted by Qt: made again")
        action = QAction(text, self.user_menu)
        action.triggered.connect(self.open_notifications)
        actions = self.user_menu.actions()
        self.user_menu.insertAction(actions[1] if len(actions) > 1 else None, action)  # after Settings
        self.notifications_action = action

    def add_local_notification(
        self, kind: str, title: str, body: str | None, game_id: int | None = None, log: bool = True,
        target: str | None = None,
    ) -> None:
        """A notice this client keeps itself, in the list beside the server's, when the server cannot keep it."""
        self.local_notifications.insert(
            0,
            {
                "id": -(len(self.local_notifications) + 1),
                "kind": kind,
                "title": title,
                "body": body,
                "game_id": game_id,
                "target": target,  # "saves" / "choose" / "setup": opening it leads to the game's Saves menu / its choice of saves / its saves questions, not its page
                "read": False,
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        if log:
            self.notify(f"Notification: {title}")
        self._merge_notifications()

    def _server_unread_now(self) -> int:
        return sum(not n["read"] for n in self.server_notifications)

    def mark_read(self, notification_id: int | None) -> None:
        for n in self.notifications:
            if notification_id is None or n["id"] == notification_id:
                n["read"] = True
        if notification_id is None or notification_id > 0:  # a notice of this client's own is not on the server
            self.app.run_bg(lambda: self.app.client().mark_notifications_read(notification_id))
        self.on_notifications({"notifications": self.server_notifications, "unread": self._server_unread_now()})
        QTimer.singleShot(1000, self.app.poll_notifications)

    def delete_notification(self, notification_id: int | None) -> None:
        keep = lambda n: notification_id is not None and n["id"] != notification_id  # noqa: E731
        self.local_notifications = [n for n in self.local_notifications if keep(n)]
        self.server_notifications = [n for n in self.server_notifications if keep(n)]
        if notification_id is None or notification_id > 0:
            self.app.run_bg(lambda: self.app.client().delete_notifications(notification_id))
        self.on_notifications({"notifications": self.server_notifications, "unread": self._server_unread_now()})
        QTimer.singleShot(1000, self.app.poll_notifications)


def run_gui(link: str | None = None) -> int:
    """Open the client. `link` is a `mog://` URL it was started with; when a client is already running the link
    is handed to that one, which comes forward, and this start exits."""
    if send_to_running(link or ""):
        return 0
    osk.prefer_xcb()
    qapp = QApplication(sys.argv[:1])
    logstore.write_to_file(data_dir() / "logs" / "client.log")  # what is logged survives the window closing (a full disk skips it)
    qapp.setDesktopFileName("mog-client")  # how the desktop finds the entry (and the icon) of this window
    qapp.setStyleSheet(STYLE)
    if crashlog.install():
        heartbeat = QTimer()
        heartbeat.timeout.connect(crashlog.beat)
        heartbeat.start(1000)
    enter_filter = ActivateOnEnter()
    qapp.installEventFilter(enter_filter)
    updater.cleanup_old()
    app = App()
    # Everything below that writes a file of the client's own is best effort: with the disk full the client still has to
    # open, because removing games is how the person gets room again.
    logstore.best_effort("Could not look for launchers", ensure_scanned, app.settings)
    settled = logstore.best_effort("Could not settle MOG Client's Steam shortcut", selfsteam.settle, app.settings)
    if settled is not None:  # a request that waited for Steam to close, or a moved client
        logstore.info(f"MOG Client's Steam shortcut was {settled}")
    logstore.best_effort("Could not record where this client is", remember_client)  # where the launch scripts find it
    if app.settings.scripts_written_for != __version__:
        app.settings.scripts_written_for = __version__
        logstore.best_effort("Could not save the settings", save_settings, app.settings)
        app.run_bg(lambda: manager.refresh_launch_files(app.settings), on_error=logstore.warning)

    def refresh_umu_database() -> None:
        """umu's game list gives the ids its fixes are applied under: when a new copy comes, the launch scripts are written again."""
        if connectivity.internet_ok() and umudb.refresh():
            manager.refresh_launch_files(app.settings)

    app.run_bg(refresh_umu_database, on_error=logstore.warning)
    win = MainWindow(app)
    listener = Listener()
    if listener.listen():
        listener.received.connect(win.handle_link)
    win.osk.install(qapp)
    try:
        protocol.register(client_command())  # so the web UI's Install button finds this client
    except (OSError, ImportError) as e:
        logstore.warning(f"Could not register the mog:// handler: {e}")
    if gaming_mode() and not os.environ.get("MOG_WINDOWED"):
        win.showFullScreen()
    else:
        win.show()
    if link:
        win._pending_link = link
    if app.settings.configured and not app.settings.first_run_done:
        app.settings.first_run_done = True  # set up before there was a guide: it has nothing to add
        logstore.best_effort("Could not save the settings", save_settings, app.settings)
    if app.settings.configured:
        app.connect_and_refresh(updates=True)  # the update check waits for that look at the connection
    elif not app.settings.first_run_done:
        if updater.enabled() and app.settings.check_updates:
            app.check_update()
        win.open_first_run()
    else:
        if updater.enabled() and app.settings.check_updates:
            app.check_update()
        win.open_settings()
        if link:
            win.handle_link(link)
    if app.settings.first_run_done:
        QTimer.singleShot(0, win.offer_steam_client)
        QTimer.singleShot(0, win.offer_changelog)
        QTimer.singleShot(0, win.offer_external)
    return qapp.exec()
