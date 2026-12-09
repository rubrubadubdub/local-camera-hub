import asyncio
import json
import struct
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "local_camera_hub"))
import xiongmai as xm  # noqa: E402

HDR = struct.Struct("<BB2xII2xHI")


def test_sofia_hash_known_values():
    assert xm.sofia_hash("") == "tlJwpbo6"  # the well-known XM empty-password digest
    assert len(xm.sofia_hash("anything")) == 8


def test_recording_from_json_and_kind():
    rec = xm.Recording.from_json({
        "BeginTime": "2026-01-02 10:00:01", "EndTime": "2026-01-02 10:00:21",
        "DiskNo": 0, "FileLength": "0x0000062e", "SerialNo": 0,
        "FileName": "/idea0/2026-01-02/001/10.00.01-10.00.21[M][@7c][0].h264",
    })
    assert rec.kind == "motion"
    assert rec.is_video
    assert rec.size_kb == 0x62E
    assert rec.duration.total_seconds() == 20
    other = xm.Recording.from_json({**{"BeginTime": "2026-01-02 10:00:01", "EndTime": "2026-01-02 10:00:01"},
                                    "FileName": "/idea1/x/10.00.01-10.00.01[R][@1][0].jpg"})
    assert other.kind == "regular" and not other.is_video


def make_xm(frames=3, audio_chunks=2, codec=3):
    out = bytearray()
    vps = b"\x00\x00\x00\x01\x40\x01" + b"\x11" * 10
    out += b"\x00\x00\x01\xfc" + bytes([codec, 12, 240, 135]) + b"\x00" * 4 + struct.pack("<I", len(vps)) + vps
    for _ in range(frames - 1):
        p = b"\x00\x00\x00\x01\x02\x01" + b"\x22" * 20
        out += b"\x00\x00\x01\xfd" + struct.pack("<I", len(p)) + p
    for _ in range(audio_chunks):
        a = b"\xd5" * 320
        out += b"\x00\x00\x01\xfa" + bytes([0x0e, 0x02]) + struct.pack("<H", len(a)) + a
    info = b"x" * 12
    out += b"\x00\x00\x01\xf9" + bytes([1, 0]) + struct.pack("<H", len(info)) + info
    return bytes(out)


def test_demux_hevc_with_padding():
    d = xm.demux(make_xm() + b"\xff" * 530)
    assert (d.codec, d.fps, d.width, d.height, d.frames) == ("hevc", 12, 1920, 1080, 3)
    assert len(d.audio) == 640
    assert d.video.startswith(b"\x00\x00\x00\x01\x40\x01")


def test_demux_rejects_garbage():
    with pytest.raises(ValueError):
        xm.demux(b"\x12" * 10000)


def test_mp4_command():
    d = xm.demux(make_xm(codec=2))
    cmd = xm.mp4_command("ffmpeg", d, "v.bin", "a.bin", "out.mp4")
    assert cmd[cmd.index("-f") + 1] == "h264" and "avc1" in cmd and cmd[-1] == "out.mp4"


class FakeCamera:
    """Speaks just enough DVRIP for login, file query and download."""

    def __init__(self, password=""):
        self.password_hash = xm.sofia_hash(password)
        self.payload = make_xm()
        self.files = [{
            "BeginTime": "2026-01-02 10:00:01", "EndTime": "2026-01-02 10:00:21", "DiskNo": 0,
            "FileLength": "0x00000002", "SerialNo": 0,
            "FileName": "/idea0/2026-01-02/001/10.00.01-10.00.21[M][@7c][0].h264"}]

    @staticmethod
    def pkt(msg, body, sid=7):
        return HDR.pack(0xFF, 0, sid, 0, msg, len(body)) + body

    def js(self, msg, obj):
        return self.pkt(msg, json.dumps(obj).encode() + b"\x0a\x00")

    async def handle(self, reader, writer):
        try:
            while True:
                _, _, _, _, msg, ln = HDR.unpack(await reader.readexactly(20))
                req = json.loads((await reader.readexactly(ln)).rstrip(b"\x00\x0a"))
                if msg == 1000:
                    ok = req["PassWord"] == self.password_hash
                    writer.write(self.js(1001, {"Ret": 100 if ok else 203, "SessionID": "0x00000007"}))
                elif msg == 1440:
                    writer.write(self.js(1441, {"Ret": 100, "OPFileQuery": self.files}))
                elif msg == 1424:
                    writer.write(self.js(1425, {"Ret": 100}))
                elif msg == 1420 and req["OPPlayBack"]["Action"] == "DownloadStart":
                    for i in range(0, len(self.payload), 50):
                        writer.write(self.pkt(1426, self.payload[i:i + 50]))
                    writer.write(self.pkt(1426, b""))
                await writer.drain()
        except asyncio.IncompleteReadError:
            writer.close()


async def _with_camera(cam, coro):
    server = await asyncio.start_server(cam.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        return await coro(port)
    finally:
        server.close()
        await server.wait_closed()


def test_client_list_and_download():
    cam = FakeCamera()

    async def run(port):
        async with xm.XiongmaiClient("127.0.0.1", port=port) as c:
            recs = await c.list_recordings(datetime(2026, 1, 2), datetime(2026, 1, 3))
            assert [r.kind for r in recs] == ["motion"]
            return await c.download(recs[0])

    data = asyncio.run(_with_camera(cam, run))
    assert data == cam.payload
    assert xm.demux(data).frames == 3


def test_client_wrong_password():
    cam = FakeCamera(password="secret")

    async def run(port):
        async with xm.XiongmaiClient("127.0.0.1", port=port, password="wrong"):
            pass

    with pytest.raises(xm.AuthError):
        asyncio.run(_with_camera(cam, run))
