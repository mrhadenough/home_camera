"""Narrow authenticated MSE relay. Never proxy the gateway's generic/admin API."""

import asyncio
import json
import logging
import re
from urllib.parse import urlsplit, urlunsplit

from starlette.websockets import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect

from .auth import COOKIE, Sessions

CODECS = frozenset({"avc1.640029", "avc1.64002A", "avc1.640033", "mp4a.40.2", "mp4a.40.5", "flac", "opus"})
MIME = re.compile(r'^video/mp4;\s*codecs="[A-Za-z0-9., ]{1,220}"$')
quiet_logger = logging.Logger("camera-media-transport", level=logging.CRITICAL + 1)


class FixedGatewayConnect(connect):
    """Never follow gateway redirects to another endpoint or destination."""

    def process_redirect(self, exc):
        return exc



class SessionEnded(Exception):
    pass


class MediaUnavailable(Exception):
    pass


async def cancel_tasks(tasks):
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def close_socket(socket, code, error=None):
    try:
        if error:
            await asyncio.wait_for(socket.send_json({"type": "error", "value": error}), timeout=2)
        await socket.close(code=code)
    except (RuntimeError, WebSocketDisconnect, OSError, TimeoutError):
        pass


class MediaRelay:
    def __init__(self, gateway_url, camera, sessions: Sessions, origin, connector=None):
        parsed = urlsplit(gateway_url)
        self.gateway = parsed
        self.set_source("camera")
        self.camera = camera
        self.sessions = sessions
        self.origin = origin
        self.connector = connector or FixedGatewayConnect
        self.slots = asyncio.BoundedSemaphore(4)
        self.session_interval = 1.0
        self.network_ready = lambda: True

    def set_source(self, name):
        # Only a server-generated generation alias, never a browser-selected source.
        if re.fullmatch(r"camera(?:_[a-f0-9]{32})?", name) is None:
            raise ValueError("Invalid internal stream name")
        self.upstream = urlunsplit(("wss" if self.gateway.scheme == "https" else "ws", self.gateway.netloc,
                                   "/api/ws", "src=" + name, ""))


    async def monitor_session(self, token):
        while True:
            await asyncio.sleep(self.session_interval)
            if await asyncio.to_thread(self.sessions.csrf, token) is None:
                raise SessionEnded
            if not await asyncio.to_thread(self.network_ready):
                raise MediaUnavailable

    async def transfer(self, socket):
        opened = False
        try:
            # Accept codec preferences, never arbitrary gateway commands, sources or URLs.
            text = await asyncio.wait_for(socket.receive_text(), timeout=5)
            if len(text) > 1024:
                raise ValueError
            message = json.loads(text)
            if (not isinstance(message, dict) or set(message) != {"type", "value"}
                    or message.get("type") != "mse" or not isinstance(message.get("value"), str)):
                raise ValueError
            requested = message["value"].split(",")
            if (not requested or len(requested) > len(CODECS) or not set(requested) <= CODECS
                    or not any(codec.startswith("avc1.") for codec in requested)):
                raise ValueError
            if not await asyncio.to_thread(self.network_ready):
                raise MediaUnavailable
            async with self.connector(self.upstream, proxy=None, open_timeout=3, close_timeout=1,
                                      max_size=4 * 1024 * 1024, max_queue=2, compression=None,
                                      logger=quiet_logger) as upstream:
                workers = []
                try:
                    await upstream.send(json.dumps({"type": "mse", "value": ",".join(requested)}))

                    async def forward():
                        nonlocal opened
                        mime = None
                        while True:
                            packet = await asyncio.wait_for(upstream.recv(), timeout=12)
                            if isinstance(packet, str):
                                if len(packet) > 4096:
                                    raise MediaUnavailable
                                response = json.loads(packet)
                                if (not isinstance(response, dict) or response.get("type") != "mse"
                                        or not isinstance(response.get("value"), str)
                                        or MIME.fullmatch(response["value"]) is None
                                        or "avc1." not in response["value"]):
                                    raise MediaUnavailable  # Never forward raw upstream errors.
                                mime = response["value"]
                                await asyncio.wait_for(socket.send_json({"type": "mse", "value": mime}), timeout=5)
                            elif isinstance(packet, bytes) and mime and 0 < len(packet) <= 4 * 1024 * 1024:
                                if not opened:
                                    self.camera.seen_media(mime)
                                    self.camera.stream_open()
                                    opened = True
                                await asyncio.wait_for(socket.send_bytes(packet), timeout=5)
                            else:
                                raise MediaUnavailable

                    async def receive_disconnect():
                        message = await socket.receive()
                        if message["type"] != "websocket.disconnect":
                            # No browser-to-camera command channel after negotiation.
                            raise ValueError

                    workers = [asyncio.create_task(forward()), asyncio.create_task(receive_disconnect())]
                    done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    # Stop forwarding BEFORE waiting for the upstream closing handshake.
                    await cancel_tasks(workers)
        finally:
            if opened:
                self.camera.stream_close()

    async def serve(self, socket: WebSocket):
        await socket.accept()
        if socket.headers.get("origin") != self.origin or socket.query_params:
            await close_socket(socket, 4403)
            return
        token = socket.cookies.get(COOKIE)
        try:
            authorized = await asyncio.to_thread(self.sessions.csrf, token)
        except Exception:
            await close_socket(socket, 1011)
            return
        if authorized is None:
            await close_socket(socket, 4401)
            return
        if self.camera is None:
            await close_socket(socket, 4404, "No camera stream is configured.")
            return
        if not await asyncio.to_thread(self.network_ready):
            await close_socket(socket, 1013, "Named router transport is not current.")
            return
        if self.slots.locked():
            await close_socket(socket, 1013, "Viewer limit reached. Close another live player and retry.")
            return
        await self.slots.acquire()
        tasks = []
        try:
            # The auth watcher spans initial negotiation, connection setup, and playback.
            tasks = [asyncio.create_task(self.monitor_session(token)), asyncio.create_task(self.transfer(socket))]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            await cancel_tasks(pending)
            for task in done:
                task.result()
            await close_socket(socket, 1000)
        except SessionEnded:
            await close_socket(socket, 4401)
        except (ValueError, KeyError, TypeError):
            await close_socket(socket, 1008, "Invalid live playback request or response.")
        except WebSocketDisconnect:
            pass
        except Exception:
            await close_socket(socket, 1011, "Camera stream unavailable. Check the Camera Account, RTSP mapping and codec support.")
        finally:
            await cancel_tasks(tasks)
            self.slots.release()
