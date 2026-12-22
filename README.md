# WhoRang — Doorbell History for Home Assistant

[![Version](https://img.shields.io/badge/version-1.0.183-blue.svg)](https://github.com/Beast12/whorang/releases)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](https://opensource.org/license/mit)
[![Home Assistant App](https://img.shields.io/badge/Home%20Assistant-App-blue.svg)](https://www.home-assistant.io/)
[![Build](https://github.com/Beast12/whorang/actions/workflows/build.yml/badge.svg)](https://github.com/Beast12/whorang/actions/workflows/build.yml)

WhoRang is a Home Assistant app (add-on) that saves a snapshot every time your doorbell rings, together with the time, weather, and an optional AI description or recognised visitor. Everything appears in a simple panel inside Home Assistant.

It works on Home Assistant OS / Supervised on **amd64** and **aarch64** (64-bit ARM, e.g. Raspberry Pi 4/5 running 64-bit Home Assistant OS).

## What you get

- **Doorbell history** — every ring is saved with a snapshot, timestamp, weather, and comment
- **No YAML needed** — WhoRang listens directly to your doorbell sensor or event entity
- **Web panel** — Dashboard, Gallery, Persons, and Settings inside Home Assistant
- **Notifications** — send rings to your phone or other HA notify services, Gotify, or a webhook
- **Optional AI description** — one-liner from the [LLM Vision](https://github.com/valentinfrlch/ha-llmvision) integration
- **Optional face recognition** — name known visitors and review unrecognised faces (local processing)
- **Home Assistant sensors and events** — use rings in your own dashboards and automations

> Snapshots, storage, and face recognition run locally on your Home Assistant machine. Optional AI descriptions and notifications send data only to the services you configure.

---

## Install

1. In Home Assistant, go to **Settings → Apps** (called **Add-ons** in older versions).
2. Click **⋮ → Repositories**, paste `https://github.com/Beast12/whorang`, and click **Add**.
3. Find **WhoRang Doorbell** in the app store and click **Install**.
4. Click **Start**, then open **WhoRang Doorbell** from the Home Assistant sidebar.

---

## First setup (about 5 minutes)

1. **Camera** — open the WhoRang panel → **Settings → Camera**. Choose **HA Entity** (recommended) and pick your doorbell camera, or choose **Manual URL** for an RTSP/HTTP snapshot URL. Click **Save Settings**, then **Test Connection**.
2. **Doorbell trigger** — in **Settings → Doorbell Trigger**, pick your doorbell sensor or event entity. Doorbell-like entities are sorted first and marked with **★**. Turn on **Automatic trigger** and click **Save Trigger**. The badge should change to **Listening** with your entity name.
3. **Public image (recommended)** — needed for AI descriptions and images in phone notifications. When you enable AI or notifications, WhoRang automatically uses `/config/www/whorang` if no path is set.
4. **Optional extras** — configure **Weather**, **AI Description** (requires the LLM Vision integration in HA), **Notifications**, and **Face Recognition** as needed.
5. **Test** — use **Test Ring** on the Dashboard (or wait for a real ring). It runs the full capture, AI, notification, sensor, and event pipeline. **Test Ring sends real notifications.**

> Use **either** Automatic trigger **or** a manual Home Assistant automation, not both. WhoRang ignores duplicate rings within 10 seconds, but one trigger path is simpler.

---

## Home Assistant entities

WhoRang creates these entities automatically:

| Entity | What it shows |
|--------|---------------|
| `sensor.doorbell_last_event` | Timestamp of the latest ring (attributes: `event_id`, `description`) |
| `sensor.doorbell_total_events` | Total rings recorded |
| `sensor.doorbell_today_count` | Rings recorded today |
| `sensor.doorbell_last_weather` | Weather at the last ring, e.g. `Cloudy, 8°C` |
| `binary_sensor.doorbell_person_detected` | On for 30 seconds after a ring |
| `sensor.doorbell_last_visitor` | Last recognised visitor, or `Unknown` (face recognition enabled only) |
| `sensor.doorbell_last_visitor_confidence` | Match confidence 0–100% or `unknown` (face recognition enabled only) |

Each ring also fires a `doorbell_ring` event with `event_id`, `timestamp`, `image_path`, and `ai_message`. See [DOCS.md](doorbell-addon/DOCS.md) for examples.

---

## The web panel

| Page | What it does |
|------|--------------|
| **Dashboard** | Setup checklist, recent events, storage usage; select and delete events or edit comments |
| **Gallery** | Event cards with date filter, image viewer, face overlays, comments, and Load More |
| **Persons** | Add and manage known people, plus review and assign unrecognised faces |
| **Settings** | Camera, storage, public image, trigger, weather, AI, notifications, face recognition |

---

## Optional features

### Notifications

In **Settings → Notifications**, tick the Home Assistant `notify.*` services that should receive each ring, and/or enter a webhook URL. Use **Test Notification** to check your setup.

- Phone/Telegram/HTML5 notifications include the snapshot when **Public Image** is configured.
- TTS/Alexa/Google services receive the message text only.
- Enable **Include recognised visitor in message** to prefix notifications (including Google broadcasts) with the detected person's name when face recognition is enabled; unknown visitors keep the normal message.
- Gotify URLs (containing `/message`) are detected automatically; other URLs receive a generic JSON POST.

### AI description

Install and configure the [LLM Vision](https://github.com/valentinfrlch/ha-llmvision) integration in Home Assistant, then enable **AI Description** in WhoRang and select your LLM Vision provider. If the call fails, WhoRang uses your **Default message**.

### Face recognition

Optional and disabled by default; it adds a few seconds to startup and uses CPU (**not recommended for a Raspberry Pi unless needed**). Enable it in **Settings → Face Recognition**, then open **Persons** to add people and photos. Upload 3–5 clear, well-lit photos per person for best results. Unrecognised faces appear under the **Unrecognised** tab, where you can assign them to a person or dismiss them.

---

## Manual automation or REST API (advanced)

Most users should use **Automatic trigger**. If you need custom automation logic, you can call WhoRang from Home Assistant:

```yaml
rest_command:
  doorbell_ring:
    url: "http://<addon-hostname>:8099/api/doorbell/ring"
    method: POST
```

The add-on hostname looks like `<hash>-whorang` and is shown on the app's **Info** page. The **Settings → Doorbell Trigger → Manual automation (advanced)** section generates the full YAML for you, including an optional press-time snapshot to reduce capture delay. See [AUTOMATION.md](doorbell-addon/AUTOMATION.md) for examples.

---

## Troubleshooting

| Problem | Try this |
|---------|----------|
| No events appear | Check the Dashboard **Finish Setup** checklist, confirm the trigger badge says **Listening**, and run **Test Ring**. Wait 10 seconds between tests. |
| Camera capture fails | Click **Test Connection** in Camera settings; verify the camera entity is available in HA, or test an RTSP/HTTP URL in VLC. |
| AI description missing | Confirm LLM Vision is installed and configured in HA, a provider is selected in WhoRang, and **Public Image** is set. Check the app log. |
| No image in push notification | Set **Public Image** to a folder under `/config/www` (default `/config/www/whorang`) and use a service that supports images (mobile app, Telegram, HTML5). |
| Face recognition not matching | Add 3–5 clear photos per person, try the `buffalo_l` model, and lower **Recognition Threshold** slightly to be more lenient. |
| Trigger says Connecting or Connection error | Open **Settings → Doorbell Trigger** and click **Save Trigger** again, then check the app log. |

The app log is in **Settings → Apps → WhoRang Doorbell → Log**.

---

## Documentation

- [Full user guide](doorbell-addon/DOCS.md) — setup, settings, sensors, events, notifications, face recognition, storage, troubleshooting
- [Automation examples](doorbell-addon/AUTOMATION.md) — custom automations and events
- [Changelog](doorbell-addon/CHANGELOG.md)
- [Developer & testing guide](doorbell-addon/TESTING.md)

---

## Development

```bash
git clone https://github.com/Beast12/whorang.git
cd whorang/doorbell-addon
docker build -t whorang .
```

```bash
# Lint (errors only)
flake8 doorbell-addon/src/ --count --select=E9,F63,F7,F82 --show-source --statistics

# Type check
mypy doorbell-addon/src/ --config-file doorbell-addon/mypy.ini

# Tests
python3 -m pytest doorbell-addon/tests/
```

---

## Support

- Bugs and feature requests: [GitHub Issues](https://github.com/Beast12/whorang/issues)
- Questions: [GitHub Discussions](https://github.com/Beast12/whorang/discussions)

## Support the project

<div align="center">

<a href="https://www.buymeacoffee.com/koen1203" target="_blank">
  <img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" style="height: 60px !important;width: 217px !important;">
</a>

<img src="bmc_qr.png" alt="Buy Me A Coffee QR Code" width="150" height="150">

</div>

---

**Made with ❤️ for the Home Assistant community**
