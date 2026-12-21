# WhoRang Doorbell

Doorbell event history for Home Assistant. WhoRang saves a snapshot when your doorbell rings, records the time, weather, optional AI description, and optional recognised visitor, and shows everything in a panel inside Home Assistant.

## Quick start

1. Install **WhoRang Doorbell** from the Home Assistant app store and start it.
2. Open **WhoRang Doorbell** in the sidebar.
3. Go to **Settings → Camera**, select your camera entity (or enter an RTSP/HTTP URL), and click **Save Settings**.
4. Go to **Settings → Doorbell Trigger**, select your doorbell sensor or event entity, enable **Automatic trigger**, and click **Save Trigger**.
5. Optionally configure **Public Image**, **Weather**, **AI Description**, **Notifications**, and **Face Recognition**.
6. Use **Test Ring** on the Dashboard to verify the complete flow. **This sends real notifications.**

No YAML, `rest_command`, or automation is required. Keep the app log handy under **Settings → Apps → WhoRang Doorbell → Log**.

## Documentation

- [Full user guide](DOCS.md) — all settings, sensors, events, notifications, face recognition, storage, and troubleshooting
- [Automation examples](AUTOMATION.md) — custom automations and the REST endpoint
- [Changelog](CHANGELOG.md)
- [Developer & testing guide](TESTING.md)
- [Repository home](https://github.com/Beast12/whorang)

## Support

- **Issues**: https://github.com/Beast12/whorang/issues
- **Repository**: https://github.com/Beast12/whorang
