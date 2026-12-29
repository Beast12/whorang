# WhoRang Doorbell — Documentation

WhoRang saves a snapshot whenever your doorbell rings, along with the time, weather, an optional AI description, and optional recognised visitor. Events are shown in a panel inside Home Assistant.

Core capture, storage, and face recognition run locally on your Home Assistant machine. Optional AI descriptions and notifications send data only to the services you configure.

---

## Quick start

1. **Install and start WhoRang Doorbell** from the Home Assistant app store.
2. Open **WhoRang Doorbell** in the sidebar.
3. **Settings → Camera**: choose your camera entity (recommended) or enter a URL. Click **Save Settings**, then **Test Connection**.
4. **Settings → Doorbell Trigger**: select your doorbell sensor or event entity, enable **Automatic trigger**, and click **Save Trigger**. Wait for the green **Listening** badge.
5. **Optional:** set up **Public Image**, **Weather**, **AI Description**, **Notifications**, and **Face Recognition**.
6. Click **Test Ring** on the Dashboard to verify the whole flow. **Test Ring runs the real pipeline and sends real notifications.**

The Dashboard shows a **Finish Setup** checklist on a new setup; you can dismiss it once done.

---

## How a ring works

1. WhoRang receives the ring from your doorbell sensor/event (or from the REST endpoint).
2. It captures a snapshot from your camera — or uses a press-time snapshot passed by a custom automation.
3. In parallel it runs optional AI description, face recognition, and weather lookup.
4. The event is saved, and notifications are started immediately.
5. Face and weather results are attached to the event, Home Assistant sensors are updated, and the `doorbell_ring` event is fired.

**Duplicate protection:** rings within 10 seconds of the previous ring are ignored. This 10-second debounce is shared by Automatic trigger and the REST endpoint.

---

## Install

1. In Home Assistant, go to **Settings → Apps** (called **Add-ons** in older versions).
2. Click **⋮ → Repositories**, add `https://github.com/Beast12/whorang`, and close the dialog.
3. Find **WhoRang Doorbell** and click **Install**.
4. Click **Start**. The **WhoRang Doorbell** panel appears in the sidebar.

Supported architectures: **amd64** and **aarch64**.

---

## Doorbell trigger

### Automatic trigger (recommended)

1. Open the WhoRang panel → **Settings → Doorbell Trigger**.
2. In **Doorbell Sensor / Event Entity**, choose your doorbell entity. Likely doorbell entities are sorted first and marked with **★**; if there is exactly one match it is preselected.
3. Turn on **Automatic trigger (recommended)**.
4. Click **Save Trigger**.

No `rest_command`, YAML, automation, or restart is needed. The status badge should show **Listening** and the entity it is subscribed to.

How triggers work:

- **`binary_sensor.*`** — fires when the sensor turns on (`off` → `on`).
- **`event.*`** — fires when its event type is `ring`, `doorbell`, `door_bell`, `bell`, or `chime`.

Use **Test Ring** on the Dashboard or in the trigger card to check the complete pipeline. It captures a snapshot, runs AI/face/weather if enabled, sends notifications, and updates sensors/events.

> Use **Automatic trigger** or a manual automation, not both. If both call WhoRang, the first ring wins and the second is ignored by the 10-second debounce.

### Manual automation or REST API (advanced)

Use this only if you need custom actions or want to call WhoRang from your own automation/script. The endpoint is:

```
POST http://<addon-hostname>:8099/api/doorbell/ring
```

The add-on hostname has the form `<hash>-whorang` (for example `a48cb117-whorang`). Find it on the app's **Info** page, or let the Trigger Helper fill it in for you.

**Option A — generate the YAML in Settings**

Open **Settings → Doorbell Trigger → Manual automation (advanced)** and click **Copy automation YAML**. The generated YAML includes your real add-on hostname. If a camera entity is configured, it also generates an automation that snapshots at the moment of the press and passes `image_path` to WhoRang to reduce capture latency.

**Option B — add it yourself**

Add a `rest_command` to `configuration.yaml`:

```yaml
rest_command:
  doorbell_ring:
    url: "http://<addon-hostname>:8099/api/doorbell/ring"
    method: POST
```

Create an automation:

```yaml
alias: Doorbell ring
triggers:
  - trigger: state
    entity_id: binary_sensor.your_doorbell_sensor
    from: "off"
    to: "on"
actions:
  - action: rest_command.doorbell_ring
```

For an `event.*` doorbell entity, omit `from`/`to`:

```yaml
triggers:
  - trigger: state
    entity_id: event.your_doorbell_event
```

Restart Home Assistant after editing `configuration.yaml` so the new `rest_command` is loaded.

**Low-latency (press-time) snapshot**

