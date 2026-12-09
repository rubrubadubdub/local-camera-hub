"""List and download Xiongmai camera SD-card recordings over the LAN.

Examples:
  python tools/xm_sd.py HOST list --hours 2
  python tools/xm_sd.py HOST get --hours 2 --kind motion --out clips/

The password is read from the XM_PASSWORD environment variable, or asked for
(hidden) with --ask-password. Nothing leaves the local network.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "local_camera_hub"))
import xiongmai as xm  # noqa: E402


def to_mp4(raw: bytes, out: Path, ffmpeg: str = "ffmpeg") -> None:
    d = xm.demux(raw)
    with tempfile.TemporaryDirectory() as tmp:
        v, a = Path(tmp, "v.bin"), Path(tmp, "a.bin")
        v.write_bytes(d.video)
        a.write_bytes(d.audio)
        subprocess.run(xm.mp4_command(ffmpeg, d, str(v), str(a) if d.audio else None, str(out)), check=True)


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("host")
    p.add_argument("action", choices=["list", "get"])
    p.add_argument("--user", default="admin")
    p.add_argument("--ask-password", action="store_true")
    p.add_argument("--hours", type=float, default=1.0, help="look back this many hours")
    p.add_argument("--kind", default=None, help="motion / regular / alarm / manual")
    p.add_argument("--out", default="clips")
    args = p.parse_args()
    password = getpass.getpass("Camera password: ") if args.ask_password else os.environ.get("XM_PASSWORD", "")

    end = datetime.now()
    start = end - timedelta(hours=args.hours)
    async with xm.XiongmaiClient(args.host, args.user, password) as cam:
        recs = [r for r in await cam.list_recordings(start, end) if not args.kind or r.kind == args.kind]
        for r in recs:
            print(f"{r.start:%Y-%m-%d %H:%M:%S}  {r.duration.seconds:4d}s  {r.kind:8s} {r.size_kb:6d} KB  {r.name}")
        if args.action == "get":
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            for r in recs:
                target = out / f"{r.start:%Y%m%d_%H%M%S}_{r.kind}.mp4"
                to_mp4(await cam.download(r), target)
                print("saved", target)


if __name__ == "__main__":
    asyncio.run(main())
