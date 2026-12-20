"""Helpers in the cloud worker that run without a container."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from comfyless.backend import app


@pytest.mark.parametrize("tag, expected", [("v0.44.0", (0, 44, 0)), ("0.45.1", (0, 45, 1)), ("v1.0.0-rc1", None), (None, None), ("", None)])
def test_version_tuple(tag, expected):
    assert app._version_tuple(tag) == expected


@pytest.mark.parametrize(
    "local, cloud",
    [
        ("v0.45.0", "v0.45.0"),
        ("v0.44.0", "v0.44.0"),
        ("v0.43.9", app.DEFAULT_COMFYUI_VERSION),  # older than the backend is tested with
        ("v1.0.0-rc1", app.DEFAULT_COMFYUI_VERSION),
        (None, app.DEFAULT_COMFYUI_VERSION),
    ],
)
def test_comfyui_version(local, cloud):
    assert app._comfyui_version({"comfyui_version": local}) == cloud


def test_safe_join_refuses_traversal(tmp_path):
    assert app._safe_join(tmp_path, "checkpoints/a.safetensors") == (tmp_path / "checkpoints" / "a.safetensors").resolve()
    for bad in ("../outside", "checkpoints/../../outside", "/etc/passwd"):
        with pytest.raises(ValueError):
            app._safe_join(tmp_path, bad)


class _PromptResponse:
    def __init__(self, status_code: int, text: str):
        self.status_code, self.text = status_code, text

    def json(self):
        return json.loads(self.text)


def test_prompt_rejection_keeps_comfyuis_json_error():
    body = {"error": {"type": "prompt_outputs_failed_validation", "message": "bad"}, "node_errors": {"1": {}}}
    assert app._prompt_rejection(_PromptResponse(400, json.dumps(body))) == body


@pytest.mark.parametrize("text", ["500 Internal Server Error\n\nServer got itself in trouble", "", "[1, 2]"])
def test_prompt_rejection_survives_a_body_that_isnt_a_json_object(text):
    body = app._prompt_rejection(_PromptResponse(500, text))
    assert body["node_errors"] == {}
    assert "HTTP 500" in body["error"]["message"]
    assert app.APP_NAME in body["error"]["details"]
    if text.startswith("500"):
        assert body["error"]["details"].startswith("500 Internal Server Error")


def test_prompt_rejection_logs_the_whole_body_but_shows_an_excerpt(capsys):
    text = "Traceback (most recent call last):\n" + "x" * 5000 + "\nTHE_ACTUAL_ERROR"
    body = app._prompt_rejection(_PromptResponse(500, text))
    assert "THE_ACTUAL_ERROR" in capsys.readouterr().err
    assert "THE_ACTUAL_ERROR" not in body["error"]["details"]
    assert body["error"]["details"].startswith(text[:500] + " ")


def _response(disposition: str = "", url: str = "https://example.com/files/model.safetensors"):
    return SimpleNamespace(headers={"content-disposition": disposition} if disposition else {}, url=url)


@pytest.mark.parametrize(
    "resp, name",
    [
        (_response('attachment; filename="lora v2.safetensors"'), "lora v2.safetensors"),
        (_response("attachment; filename=plain.ckpt"), "plain.ckpt"),
        (_response("attachment; filename*=UTF-8''caf%C3%A9.safetensors; filename=\"cafe.safetensors\""), "café.safetensors"),
        (_response("", "https://cdn.example.com/a/b/my%20model.safetensors?sig=abc"), "my model.safetensors"),
        (_response('attachment; filename="../../etc/passwd"'), "_.._etc_passwd"),
    ],
)
def test_download_filename(resp, name):
    assert app._download_filename(resp) == name


def test_download_filename_needs_a_name():
    with pytest.raises(ValueError):
        app._download_filename(_response("", "https://example.com/"))


def _frame(event: int, payload: bytes = b"jpeg") -> bytes:
    return event.to_bytes(4, "big") + payload


def test_relay_binary_forwards_previews_and_throttles(monkeypatch):
    # The plain class, as the container runs it. Modal's wrapper copies arguments, so the
    # throttle's last_sent dict would never be updated through it.
    relay = app.ComfyWorker._get_user_cls()._relay_binary
    sent, last = [], {}
    emit = lambda kind, data: sent.append(data)  # noqa: E731
    now = [100.0]
    monkeypatch.setattr(app.time, "time", lambda: now[0])

    relay(_frame(1), emit, last)
    relay(_frame(1), emit, last)  # within PROGRESS_MIN_INTERVAL_S: dropped
    relay(_frame(3, b"progress text"), emit, last)  # text is never throttled
    now[0] += app.PROGRESS_MIN_INTERVAL_S + 0.01
    relay(_frame(4), emit, last)

    assert [d["event"] for d in sent] == [1, 3, 4]
    assert sent[1]["payload"] == b"progress text"


@pytest.mark.parametrize(
    "raw",
    [
        _frame(2),  # not a forwarded event type
        b"\x00\x01",  # too short to hold an event type
        _frame(1, b"x" * app.PREVIEW_MAX_BYTES),  # too big for a Queue item
    ],
    ids=["event-type", "too-short", "too-big"],
)
def test_relay_binary_rejects_unusable_frames(raw):
    # Fresh throttle state, so only the frame check itself can drop the frame.
    sent = []
    app.ComfyWorker._get_user_cls()._relay_binary(raw, lambda kind, data: sent.append(data), {})
    assert sent == []


def test_source_hash_ignores_line_endings(monkeypatch, tmp_path):
    lf, crlf = tmp_path / "lf.py", tmp_path / "crlf.py"
    lf.write_bytes(b"a = 1\nb = 2\n")
    crlf.write_bytes(b"a = 1\r\nb = 2\r\n")
    monkeypatch.setattr(app, "__file__", str(lf))
    first = app.source_hash()
    monkeypatch.setattr(app, "__file__", str(crlf))
    assert app.source_hash() == first


def test_control_partition_is_separate_from_events():
    assert app.control_partition("job") != "job"


def test_local_pack_upload_rule():
    from comfyless.bridge import nodes_manifest

    assert nodes_manifest.local_pack_ignored is app.local_pack_ignored  # the bridge hashes what uploads
    for kept in ("nodes.py", "api_key.py", "web/js/ui.js", "config.json", "requirements.txt", "env.py", "secrets.py"):
        assert not app.local_pack_ignored(Path(kept)), kept
    for held in (".git", "a/__pycache__/x.pyc", "x.pyc", "node_modules/a/b.js", ".env", "sub/.env.local", "prod.env",
                 "API_KEY.txt", "my_api_key", "keys/server.pem", "client_secret.json", "credentials.json",
                 "hf_token.txt", ".netrc", "id_rsa"):
        assert app.local_pack_ignored(Path(held)), held


# -- download keys: only to the exact service host over HTTPS, never to a redirect target -------

ENV = {"HF_TOKEN": "hf_secret", "CIVITAI_TOKEN": "civ_secret"}


@pytest.mark.parametrize(
    "url, token",
    [
        ("https://huggingface.co/org/repo/resolve/main/model.safetensors", "hf_secret"),
        ("https://HuggingFace.co/org/repo/resolve/main/model.safetensors", "hf_secret"),
        ("https://huggingface.co:443/org/repo/resolve/main/x", "hf_secret"),
        ("https://civitai.com/api/download/models/123", "civ_secret"),
    ],
)
def test_credential_headers_for_the_service_itself(url, token):
    assert app._credential_headers(url, ENV) == {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(
    "url",
    [
        "http://huggingface.co/org/repo/resolve/main/x",  # not HTTPS
        "https://cdn-lfs.huggingface.co/repos/x",  # a subdomain, e.g. the CDN a download redirects to
        "https://huggingface.co.evil.example/x",
        "https://evilhuggingface.co/x",
        "https://user:pass@huggingface.co/x",
        "https://huggingface.co:8443/x",
        "https://huggingface.co:notaport/x",
        "https://example.com/model.safetensors",
        "https://civitai.com.example/x",
    ],
)
def test_no_credential_headers_anywhere_else(url):
    assert app._credential_headers(url, ENV) == {}


def test_no_credential_headers_without_a_saved_key():
    assert app._credential_headers("https://huggingface.co/x", {}) == {}
    assert app._credential_headers("https://huggingface.co/x", {"HF_TOKEN": ""}) == {}


class _Resp:
    def __init__(self, status_code=200, location=None):
        self.status_code = status_code
        self.headers = {"location": location} if location else {}
        self.closed = False

    def close(self):
        self.closed = True


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, headers, stream, allow_redirects, timeout):
        assert allow_redirects is False  # every hop is checked here, not inside requests
        self.calls.append((url, headers))
        return self.responses.pop(0)


def test_open_download_sends_the_key_on_the_first_hop_only():
    session = _Session([_Resp(302, "https://cdn-lfs.huggingface.co/signed?x=1"), _Resp(200)])
    resp = app._open_download(session, "https://huggingface.co/org/repo/resolve/main/m.safetensors", ENV)
    assert resp.status_code == 200
    assert session.calls == [
        ("https://huggingface.co/org/repo/resolve/main/m.safetensors", {"Authorization": "Bearer hf_secret"}),
        ("https://cdn-lfs.huggingface.co/signed?x=1", {}),
    ]


def test_open_download_resolves_relative_redirects_on_the_same_host():
    session = _Session([_Resp(307, "/org/renamed/resolve/main/m.safetensors"), _Resp(200)])
    app._open_download(session, "https://huggingface.co/org/repo/resolve/main/m.safetensors", ENV)
    assert session.calls[1] == ("https://huggingface.co/org/renamed/resolve/main/m.safetensors", {"Authorization": "Bearer hf_secret"})


def test_open_download_refuses_a_redirect_to_http():
    first = _Resp(302, "http://example.com/m.safetensors")
    with pytest.raises(ValueError, match="https"):
        app._open_download(_Session([first]), "https://civitai.com/api/download/models/1", ENV)
    assert first.closed


def test_open_download_refuses_a_plain_http_link():
    with pytest.raises(ValueError, match="https"):
        app._open_download(_Session([]), "http://huggingface.co/x", ENV)


def test_open_download_stops_after_too_many_redirects():
    loop = [_Resp(302, "https://civitai.com/again") for _ in range(app.MAX_REDIRECTS + 1)]
    with pytest.raises(ValueError, match="too many"):
        app._open_download(_Session(loop), "https://civitai.com/api/download/models/1", ENV)
