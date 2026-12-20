"""Server-to-browser events that only this computer's tabs may see.

With --listen, ComfyUI's websocket also serves other devices on the network. Setup progress (the
deploy log), model transfers and the reason Modal can't be reached are for the person at this
computer, like the setup routes (see routes._local_only), so they go only to tabs connected from
a loopback address.
"""

from __future__ import annotations

import logging

from server import PromptServer

log = logging.getLogger("modal-bridge")

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _sockets_by_origin() -> tuple[list[str], list[str]] | None:
    """(local sids, remote sids) of open websockets, or None if they can't be told apart."""
    sockets = getattr(PromptServer.instance, "sockets", None)
    if not isinstance(sockets, dict):
        return None
    for _ in range(3):  # the event loop may add or drop a socket while another thread reads the dict
        try:
            items = list(sockets.items())
            break
        except RuntimeError:
            continue
    else:
        return None
    local, remote = [], []
    for sid, ws in items:
        request = getattr(ws, "_req", None)  # aiohttp keeps the request that opened the websocket
        if request is None:
            return None
        (local if request.remote in LOOPBACK else remote).append(sid)
    return local, remote


def send(event: str, local_data: dict, remote_data: dict | None = None) -> None:
    """Send local_data to this computer's tabs and remote_data (if given) to the network's.

    If this ComfyUI doesn't expose which tab is which, everyone gets local_data, as before.
    """
    server = PromptServer.instance
    split = _sockets_by_origin()
    if split is None:
        server.send_sync(event, local_data)
        return
    local, remote = split
    for sid in local:
        server.send_sync(event, local_data, sid)
    if remote_data is not None:
        for sid in remote:
            server.send_sync(event, remote_data, sid)