WhoRang normally captures ~0.5–2 seconds after the ring. To capture at the exact moment of the press, snapshot the camera first and pass the file path as `image_path`:

```yaml
rest_command:
  doorbell_ring:
    url: "http://<addon-hostname>:8099/api/doorbell/ring"
    method: POST
    content_type: "application/x-www-form-urlencoded"
    payload: "image_path={{ image_path | default('') }}"

alias: Doorbell ring
triggers:
  - trigger: state
    entity_id: binary_sensor.your_doorbell_sensor
    from: "off"
    to: "on"
variables:
  snapshot_path: "/config/www/whorang_last_press.jpg"
actions:
  - action: camera.snapshot
    target:
      entity_id: camera.your_doorbell_camera
    data:
      filename: "{{ snapshot_path }}"
  - action: rest_command.doorbell_ring
    data:
      image_path: "{{ snapshot_path }}"
```

WhoRang log shows `Using pre-captured snapshot` when this works; otherwise it captures from your configured camera as usual.

**REST endpoint details**

- Method: `POST`
- Optional form fields: `image_path` (existing snapshot file to use) and `ai_message` (skip the AI call and use this text)
- Returns JSON such as `{"success": true, "event_id": 42, ...}`
- If another ring happened within 10 seconds, returns `{"success": true, "debounced": true, ...}`

---

## Settings reference

All daily settings are in the web panel under **Settings**. Saved values are stored in `<storage_path>/config/settings.json` and persist across restarts.

### Camera

- **HA Entity** (recommended) — pick a `camera.*` entity from Home Assistant. WhoRang captures through Home Assistant's camera proxy.
- **Manual URL** — enter an RTSP (`rtsp://...`) or HTTP snapshot URL.
- Click **Test Connection** to check the source, then **Save Settings**.
- If both are configured, **Camera Entity** takes priority.

### Storage

- **Disk Usage** — current storage fill level.
- **Retention (Days)** — 1–365; events older than this are removed when the app shuts down/restarts or when you click **Cleanup Old Data**.
- **Storage Path** — default `/share/doorbell`. Changing it does not move existing files.
- **Cleanup Old Data** — delete events older than the retention period now.
- **Refresh** — reload disk usage.

### Public Image

- Path to a folder where WhoRang writes a copy of each snapshot so Home Assistant can serve it at `/local/...`.
- **Must be under `/config/www`** (or a subfolder). Recommended: `/config/www/whorang`, which is served at `/local/whorang/<filename>`.
- Required for **AI descriptions** and **images in push notifications**.
- If you enable AI Description or Notifications while this is empty, WhoRang automatically fills in `/config/www/whorang`. You can change it or click **Use recommended path**.
- Retention cleanup deletes event images, face crops, and the matching snapshot copies in this public folder (by filename). Copies left in a previously configured folder are not cleaned up.

### Doorbell Trigger

