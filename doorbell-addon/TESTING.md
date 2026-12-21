# Testing and Development Guide

This guide is for developing and testing WhoRang locally. For normal installation and setup, see [DOCS.md](DOCS.md).

## Requirements

- Python **3.11** for the back end and unit tests
- Node.js (optional) for the trigger-helper YAML generator test
- Docker (optional) for building the add-on image

## Run the checks

From the repository root:

```bash
# Lint (errors only)
flake8 doorbell-addon/src/ --count --select=E9,F63,F7,F82 --show-source --statistics

# Type check
mypy doorbell-addon/src/ --config-file doorbell-addon/mypy.ini
```

Run the unit tests (they use temporary storage, not your live data):

```bash
cd doorbell-addon
python3 -m pytest tests/
```

Run the trigger-helper JavaScript test:

```bash
cd doorbell-addon
node web/static/js/automation-yaml.test.js
```

## Build the image

```bash
cd doorbell-addon
docker build -t whorang .
```

The add-on is built for **amd64** and **aarch64** by GitHub Actions; see [`.github/workflows/build.yml`](../.github/workflows/build.yml).

## Test inside Home Assistant

1. Add this repository as a custom app repository or install the add-on as a local app.
2. Start **WhoRang Doorbell** and open its panel.
3. **Settings → Camera**: select a camera and click **Test Connection**.
4. **Settings → Doorbell Trigger**: select your doorbell entity, enable **Automatic trigger**, and click **Save Trigger**. Confirm the badge says **Listening**.
5. **Settings → Notifications**: click **Test Notification** to verify your notify service/webhook.
6. **Dashboard → Test Ring**: runs the full capture + AI + face + weather + notification + sensor/event pipeline. **Test Ring sends real notifications.**

Useful checks:

- App log: **Settings → Apps → WhoRang Doorbell → Log**
- Health check: `GET http://<addon-hostname>:8099/health`
- Integration status: `GET http://<addon-hostname>:8099/api/integration/status`

## Release notes

Pushing to `main` with a new version in `doorbell-addon/config.yaml` triggers the release workflow, which builds amd64/aarch64 images and publishes a GitHub release. Keep these files in sync before releasing:

- `doorbell-addon/config.yaml` (`version`)
- `doorbell-addon/build.yaml` (version label and `DOORBELL_VERSION`)
- `doorbell-addon/requirements.txt` (`# Version:` comment)
- `doorbell-addon/src/config.py` (`app_version`)
- `README.md` version badge

See [CHANGELOG.md](CHANGELOG.md) for release history.
