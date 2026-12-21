# Automation Examples

> **Most users do not need this page.** Open **Settings → Doorbell Trigger**, select your doorbell sensor or event entity, enable **Automatic trigger**, and click **Save Trigger**. WhoRang then handles capture, AI, face recognition, weather, notifications, sensors, and events automatically — no YAML or automation required.

The examples below are for custom setups: press-time snapshots, extra notifications, or reacting to WhoRang's `doorbell_ring` event.

---

## 1. Ring with a press-time snapshot (less delay)

By default WhoRang captures the camera when it receives the ring, about 0.5–2 seconds after the button press. To capture the exact moment instead, take an `camera.snapshot` in Home Assistant and pass the file to WhoRang as `image_path`.

Add the `rest_command` to `configuration.yaml` (replace `<addon-hostname>` with e.g. `a48cb117-whorang`), restart Home Assistant, then create the automation. You can also generate this YAML from **Settings → Doorbell Trigger → Manual automation (advanced)**.

```yaml
# configuration.yaml
rest_command:
  doorbell_ring:
    url: "http://<addon-hostname>:8099/api/doorbell/ring"
    method: POST
    content_type: "application/x-www-form-urlencoded"
    payload: "image_path={{ image_path | default('') }}"
```

```yaml
# Automation
alias: Doorbell ring with press-time snapshot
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

The `default('')` in the `rest_command` keeps it safe if `image_path` is omitted — WhoRang then falls back to its own capture. In the WhoRang log, a working press-time snapshot appears as `Using pre-captured snapshot`.

Use **either** Automatic trigger **or** a manual automation, not both. Duplicate calls within 10 seconds are ignored, but one path is easier to troubleshoot.

---

## 2. Send your own notification on every ring

WhoRang fires a `doorbell_ring` event after each ring. Use it to send a notification your own way:

```yaml
alias: Doorbell ring notification
triggers:
  - trigger: event
    event_type: doorbell_ring
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: Doorbell
      message: "{{ trigger.event.data.ai_message or 'Someone is at the door' }}"
      data:
        image: "/local/whorang/{{ trigger.event.data.image_path.split('/')[-1] }}"
```

The event payload contains:

| Field | Meaning |
|-------|---------|
| `event_id` | Event number in WhoRang |
| `timestamp` | Ring time in UTC ISO format |
| `image_path` | Full path to the stored snapshot (e.g. `/share/doorbell/images/...jpg`) |
| `ai_message` | AI description, default message, or your custom comment |

The `/local/whorang/...` image URL works when **Public Image** is set to `/config/www/whorang` and the send service supports images.

---

## 3. Welcome a known visitor

Requires face recognition enabled and at least one known person added on the **Persons** page. The short delay lets WhoRang finish face recognition and update `sensor.doorbell_last_visitor`.

```yaml
alias: Welcome known visitor
triggers:
  - trigger: event
    event_type: doorbell_ring
actions:
  - delay:
      seconds: 1
  - if:
      - condition: template
        value_template: >-
          {{ states('sensor.doorbell_last_visitor')
             not in ['unknown', 'unavailable', 'Unknown', 'None'] }}
    then:
      - action: notify.mobile_app_your_phone
        data:
          title: Welcome home!
          message: "{{ states('sensor.doorbell_last_visitor') }} is at the door"
```

---

## 4. Alert on an unknown visitor

Also requires face recognition enabled. When no known person matches, `sensor.doorbell_last_visitor` is `Unknown`.

```yaml
alias: Unknown visitor alert
triggers:
  - trigger: event
    event_type: doorbell_ring
actions:
  - delay:
      seconds: 1
  - if:
      - condition: template
        value_template: "{{ states('sensor.doorbell_last_visitor') in ['Unknown', 'unknown'] }}"
    then:
      - action: notify.mobile_app_your_phone
        data:
          title: Unknown visitor
          message: "Someone WhoRang could not recognise is at the door."
```

---

## Placeholder reference

| Placeholder | Replace with | Where to find it |
|-------------|--------------|------------------|
| `<addon-hostname>` | Your add-on hostname, e.g. `a48cb117-whorang` | WhoRang **Settings → Doorbell Trigger → Copy automation YAML** fills it in automatically; or see the app's **Info** page |
| `binary_sensor.your_doorbell_sensor` | Your doorbell sensor | WhoRang **Settings → Doorbell Trigger** shows all `binary_sensor.*` / `event.*` choices |
| `camera.your_doorbell_camera` | Your doorbell camera | WhoRang **Settings → Camera** shows all `camera.*` entities |
| `notify.mobile_app_your_phone` | Your notify service | Home Assistant notify service name, e.g. from the Companion app |
| `/config/www/whorang` | Public Image folder | WhoRang **Settings → Public Image** (must be under `/config/www`) |

---

## Tips

1. **Start with Automatic trigger** — only move to manual automation if you need custom behaviour.
2. **Pick one ring method** — Automatic trigger or a manual automation; rapid duplicates are debounced for 10 seconds.
3. **Test in steps** — verify the camera with **Test Connection**, then trigger a ring, then add extra actions.
4. **Check the app log** — **Settings → Apps → WhoRang Doorbell → Log** shows capture, AI, and notification details.
