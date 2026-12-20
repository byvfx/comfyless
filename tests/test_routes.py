import uuid

import pytest
from aiohttp.test_utils import make_mocked_request

from comfyless.bridge import routes


def test_canonical_uuid():
    value = str(uuid.uuid4())
    assert routes._is_canonical_uuid(value)
    assert not routes._is_canonical_uuid(value.upper())
    assert not routes._is_canonical_uuid(value.replace("-", ""))
    assert not routes._is_canonical_uuid("not-a-uuid")
    assert not routes._is_canonical_uuid(None)


def _request(remote: str, content_type: str | None = "application/json"):
    headers = {"Content-Type": content_type} if content_type else {}
    return make_mocked_request("POST", "/modal_bridge/setup/login", headers=headers).clone(remote=remote)


@pytest.mark.parametrize("remote", ["127.0.0.1", "::1", "localhost"])
def test_local_only_allows_this_computer(remote):
    assert routes._local_only(_request(remote)) is None


@pytest.mark.parametrize("remote", ["192.168.1.20", "10.0.0.5", "8.8.8.8", None])
def test_local_only_refuses_the_network(remote):
    response = routes._local_only(_request(remote))
    assert response is not None and response.status == 403


def test_local_only_needs_json_for_changes():
    # A cross-site form post can't send application/json.
    response = routes._local_only(_request("127.0.0.1", "application/x-www-form-urlencoded"))
    assert response is not None and response.status == 415
    assert routes._local_only(_request("127.0.0.1", None), mutating=False) is None


def test_partner_nodes_need_a_comfy_account(node_types):
    node_types({"OpenAIImage": type("OpenAIImage", (), {"API_NODE": True}), "KSampler": type("KSampler", (), {})})
    prompt = {"1": {"class_type": "OpenAIImage", "inputs": {}}, "2": {"class_type": "KSampler", "inputs": {}}}

    errors = routes._api_nodes_without_account(prompt, {})
    assert set(errors) == {"1"}
    assert "Comfy account" in errors["1"]["errors"][0]["message"]

    assert routes._api_nodes_without_account(prompt, {"auth_token_comfy_org": "t"}) == {}
    assert routes._api_nodes_without_account(prompt, {"api_key_comfy_org": "k"}) == {}

    off = routes._api_nodes_without_account(prompt, {}, allowed=False)
    assert "switched off" in off["1"]["errors"][0]["message"]
    assert "Settings" in off["1"]["errors"][0]["details"]


ACCOUNT = {"auth_token_comfy_org": "tok", "api_key_comfy_org": "key", "preview_method": "auto", "extra_pnginfo": {}}


def test_comfy_account_goes_only_with_partner_nodes(node_types):
    node_types({"OpenAIImage": type("OpenAIImage", (), {"API_NODE": True}), "KSampler": type("KSampler", (), {})})
    partner = {"1": {"class_type": "OpenAIImage", "inputs": {}}, "2": {"class_type": "KSampler", "inputs": {}}}
    plain = {"2": {"class_type": "KSampler", "inputs": {}}}

    assert routes._comfy_account(partner, ACCOUNT, True) == {"auth_token_comfy_org": "tok", "api_key_comfy_org": "key"}
    assert routes._comfy_account(plain, ACCOUNT, True) == {}  # a workflow without partner nodes never carries it
    assert routes._comfy_account(partner, ACCOUNT, False) == {}  # the setting is off
    assert routes._comfy_account(partner, {"auth_token_comfy_org": "", "api_key_comfy_org": 5}, True) == {}


def test_forwarded_extra_data_holds_no_credentials():
    assert not set(routes.FORWARDED_EXTRA_DATA) & set(routes.COMFY_ACCOUNT_KEYS)


class _Client:
    def __init__(self, ready, error):
        self.ready, self.error_text = ready, error


def test_status_hides_the_error_from_the_network(monkeypatch):
    monkeypatch.setattr(routes, "_runner", None)
    client = _Client(False, "AuthError: token for workspace alice-studio is invalid")
    assert routes._status(client, local=True)["error"] == client.error_text
    remote = routes._status(client, local=False)
    assert remote["error"] == routes.REMOTE_NOT_CONNECTED
    assert "alice" not in str(remote)
    assert routes._status(_Client(True, None), local=False)["error"] is None


def test_a_node_class_that_raises_is_not_a_partner_node(node_types):
    class Weird:
        def __getattr__(self, name):
            raise RuntimeError("bad custom node")

    node_types({"Weird": Weird()})
    assert routes._api_nodes_without_account({"1": {"class_type": "Weird"}}, {}) == {}