See [Doorbell trigger](#doorbell-trigger) above. The card includes:

- **Automatic trigger (recommended)** switch
- **Doorbell Sensor / Event Entity** picker with ★ markers for likely doorbells
- Live status badge: **Listening**, **Connecting…**, **Automatic trigger off**, **Select an entity**, or **Connection error**
- **Save Trigger** and **Test Ring**
- **Manual automation (advanced)** with **Copy automation YAML**

### Weather

Select any `weather.*` entity. Each ring attaches the condition, temperature, and humidity from that entity. The `sensor.doorbell_last_weather` sensor shows the condition and temperature (for example `Cloudy, 8°C`).

### AI Description

Requires the [LLM Vision](https://github.com/valentinfrlch/ha-llmvision) integration installed and configured in Home Assistant, plus **Public Image** set.

| Setting | Default | What it does |
|---------|---------|--------------|
| Enable AI-generated description | off | Call LLM Vision with the snapshot on each ring |
| Provider | — | Select your LLM Vision provider (the integration handles the model choice) |
| Prompt | Sarcastic one-liner | Instructions sent with the image |
| Max tokens | 100 | Response length limit (slider 50–200) |
| Default message | `Someone is at the door` | Used when AI is disabled or the call fails |

If no AI description is available, the **Default message** is saved as the event comment and used in notifications.

### Notifications

**HA Push**

- Tick any Home Assistant `notify.*` services you want to notify on each ring. Click **Refresh** if the list is empty after adding a new notify service.
- Mobile app, Telegram, and HTML5 services receive the description, title, and snapshot image when **Public Image** is set.
- TTS, Alexa Media, and Google services receive the message text only.
- Other notify services receive the full title/message/image payload; Home Assistant ignores fields the service does not support.
- **Include recognised visitor in message** (off by default) — when enabled with Face Recognition, notification messages (including Google broadcasts) are prefixed with the recognised person's name, e.g. `Alice: A delivery driver with a parcel`. Unknown visitors keep the normal message. Notifications may wait up to 5 seconds for face recognition when this option is on; leave it off to keep the fastest notification timing.
- Click **Save**, then **Test Notification** to test your selected services. The test sends a real notification.

**Webhook / Gotify**

- Optional URL. If the URL contains `/message` (Gotify), WhoRang sends a Gotify payload with `title`, `message`, `priority` (5), and metadata.
- Any other URL receives a generic JSON POST on each ring:

```json
{
  "title": "Doorbell",
  "message": "A delivery driver with a parcel",
  "event": "doorbell_ring",
  "event_id": 42,
  "image_path": "/share/doorbell/images/doorbell_20261221_140258_677061.jpg",
  "ai_message": "A delivery driver with a parcel",
  "timestamp": "2026-12-21T14:02:58.677061+00:00"
}
```

### Face Recognition

Optional; disabled by default. Enabling it adds about 2–5 seconds to startup and uses noticeable CPU. **Not recommended on a Raspberry Pi unless you need it.**

| Setting | Default | What it does |
|---------|---------|--------------|
| Enable Face Recognition | off | Load the InsightFace model at startup |
| Model | `buffalo_sc` | `buffalo_sc` fast (~100 MB), `buffalo_s` balanced (~200 MB), `buffalo_l` accurate (~300 MB) |
| Recognition Threshold | 0.45 | Matching strictness (range 0.10–0.99). Higher = stricter (fewer false matches); lower = more lenient |

Models download once on first use and are cached in `<storage_path>/insightface_models`. Changing the model in Settings reloads it immediately; if the new model fails to load, the previous model stays active.

### Home Assistant

**Long-lived Access Token** is optional and only needed if you run WhoRang outside Home Assistant's Supervisor. Inside Home Assistant, the add-on uses the Supervisor token automatically.

### System and Statistics

Shows the app version, database type, camera connection status, and event statistics.

---

## Home Assistant integration

### Sensors

WhoRang updates these automatically. Face recognition sensors are created only when face recognition is enabled.

| Entity | Friendly name | Description |
|--------|---------------|-------------|
| `sensor.doorbell_last_event` | Doorbell Last Event | Latest ring timestamp (UTC ISO). Attributes: `event_id`, `description` |
| `sensor.doorbell_total_events` | Doorbell Total Events | Total stored rings (`events`) |
| `sensor.doorbell_today_count` | Doorbell Today | Rings recorded today (`events`) |
| `sensor.doorbell_last_weather` | Doorbell Last Weather | Weather at the last ring, e.g. `Cloudy, 8°C` |
| `binary_sensor.doorbell_person_detected` | Doorbell Person Detected | On for 30 seconds after a ring |
| `sensor.doorbell_last_visitor` | Doorbell Last Visitor | Last recognised name, or `Unknown` when no known face matched |
| `sensor.doorbell_last_visitor_confidence` | Doorbell Last Visitor % | Confidence 0–100% for the matched visitor, or `unknown` |

UI timestamps use Home Assistant's configured timezone; stored timestamps are UTC.

### Event

Every ring fires `doorbell_ring`:

```json
{
  "event_id": 42,
  "timestamp": "2026-12-21T14:02:58.677061+00:00",
  "image_path": "/share/doorbell/images/doorbell_20261221_140258_677061.jpg",
  "ai_message": "A delivery driver with a parcel"
}
```

Example automation:

```yaml
alias: Notify me on doorbell ring
triggers:
  - trigger: event
    event_type: doorbell_ring
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: Doorbell
      message: "{{ trigger.event.data.ai_message or 'Someone is at the door' }}"
```

---

## Persons and face recognition

Open **Persons** in the WhoRang panel.

### Known tab

- **Add person** — enter a name and choose a clear face photo, then click **Add**.
- If the photo contains several faces, WhoRang picks the face matching that person's existing samples, or the largest/clearest face for a new person. Tiny or blurry faces are rejected.
- Click a person's name or avatar to view/manage samples, add more samples, or remove individual samples.
- Use the pencil to rename; use the trash icon to delete a person.
- **Tip:** 3–5 clear, well-lit photos from different angles give the best accuracy. More samples improve matching.

### Unrecognised tab

- Each unrecognised face from a ring appears here as a crop. The sidebar badge shows how many are waiting.
- Click one or more crops to select them.
- Assign to an existing person, create a new person with the **New name…** field, or **Dismiss** them.
- **Select all** / **Clear selection** work for batch assignment or dismissal.

### On your events

When a face is recognised, the image viewer in the Dashboard/Gallery shows a bounding box with the person's name and match confidence.

---

## Storage layout

Default storage path: `/share/doorbell`

```
/share/doorbell/
├── database/doorbell.db       SQLite event database
├── images/                    Event snapshots
├── persons/                   Known persons and sample thumbnails
├── face_crops/                Unrecognised face crops
├── insightface_models/        Cached InsightFace models
└── config/settings.json       Saved web UI settings
```

Public image copies for AI/notifications are written to **Public Image** (default recommended path `/config/www/whorang`).

---

## Add-on Configuration tab defaults

These options in the Home Assistant **Configuration** tab provide starting defaults. For day-to-day changes, use the web panel **Settings** page; values saved there are stored in `settings.json` and used on restart.

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `camera_entity` | string | `""` | HA camera entity, e.g. `camera.front_door` — recommended |
| `camera_url` | string | placeholder `rtsp://192.168.1.100:554/stream` | RTSP or HTTP URL; replace with your real URL if used |
| `storage_path` | string | `/share/doorbell` | Where events, images, and database are stored |
| `retention_days` | int (1–365) | `30` | Remove events older than this during cleanup (app shutdown/restart or Cleanup Old Data) |
| `notification_webhook` | string | `""` | Gotify or generic webhook URL |
| `ha_access_token` | string | `""` | Long-lived HA token; only needed outside the Supervisor |
| `face_recognition_enabled` | bool | `false` | Enable InsightFace face recognition |
| `face_recognition_model` | string | `buffalo_sc` | `buffalo_sc`, `buffalo_s`, or `buffalo_l` |

Weather, AI description, notify services, public image, and doorbell trigger settings are configured in the web panel and saved to `settings.json`.

---

## Troubleshooting

**No events appear**

- Open the Dashboard **Finish Setup** checklist and complete Camera and Doorbell Trigger.
- In **Settings → Doorbell Trigger**, confirm the badge says **Listening** and the subscribed entity is your doorbell sensor.
- Run **Test Ring** (remember it sends real notifications).
- Wait at least 10 seconds between tests/rings; the debounce ignores rapid repeats.
- Check the app log: **Settings → Apps → WhoRang Doorbell → Log**.
- If you also use a manual automation, make sure it calls WhoRang correctly; consider using only Automatic trigger.

**Camera capture fails**

- Use **Settings → Camera → Test Connection**.
- For an HA camera entity, confirm the entity exists and is available in Home Assistant.
- For RTSP, test the URL in VLC; for HTTP, open the snapshot URL in a browser.
- Check the app log for capture errors.

**AI description is missing**

- Confirm the [LLM Vision](https://github.com/valentinfrlch/ha-llmvision) integration is installed and configured in HA.
- Enable **AI Description**, select a **Provider**, and set **Public Image** under `/config/www`.
- Check the app log; on failure WhoRang falls back to your **Default message**.

**No image in push notifications**

- Set **Public Image** to a folder under `/config/www` (recommended `/config/www/whorang`).
- Use a service that supports images (mobile app, Telegram, HTML5). TTS/Alexa/Google services are text-only.
- Click **Test Notification** and check the app log.

**Trigger badge says Connecting or Connection error**

- Select the entity and click **Save Trigger** again.
- Check the app log for WebSocket/subscription errors.
- Confirm the add-on has Home Assistant API access (enabled by default) and restart the app if needed.

**Face recognition is not matching correctly**

- Add 3–5 clear, well-lit face samples per person.
- Try the more accurate `buffalo_l` model.
- Lower **Recognition Threshold** slightly to make matching more lenient, or raise it to reduce false matches.
- Check the app log for model download/loading errors.

**Storage is filling up**

- Lower **Retention (Days)** and click **Cleanup Old Data**.
- Clear old files in the **Public Image** folder if you use AI or image notifications.

---

## API overview

The web panel footer links to `/docs`. Common endpoints:

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/health` | Health check and version |
| `POST` | `/api/doorbell/ring` | Trigger a ring (optional form fields: `ai_message`, `image_path`) |
| `GET` | `/api/events?limit=50&offset=0` | List events |
| `POST` | `/api/events/{event_id}/comment` | Update an event comment (form field: `comment`) |
| `POST` | `/api/events/delete` | Delete events (form field: comma-separated `event_ids`) |
| `GET` | `/api/images/{image_name}` | Serve an event image |
| `GET` / `POST` | `/api/settings` | Read or update settings (JSON) |
| `GET` | `/api/integration/status` | Trigger listener and setup status |
| `GET` | `/api/stats` | Event statistics |

---

## Support

- **Issues**: https://github.com/Beast12/whorang/issues
- **Repository**: https://github.com/Beast12/whorang
- **Changelog**: [CHANGELOG.md](CHANGELOG.md)
