"""Local access to Xiongmai (XMEye / ICSee / Sofia "DVRIP") camera SD-card recordings.

Everything here talks only to the camera on the local network (TCP 34567).
Protocol details follow the public python-dvr project (MIT) and observation of
real cameras. Only the plain (unencrypted) DVRIP transport is supported.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta

DEFAULT_PORT = 34567
_HEADER = struct.Struct("<BB2xII2xHI")  # head, version, session, sequence, msg id, length
_MSG_LOGIN = 1000
_MSG_FILE_QUERY = 1440
_MSG_PLAYBACK = 1420
_MSG_PLAYBACK_CLAIM = 1424
_MSG_PLAYBACK_DATA = 1426
_OK = (100, 515)
_TIME_FMT = "%Y-%m-%d %H:%M:%S"
_SOFIA_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_EVENT_RE = re.compile(r"\[([A-Z])\]")

# Recording kinds in XM file names, e.g. "18.20.37-18.20.57[M][@7c][0].h264"
EVENT_KINDS = {"M": "motion", "R": "regular", "A": "alarm", "H": "manual"}


class DvripError(Exception):
    """The camera refused a request or the connection failed."""


class AuthError(DvripError):
    """The camera rejected the username or password."""


def sofia_hash(password: str) -> str:
    """XM's 8-character password digest."""
    digest = hashlib.md5(password.encode()).digest()
    return "".join(
        _SOFIA_ALPHABET[(digest[2 * i] + digest[2 * i + 1]) % 62] for i in range(8)
    )


@dataclass(frozen=True)
class Recording:
    """One file on the camera's SD card."""

    name: str
    start: datetime
    end: datetime
    size_kb: int
    disk: int
    serial: int

    @property
    def kind(self) -> str:
        """motion / regular / alarm / manual / unknown, from the file name."""
        match = _EVENT_RE.search(self.name.rsplit("/", 1)[-1])
        return EVENT_KINDS.get(match.group(1), "unknown") if match else "unknown"

    @property
    def is_video(self) -> bool:
        return self.name.endswith(".h264")

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    @classmethod
    def from_json(cls, item: dict) -> Recording:
        return cls(
            name=item["FileName"],
            start=datetime.strptime(item["BeginTime"], _TIME_FMT),
            end=datetime.strptime(item["EndTime"], _TIME_FMT),
            size_kb=int(str(item.get("FileLength", "0")), 16)
            if str(item.get("FileLength", "0")).startswith("0x")
            else int(item.get("FileLength", 0)),
            disk=int(item.get("DiskNo", 0)),
            serial=int(item.get("SerialNo", 0)),
        )


class XiongmaiClient:
    """Minimal async DVRIP client: login, list and download SD recordings.

    One instance holds one TCP connection. Use it as an async context manager.
    """

    def __init__(
        self,
        host: str,
        username: str = "admin",
        password: str = "",
        port: int = DEFAULT_PORT,
        timeout: float = 10,
    ) -> None:
        self.host, self.port = host, port
        self.username, self.password = username, password
        self.timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._session = 0
        self._sequence = 0

    async def __aenter__(self) -> XiongmaiClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def connect(self) -> None:
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), self.timeout
            )
        except (OSError, TimeoutError) as err:
            raise DvripError(f"cannot connect to {self.host}:{self.port}: {err}") from err
        reply = await self._request(
            _MSG_LOGIN,
            {
                "EncryptType": "MD5",
                "LoginType": "DVRIP-Web",
                "PassWord": sofia_hash(self.password),
                "UserName": self.username,
            },
        )
        ret = reply.get("Ret")
        if ret in (203, 205):
            raise AuthError("wrong username or password")
        if ret not in _OK:
            raise DvripError(f"login failed (Ret {ret})")
        self._session = int(reply["SessionID"], 16)

    async def close(self) -> None:
        if self._writer:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except OSError:
                pass
        self._reader = self._writer = None

    # ----- framing -----

    def _send(self, msg_id: int, payload: dict) -> None:
        if not self._writer:
            raise DvripError("not connected")
        body = json.dumps(payload).encode() + b"\x0a\x00"
        header = _HEADER.pack(0xFF, 0, self._session, self._sequence, msg_id, len(body))
        self._sequence += 1
        self._writer.write(header + body)

    async def _read_packet(self) -> tuple[int, bytes]:
        if not self._reader:
            raise DvripError("not connected")
        try:
            header = await asyncio.wait_for(self._reader.readexactly(20), self.timeout)
            _, _, _, _, msg_id, length = _HEADER.unpack(header)
            body = (
                await asyncio.wait_for(self._reader.readexactly(length), self.timeout)
                if length
                else b""
            )
        except (asyncio.IncompleteReadError, OSError, TimeoutError) as err:
            raise DvripError(f"connection to {self.host} failed: {err}") from err
        return msg_id, body

    @staticmethod
    def _json(body: bytes) -> dict:
        text = body.rstrip(b"\x00\x0a ").decode(errors="replace")
        return json.loads(text) if text else {}

    async def _request(self, msg_id: int, payload: dict) -> dict:
        self._send(msg_id, payload)
        if self._writer:
            await self._writer.drain()
        _, body = await self._read_packet()
        return self._json(body)

    def _sid(self) -> str:
        return f"0x{self._session:08X}"

    # ----- recordings -----

    async def list_recordings(
        self, start: datetime, end: datetime, kind: str = "h264", channel: int = 0
    ) -> list[Recording]:
        """All recordings overlapping [start, end]. kind: "h264" (video) or "jpg"."""
        found: dict[str, Recording] = {}
        cursor = start
        for _ in range(200):  # the camera returns at most ~64 files per query
            reply = await self._request(
                _MSG_FILE_QUERY,
                {
                    "Name": "OPFileQuery",
                    "OPFileQuery": {
                        "BeginTime": cursor.strftime(_TIME_FMT),
                        "EndTime": end.strftime(_TIME_FMT),
                        "Channel": channel,
                        "DriverTypeMask": "0x0000FFFF",
                        "Event": "*",
                        "Type": kind,
                        "StreamType": "0x00000000",
                    },
                    "SessionID": self._sid(),
                },
            )
            if reply.get("Ret") not in _OK:
                break  # 102 or similar: nothing (more) in range
            batch = [Recording.from_json(item) for item in reply.get("OPFileQuery") or []]
            new = [r for r in batch if r.name not in found]
            for rec in new:
                found[rec.name] = rec
            if not new or len(batch) < 64:
                break
            cursor = max(r.start for r in new) + timedelta(seconds=1)
        return sorted(found.values(), key=lambda r: r.start)

    async def download(self, recording: Recording, channel: int = 0) -> bytes:
        """Raw XM-container bytes of one recording.

        Uses its own short-lived connection: cameras keep a connection busy after a
        playback session and refuse the next claim on it (Ret 103).
        """
        async with XiongmaiClient(
            self.host, self.username, self.password, self.port, self.timeout
        ) as dedicated:
            return await dedicated._download(recording, channel)

    async def _download(self, recording: Recording, channel: int) -> bytes:

        def playback(action: str) -> dict:
            return {
                "Name": "OPPlayBack",
                "OPPlayBack": {
                    "Action": action,
                    "Parameter": {
                        "PlayMode": "ByName",
                        "FileName": recording.name,
                        "StreamType": 0,
                        "Value": 0,
                        "TransMode": "TCP",
                        "Channel": channel,
                    },
                    "StartTime": recording.start.strftime(_TIME_FMT),
                    "EndTime": recording.end.strftime(_TIME_FMT),
                },
                "SessionID": self._sid(),
            }

        reply = await self._request(_MSG_PLAYBACK_CLAIM, playback("Claim"))
        if reply.get("Ret") not in _OK:
            raise DvripError(f"playback claim refused (Ret {reply.get('Ret')})")
        self._send(_MSG_PLAYBACK, playback("DownloadStart"))
        data = bytearray()
        while True:  # media packets until an empty one
            msg_id, body = await self._read_packet()
            if not body:
                break
            if msg_id == _MSG_PLAYBACK_DATA:
                data += body
            elif msg_id == _MSG_PLAYBACK + 1:
                ret = self._json(body).get("Ret")
                if ret not in _OK:
                    raise DvripError(f"download refused (Ret {ret})")
        self._send(_MSG_PLAYBACK, playback("DownloadStop"))  # no reply on many firmwares
        return bytes(data)


