# Local Camera Hub

A Home Assistant custom integration that adds the missing **review layer** for cheap and mixed-brand home cameras, entirely on your local network:

- event clips (motion / person) collected into Home Assistant,
- a per-camera, per-day timeline in the HA **Media** browser,
- clips pulled straight from the camera's own **SD card**, or recorded by HA,
- retention limits, so storage never fills up,
- a `local_camera_hub_clip_saved` event to drive notifications with the finished clip.

It does **not** replace your camera integrations. Live view, PTZ and settings stay with the integration that already does them well (for example [ICSee PTZ](https://github.com/dbuezas/icsee-ptz) for Xiongmai/XMEye cameras, Tapo Control or ONVIF). Local Camera Hub sits on top and handles events, clips and review.

> **Status: early development (alpha).** The Xiongmai SD-card module works against real hardware; the Home Assistant integration around it is being built. Not yet installable through HACS.

## Principles

- **Local only.** No cloud accounts, relays or telemetry. Cameras are contacted on the LAN only.
- **No firmware changes.** Nothing here updates, patches or replaces camera firmware.
- **Thin brand adapters.** Shared logic (events, storage, timeline, retention) is brand-independent; each camera family only implements "list recordings" and "fetch recording".
- **Small and reviewable.** No heavy NVR, no AI pipeline required. Works on a Raspberry Pi.

## Camera support

| Family | Live view / PTZ | SD-card clips | Status |
|---|---|---|---|
| Xiongmai / XMEye / ICSee / Sofia (DVRIP, TCP 34567) | via ICSee PTZ | list, download, convert to MP4 | **working (library)** |
| HA-recorded clips (any HA camera) | any | n/a — HA records from the stream | planned |
| TP-Link Tapo | via Tapo Control | planned | planned |
| Other brands | — | — | adapters welcome |

Tested hardware: Goke GK7201V300 PTZ camera, XM firmware `V5.02.R02` (2025), H.265 + G.711 audio. Cameras whose firmware only accepts *encrypted* DVRIP are not supported yet.

## Xiongmai SD-card tool

The library can be used on its own from any PC on the same network:

```sh
python tools/xm_sd.py CAMERA_IP list --hours 2
XM_PASSWORD=... python tools/xm_sd.py CAMERA_IP get --hours 2 --kind motion --out clips/
```

`get` downloads each recording over DVRIP and remuxes it (no re-encoding of video) into an MP4 with AAC audio. Requires `ffmpeg`.

## Development

```sh
python -m pytest tests
```

Tests include a fake DVRIP camera, so they need no hardware.

See [docs/DESIGN.md](docs/DESIGN.md) for the architecture and roadmap.

## Credits

- DVRIP protocol knowledge: [OpenIPC/python-dvr](https://github.com/OpenIPC/python-dvr) (MIT).
- Live view and PTZ for Xiongmai cameras: [dbuezas/icsee-ptz](https://github.com/dbuezas/icsee-ptz) (MIT).

## License

MIT
