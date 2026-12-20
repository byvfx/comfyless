from types import SimpleNamespace

import pytest
from server import PromptServer

from comfyless.bridge import notify


def _ws(remote):
    return SimpleNamespace(_req=SimpleNamespace(remote=remote))


@pytest.fixture
def server(monkeypatch):
    srv = PromptServer.instance
    monkeypatch.setattr(srv, "sent", [])
    return srv


def test_private_events_reach_only_this_computers_tabs(server, monkeypatch):
    monkeypatch.setattr(server, "sockets", {"me": _ws("127.0.0.1"), "v6": _ws("::1"), "lan": _ws("192.168.1.9")}, raising=False)
    notify.send("modal_bridge.deploy", {"line": "secret path"})
    assert sorted(sid for _e, _d, sid in server.sent) == ["me", "v6"]


def test_remote_tabs_get_the_trimmed_version(server, monkeypatch):
    monkeypatch.setattr(server, "sockets", {"me": _ws("127.0.0.1"), "lan": _ws("10.0.0.2")}, raising=False)
    notify.send("modal_bridge.connection", {"error": "full"}, {"error": "short"})
    assert ("modal_bridge.connection", {"error": "full"}, "me") in server.sent
    assert ("modal_bridge.connection", {"error": "short"}, "lan") in server.sent


def test_falls_back_to_everyone_when_tabs_cant_be_told_apart(server, monkeypatch):
    monkeypatch.setattr(server, "sockets", {"x": object()}, raising=False)
    notify.send("e", {"a": 1})
    assert server.sent == [("e", {"a": 1}, None)]
