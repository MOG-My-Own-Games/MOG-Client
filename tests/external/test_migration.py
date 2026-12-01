"""What older versions kept for Quiver Launcher is read as the settings and records of any external launcher."""

import json

from mog_client import config


def test_the_quiver_settings_of_an_older_version_become_the_launchers_own(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config.settings_path().parent.mkdir(parents=True, exist_ok=True)
    config.settings_path().write_text(json.dumps({"quiver_library": True, "quiver_asked": True, "quiver_dir": "/q"}))

    settings = config.load_settings()

    assert (settings.external_library("quiver"), settings.external_asked("quiver"), settings.external_dir("quiver")) == (True, True, "/q")
    assert (settings.external_library("recomp"), settings.external_asked("recomp"), settings.external_dir("recomp")) == (False, False, "")
    config.save_settings(settings)
    assert "quiver_library" not in json.loads(config.settings_path().read_text())  # only the new shape is written
    assert config.load_settings().external_library("quiver") is True


def test_each_launcher_has_its_own_toggle():
    settings = config.Settings()
    settings.set_external("recomp", library=True)
    settings.set_external("recomp", dir="/r")

    assert settings.external == {"recomp": {"library": True, "dir": "/r"}}
    assert settings.external_library("quiver") is False


def test_a_record_of_a_quiver_game_is_a_record_of_an_external_game_of_quiver(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "data_dir", lambda: tmp_path)
    old = {"7": {"game_id": 7, "name": "Q", "install_dir": "/q", "quiver_id": "github:Quest64Recomp/Quest64Recomp", "explicit_saves": True}}
    config.library_path().write_text(json.dumps(old))

    rec = config.load_library()[7]

    assert (rec.external_launcher, rec.external_id, rec.explicit_saves) == ("quiver", "github:Quest64Recomp/Quest64Recomp", True)


def test_an_older_file_that_says_registered_is_the_first_way_of_registering(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "data_dir", lambda: tmp_path)
    config.library_path().write_text(json.dumps({"7": {"game_id": 7, "name": "Q", "install_dir": "/q", "external_id": "x", "external_registered": True}}))

    rec = config.load_library()[7]

    assert rec.external_registered == 1 < config.EXTERNAL_REGISTRATION  # it is registered again once
