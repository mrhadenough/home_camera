"""Optional real localhost-only go2rtc/FFmpeg/Uvicorn pipeline; never camera hardware.

Set GO2RTC_BIN and FFMPEG_BIN to enable. Tools are not runtime Python dependencies.
"""

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import urllib.request

import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from camera_console.app import create_app
from camera_console.auth import hash_password
from camera_console.camera_config import CameraAccount
from camera_console.config import Settings

GO2RTC = os.getenv("GO2RTC_BIN")
FFMPEG = os.getenv("FFMPEG_BIN")
pytestmark = pytest.mark.skipif(not GO2RTC or not FFMPEG, reason="optional GO2RTC_BIN/FFMPEG_BIN tools not set")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_port(port, process):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        assert process.poll() is None, "Synthetic media process exited early"
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return
        except OSError:
            time.sleep(0.05)
    pytest.fail("Synthetic gateway did not start")


@pytest.mark.parametrize("audio_codec", ["aac", "pcm_alaw"])
def test_real_authenticated_media_pipeline(tmp_path, audio_codec):
    api_port, rtsp_port, app_port = free_port(), free_port(), free_port()
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "ffmpeg").symlink_to(Path(FFMPEG).resolve())
    env = {**os.environ, "PATH": str(tools) + os.pathsep + os.environ.get("PATH", "")}
    origin = f"http://127.0.0.1:{app_port}"
    account_file = tmp_path / "camera.json"
    account_file.write_text(CameraAccount("rtsp://synthetic.invalid/stream1", "fixture-user", "fixture-password").private_json())
    settings = Settings(origin, "admin", hash_password("fixture-console-password"), tmp_path / "sessions.sqlite3",
                        camera_mode="live", camera_account_file=account_file,
                        media_gateway_url=f"http://127.0.0.1:{api_port}",
                        recording_directory=tmp_path / "recordings", recording_max_seconds=5,
                        recording_min_free_bytes=0, ffmpeg_binary=FFMPEG)
    app = create_app(settings)
    app.state.media_relay.session_interval = 0.05
    source = app.state.connections.media_source
    config = {
        "api": {"listen": f"127.0.0.1:{api_port}"},
        "rtsp": {"listen": f"127.0.0.1:{rtsp_port}"},
        "webrtc": {"listen": ""}, "log": {"level": "disabled"},
        "streams": {"input": [], source: [f"rtsp://127.0.0.1:{rtsp_port}/input#backchannel=0", f"ffmpeg:{source}#audio=aac"]},
    }
    config_path = tmp_path / "go2rtc.yaml"
    config_path.write_text(json.dumps(config))
    gateway = subprocess.Popen([GO2RTC, "-config", str(config_path)], env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    producer = None
    try:
        wait_port(api_port, gateway)
        producer = subprocess.Popen([
            FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=8000", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-profile:v", "baseline", "-preset", "ultrafast", "-tune", "zerolatency", "-g", "10",
            "-c:a", audio_codec, "-t", "60", "-f", "rtsp", "-rtsp_transport", "tcp", f"rtsp://127.0.0.1:{rtsp_port}/input",
        ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        time.sleep(1)
        assert producer.poll() is None, producer.stderr.read().decode() if producer.poll() is not None else ""
        if os.getenv("CAMERA_BROWSER_SMOKE") == "1":
            from starlette.staticfiles import StaticFiles
            app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[2] / "frontend/dist", html=True))

            @app.middleware("http")
            async def production_csp(request, call_next):
                result = await call_next(request)
                result.headers["Content-Security-Policy"] = (
                    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                    "connect-src 'self'; font-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; "
                    "base-uri 'none'; form-action 'self'"
                )
                return result
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=app_port, log_level="error", access_log=False,
                                               ws="websockets-sansio", ws_max_size=4096, ws_max_queue=2))

        def request(path, data, headers):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(urllib.request.Request(origin + path, data=data, headers=headers), timeout=5) as response:
                return response.headers.get("set-cookie"), response.read()

        async def scenario():
            server_task = asyncio.create_task(server.serve())
            try:
                for _ in range(100):
                    if server.started:
                        break
                    await asyncio.sleep(0.05)
                assert server.started
                uri = origin.replace("http:", "ws:") + "/api/live/ws"
                async with connect(uri, origin=origin, proxy=None) as ws:
                    with pytest.raises(ConnectionClosed) as denied:
                        await asyncio.wait_for(ws.recv(), 3)
                    assert denied.value.rcvd.code == 4401
                cookie, payload = await asyncio.to_thread(request, "/api/login",
                    json.dumps({"username": "admin", "password": "fixture-console-password"}).encode(),
                    {"Origin": origin, "Content-Type": "application/json"})
                headers = {"Cookie": cookie.split(";", 1)[0]}
                async with connect(uri, origin=origin, additional_headers=headers, proxy=None, max_size=4 * 1024 * 1024) as ws:
                    await ws.send(json.dumps({"type": "mse", "value": "avc1.640029,mp4a.40.2"}))
                    mime = json.loads(await asyncio.wait_for(ws.recv(), 10))
                    assert mime["type"] == "mse", mime
                    assert "avc1." in mime["value"] and "mp4a." in mime["value"]
                    fragments = []
                    while len(fragments) < 4:
                        packet = await asyncio.wait_for(ws.recv(), 5)
                        assert isinstance(packet, bytes)
                        fragments.append(packet)
                    sample = tmp_path / "synthetic.mp4"
                    sample.write_bytes(b"".join(fragments))
                    csrf = json.loads(payload)["csrf_token"]
                    # A second authenticated consumer records the same synthetic
                    # gateway alias, including native AAC or converted G.711 audio.
                    command_headers = {**headers, "Origin": origin, "X-CSRF-Token": csrf, "Content-Type": "application/json"}
                    _, started = await asyncio.to_thread(request, "/api/recording", b'{"action":"start"}', command_headers)
                    recording_id = json.loads(started)["active"]["id"]
                    await asyncio.sleep(2.5)
                    await asyncio.to_thread(request, "/api/recording", b'{"action":"stop"}', command_headers)
                    for _ in range(100):
                        _, status = await asyncio.to_thread(request, "/api/recording", None, headers)
                        if json.loads(status)["active"] is None:
                            break
                        await asyncio.sleep(0.1)
                    _, library = await asyncio.to_thread(request, "/api/recordings", None, headers)
                    item = next(item for item in json.loads(library)["items"] if item["id"] == recording_id)
                    assert item["state"] == "ready", item
                    _, clip = await asyncio.to_thread(request, f"/api/recordings/{recording_id}/download", None, headers)
                    (tmp_path / "recorded.mp4").write_bytes(clip)
                    await asyncio.to_thread(request, "/api/logout", b"", {**headers, "Origin": origin, "X-CSRF-Token": csrf})
                    with pytest.raises(ConnectionClosed) as revoked:
                        while True:
                            await asyncio.wait_for(ws.recv(), 3)
                    assert revoked.value.rcvd.code == 4401
                if os.getenv("CAMERA_BROWSER_SMOKE") == "1":
                    from playwright.async_api import async_playwright
                    async with async_playwright() as playwright:
                        browser = await playwright.chromium.launch(args=["--no-sandbox"], executable_path=os.getenv("CAMERA_BROWSER_EXECUTABLE"))
                        try:
                            page = await browser.new_page(viewport={"width": 1440, "height": 1000})
                            errors = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            browser_messages = []
                            page.on("console", lambda message: browser_messages.append(message.text))
                            def watch_socket(socket):
                                def received(payload):
                                    if isinstance(payload, str):
                                        browser_messages.append("WS " + payload[:512])
                                socket.on("framereceived", received)
                            page.on("websocket", watch_socket)
                            await page.goto(origin)
                            await page.get_by_label("Username", exact=True).fill("admin")
                            await page.get_by_label("Password", exact=True).fill("fixture-console-password")
                            await page.get_by_role("button", name="Sign in", exact=True).click()
                            try:
                                await page.wait_for_function("() => { const v=document.querySelector('video'); return v && !v.paused && v.readyState>=2 && v.videoWidth===320; }", timeout=20000)
                            except Exception:
                                print("Browser diagnostics:", browser_messages, errors)
                                print(await page.locator("body").inner_text())
                                print(await page.evaluate("() => {const v=document.querySelector('video');return v ? {paused:v.paused,ready:v.readyState,time:v.currentTime,width:v.videoWidth,error:v.error?.message,buffered:Array.from({length:v.buffered.length},(_,i)=>[v.buffered.start(i),v.buffered.end(i)])}:null}"))
                                raise
                            assert await page.locator(".viewer .status-chip").inner_text() == "Live"
                            await page.get_by_role("button", name="Unmute", exact=True).click()
                            assert await page.locator("video").evaluate("v => v.muted") is False
                            async with page.expect_download() as downloaded:
                                await page.get_by_role("button", name="Snapshot", exact=True).click()
                            download = await downloaded.value
                            jpeg = tmp_path / "browser-snapshot.jpg"
                            await download.save_as(jpeg)
                            assert jpeg.read_bytes().startswith(b"\xff\xd8")
                            assert await page.get_by_role("button", name="Pan left", exact=True).is_disabled()
                            await page.get_by_role("button", name="Settings", exact=True).click()
                            await page.get_by_role("heading", name="Camera Internet firewall").wait_for()
                            await page.get_by_role("button", name="Sign out", exact=True).click()
                            await page.get_by_role("heading", name="Sign in to your console").wait_for()
                            assert not errors, errors
                        finally:
                            await browser.close()
            finally:
                server.should_exit = True
                await asyncio.wait_for(server_task, 5)

        asyncio.run(scenario())
        decoded = subprocess.run([FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(tmp_path / "synthetic.mp4"),
                                  "-map", "0:v:0", "-frames:v", "1", "-f", "null", "-"], capture_output=True, timeout=5)
        assert decoded.returncode == 0, decoded.stderr.decode()
        recorded = tmp_path / "recorded.mp4"
        checked = subprocess.run([str(Path(FFMPEG).with_name("ffprobe")), "-v", "error", "-show_entries", "stream=codec_name", "-of", "json", str(recorded)], capture_output=True, timeout=5, check=True)
        assert {stream["codec_name"] for stream in json.loads(checked.stdout)["streams"]} == {"h264", "aac"}
        decoded_clip = subprocess.run([FFMPEG, "-v", "error", "-i", str(recorded), "-f", "null", "-"], capture_output=True, timeout=5)
        assert decoded_clip.returncode == 0, decoded_clip.stderr.decode()
    finally:
        for process in [producer, gateway]:
            if process is not None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
