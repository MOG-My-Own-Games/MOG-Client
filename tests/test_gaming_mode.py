"""The client fills the screen only in the Deck's Gaming Mode: in Desktop Mode it is a window, even started from Steam."""

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from mog_client.gui.app import gaming_mode  # noqa: E402


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ("SteamDeck", "SteamGamepadUI", "XDG_CURRENT_DESKTOP"):
        monkeypatch.delenv(name, raising=False)


def test_a_computer_that_is_not_a_deck_is_a_window(monkeypatch):
    assert gaming_mode() is False
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    assert gaming_mode() is False


def test_the_desktop_mode_of_a_deck_is_a_window_even_when_steam_started_the_client(monkeypatch):
    monkeypatch.setenv("SteamDeck", "1")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")

    assert gaming_mode() is False


def test_the_gaming_mode_fills_the_screen(monkeypatch):
    monkeypatch.setenv("SteamDeck", "1")
    assert gaming_mode() is True  # a session with no desktop of its own
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "gamescope")
    assert gaming_mode() is True
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setenv("SteamGamepadUI", "1")
    assert gaming_mode() is True  # Steam's own gamepad interface says so whatever the desktop is called