# ----- XM container -> elementary streams -----


@dataclass
class Demuxed:
    codec: str  # "hevc" or "h264"
    fps: int
    width: int
    height: int
    video: bytes  # Annex-B elementary stream
    audio: bytes  # G.711 A-law, 8 kHz mono
    frames: int


def demux(data: bytes) -> Demuxed:
    """Split an XM recording into its video and audio elementary streams.

    Frame headers: 00 00 01 FC (I-frame, 16 bytes), FD (P-frame, 8 bytes),
    FA (audio, 8 bytes), F9/FE (info/picture, 8 bytes).
    """
    i, video, audio = 0, bytearray(), bytearray()
    codec_id = fps = width = height = frames = 0
    while i + 8 <= len(data):
        if data[i : i + 3] != b"\x00\x00\x01":
            if len(data) - i < 4096:
                break  # padding at the end of a download
            raise ValueError(f"not an XM recording (bad frame header at byte {i})")
        kind = data[i + 3]
        if kind == 0xFC:
            if i + 16 > len(data):
                break
            codec_id, fps = data[i + 4], data[i + 5]
            width, height = data[i + 6] * 8, data[i + 7] * 8
            length = struct.unpack_from("<I", data, i + 12)[0]
            video += data[i + 16 : i + 16 + length]
            i += 16 + length
            frames += 1
        elif kind == 0xFD:
            length = struct.unpack_from("<I", data, i + 4)[0]
            video += data[i + 8 : i + 8 + length]
            i += 8 + length
            frames += 1
        elif kind == 0xFA:
            length = struct.unpack_from("<H", data, i + 6)[0]
            audio += data[i + 8 : i + 8 + length]
            i += 8 + length
        elif kind in (0xF9, 0xFE):
            length = struct.unpack_from("<H", data, i + 6)[0]
            i += 8 + length
        else:
            raise ValueError(f"unknown XM frame type {kind:#04x} at byte {i}")
    if not frames:
        raise ValueError("no video frames found")
    return Demuxed(
        codec="hevc" if codec_id == 3 else "h264",
        fps=fps or 12,
        width=width,
        height=height,
        video=bytes(video),
        audio=bytes(audio),
        frames=frames,
    )


def mp4_command(ffmpeg: str, demuxed: Demuxed, video_path: str, audio_path: str | None, out: str) -> list[str]:
    """ffmpeg arguments that wrap the elementary streams into a browser-friendly MP4."""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-f", demuxed.codec, "-r", str(demuxed.fps), "-i", video_path]
    if audio_path:
        cmd += ["-f", "alaw", "-ar", "8000", "-ac", "1", "-i", audio_path, "-c:a", "aac", "-b:a", "32k"]
    cmd += ["-c:v", "copy", "-tag:v", "hvc1" if demuxed.codec == "hevc" else "avc1",
            "-movflags", "+faststart", out]
    return cmd
