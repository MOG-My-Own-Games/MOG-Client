"""A game of an external launcher with no entry on the server has an id the server never gave: nothing is asked of it."""

from mog_client.api import Client


def test_nothing_is_asked_of_the_server_for_a_game_it_does_not_have(monkeypatch):
    client = Client("http://server.invalid:1", "u", "p")
    monkeypatch.setattr("mog_client.api.net.urlopen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("the server was asked")))

    for path in ("/api/games/-123/cover", "/api/games/-5", "/api/games/-5/media/icon?x=1", "/api/games/-9/screenshots/0"):
        assert client.request("GET", path) == (404, b"", {})


def test_the_games_the_server_does_have_are_still_asked(monkeypatch):
    client = Client("http://server.invalid:1", "u", "p")
    asked = []

    def fake(req, timeout=None):
        asked.append(req.full_url)
        raise OSError("not reached")

    monkeypatch.setattr("mog_client.api.net.urlopen", fake)

    for path in ("/api/games/12/cover", "/api/games/1-2", "/api/games"):
        try:
            client.request("GET", path)
        except RuntimeError:
            pass

    assert len(asked) >= 3
