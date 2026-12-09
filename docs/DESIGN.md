# Design

## Goal

Make inexpensive home cameras reviewable from Home Assistant: every motion/person event becomes a playable clip in HA, organised by camera and day, with retention, without any cloud service and without a heavy NVR.

## Scope boundaries

- **In:** event capture, clip acquisition (from the camera SD card or from HA's stream), storage, timeline browsing (HA media source), retention, events for automations.
- **Out:** live view, PTZ, camera settings (owned by the brand integration), object detection / AI (camera-side detection is used), cloud features, firmware changes.

## Components

```
custom_components/local_camera_hub/
  __init__.py        config entry setup, event listeners
  config_flow.py     add a camera: HA camera entity + trigger sensor + clip source
  hub.py             per-camera pipeline: event -> clip -> store -> notify event
  storage.py         file layout, index, retention
  media_source.py    Media browser: camera / day / clip
  xiongmai.py        Xiongmai DVRIP adapter (SD list/download, container demux)
  adapters.py        ClipSource protocol + registry
```

### Clip sources (adapters)

```python
class ClipSource(Protocol):
    async def list_recordings(self, start, end) -> list[Recording]
    async def fetch(self, recording, target_path) -> None   # writes an MP4
```

- `xiongmai`: DVRIP on TCP 34567. One short-lived connection per download (cameras refuse a second playback claim on the same connection). The XM container (`00 00 01 FC/FD/FA/F9`) is demuxed in Python; ffmpeg only remuxes (`-c:v copy`), so it is cheap on a Pi.
- `ha_record`: records from the HA camera stream with `camera.record` and lookback. Works for any camera, including ones without an SD card.
- `tapo` (planned): Tapo's local recordings API via the existing Tapo Control integration's library.

### Pipeline

1. A trigger entity (for example the brand integration's motion binary sensor) turns on.
2. After the event ends plus a settle delay (the camera finishes writing the SD file), the hub asks the source for recordings overlapping the event window.
3. New recordings are fetched to `/media/local_camera_hub/<camera>/<YYYY-MM-DD>/<HHMMSS>_<kind>.mp4` with a JPEG thumbnail.
4. The hub fires `local_camera_hub_clip_saved` with camera, start, end, kind, media path and a URL usable in notifications.
5. Retention runs hourly: delete clips older than N days, then oldest-first above a size cap.

### Configuration (per camera)

| Option | Default |
|---|---|
| Camera entity | — |
| Trigger entity | the camera's motion sensor |
| Clip source | `xiongmai` (host/user/password) or `ha_record` |
| Keep clips (days) | 14 |
| Size cap (GB) | 5 |
| Pull mode | `events` (only clips around triggers) or `all_motion` (every motion file on the SD card) |

## Security

- Credentials are stored only in the HA config entry.
- Debug logs never include passwords or session IDs.
- No outbound connections other than to the configured cameras.

## Roadmap

1. Xiongmai library: list / download / demux + tests ✔
2. HA integration MVP: config flow, Xiongmai source, storage, media source, retention, saved-clip event.
3. `ha_record` source for cameras without an SD card.
4. Tapo source.
5. Lovelace card (timeline) if the Media browser is not enough.
