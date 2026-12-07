<p align="center">
  <img src="docs/images/banner.svg" alt="Castkeeper: keeps Home Assistant dashboards on Google Cast displays. A rewrite of Continuously Casting Dashboards by b0mbays." width="100%">
</p>

<p align="center">
  <a href="https://github.com/superurban/castkeeper/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/superurban/castkeeper/ci.yml?branch=main&label=CI" alt="CI status"></a>
  <a href="https://hacs.xyz/docs/faq/custom_repositories/"><img src="https://img.shields.io/badge/HACS-custom%20repository-41BDF5" alt="HACS custom repository"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.10%2B-18BCF2" alt="Home Assistant 2026.10 or newer">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/superurban/castkeeper" alt="MIT license"></a>
</p>

# Castkeeper

A Home Assistant integration that keeps dashboards on Google Cast displays: Nest Hub, Lenovo Smart Display, or a TV with Chromecast. When someone plays music, talks to the Assistant or sets a timer, the display is left alone. When it is idle again, the dashboard comes back.

This is a rewrite of [Continuously Casting Dashboards](https://github.com/b0mbays/continuously_casting_dashboards) by [b0mbays](https://github.com/b0mbays). The idea and the original integration are theirs. This rewrite is maintained separately and is not affiliated with the original project, so please report problems [here](https://github.com/superurban/castkeeper/issues), not upstream.

It uses the same integration domain (`continuously_casting_dashboards`), so it replaces the original when installed. Its configuration is **not** taken over: set the integration up again (see [Switching from the original](#switching-from-the-original)). If you are happy with the original, there is no need to switch.

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Differences from the original](#differences-from-the-original)
- [Requirements](#requirements)
- [Installation](#installation)
- [Setup](#setup)
- [How it decides](#how-it-decides)
- [Entities](#entities)
- [Automation examples](#automation-examples)
- [Switching from the original](#switching-from-the-original)
- [Trusted networks](#trusted-networks)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [Credits and links](#credits-and-links)
- [License](#license)

## Features

- **Live connection per display.** Uses [PyChromecast](https://github.com/home-assistant-libs/pychromecast), the library behind Home Assistant's [Google Cast integration](https://www.home-assistant.io/integrations/cast/). The display reports app changes as they happen; a check every 30 s is only a fallback.
- **Other apps are not interrupted.** The integration knows which app is running on the display. Music or a video cast from a phone keeps playing.
- **Apps left paused are replaced.** If another app has been paused, stopped or stuck buffering for 5 minutes, the dashboard comes back. YouTube Music, for example, stays in buffering after its queue ends. The time is configurable, and `0` turns this off.
- **Assistant, timers and alarms.** When one of them is on screen, the dashboard is closed so it can be seen and dismissed.
- **Several dashboards per display**, each with its own time window and volume. `start == end` means all day.
- **Speaker groups.** While a chosen speaker group is playing, the display is left alone.
- **Reconnects on its own**, using mDNS and an optional fixed IP address that is polled directly.
- **Entities per display:** status sensor, connectivity sensor, casting switch, "Cast now" button. Automations use these; there are no extra services.
- **Switch entity.** One entity (an `input_boolean`, a person, a door, ...) turns casting on and off for all displays.
- **Setup in the UI.** Cast displays found on the network are listed; speakers and speaker groups are left out.
- **Muted start.** The display is muted while the dashboard loads, so there is no sound.
- **Fresh page after a restart.** When Home Assistant starts, each display that shows a dashboard loads it once more, so it runs the current frontend.
- **Diagnostics** with each display's connection, running app and the last 20 events.
- English and German translations.

## How it works

The page is shown by [DashCast](https://github.com/stestagg/dashcast), a Cast receiver app for web pages, which PyChromecast's [`DashCastController`](https://github.com/home-assistant-libs/pychromecast/blob/master/pychromecast/controllers/dashcast.py) launches. [ha-catt-fix](https://github.com/swiergot/ha-catt-fix) runs inside the dashboard and keeps the session from timing out.

## Differences from the original

| | Original (2.x) | This rewrite |
|---|---|---|
| Talking to devices | Runs the [`catt`](https://github.com/skorokithakis/catt) command line tool and reads its output | One PyChromecast connection per display |
| Reacting to changes | Checks every 60 s | The display reports changes; 30 s check as a fallback |
| Detecting other apps | From words in catt's output | From the app ID running on the display |
| Reconnecting | Stops after 10 attempts until reload | Keeps trying |
| Time windows | Checked on each poll | Switches on the minute |
| Sensors | Read from a JSON file | Updated live |
| Unreachable displays | Persistent notification | Connectivity sensor, for your own automations |
| Setup | Device name typed in | Discovered displays are listed, IP addresses are checked |
| Entities per display | Status sensor | Status, connectivity, casting switch, "Cast now" button |
| Services | Several, by device name | None; use the switch and button entities |

## Requirements

- [Home Assistant](https://www.home-assistant.io/) 2026.10 or newer.
- The displays must open the dashboard without logging in. Add their IP addresses to [trusted networks](#trusted-networks).
- [ha-catt-fix](https://github.com/swiergot/ha-catt-fix) (HACS, category Dashboard). Without it, the display closes the page after about 10 minutes.
- Optional: [kiosk-mode](https://github.com/NemesisRE/kiosk-mode) to hide the header and sidebar.

## Installation

With [HACS](https://hacs.xyz/): HACS → ⋮ → [Custom repositories](https://hacs.xyz/docs/faq/custom_repositories/) → add `https://github.com/superurban/castkeeper` as **Integration** → download → restart Home Assistant.

Or use this link: [![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=superurban&repository=castkeeper&category=integration)

Manually: copy `custom_components/continuously_casting_dashboards` into the `custom_components` folder of your configuration and restart.

## Setup

Settings → Devices & services → Add integration → **Castkeeper**
([direct link](https://my.home-assistant.io/redirect/config_flow_start/?domain=continuously_casting_dashboards))

1. **Global settings**: the default time window, an optional switch entity, and the two waiting times below.
2. **Add display** on the integration page: pick one of the Cast displays found on your network, or enter an IP address.
3. **Dashboard**: the URL to show. Use the IP address of Home Assistant, e.g. `http://192.168.1.10:8123/lovelace/kitchen?kiosk`; displays cannot resolve `homeassistant.local`.

Add more displays the same way. **Reconfigure** on a display lets you:

- add, edit or remove dashboards, each with its own time window and volume;
- rename it, or set an IP address or host name (polled directly, useful if mDNS is unreliable);
- choose speaker groups that keep it from casting while they play.

Global settings (Configure on the integration):

| Setting | Default | |
|---|---|---|
| Time window | 07:00–01:00 | For dashboards without their own window. `start == end` means all day. |
| Switch entity | none | Casting is on while the entity is `on`, `true`, `home` or `open`. For one display only, use its casting switch in an automation. |
| Idle grace period | 30 s | How long a display must be idle before the dashboard returns. |
| Paused app timeout | 5 min | How long another app may stay paused or stopped before the dashboard replaces it. `0`: never. |

## How it decides

For each display, every time something changes:

1. Not connected → wait (it reconnects by itself).
2. Casting switched off (the display's switch or the switch entity) → close the dashboard if it is showing.
3. Outside every time window → close the dashboard if it is showing.
4. A chosen speaker group is playing → leave it alone.
5. Assistant, a timer or an alarm is on screen → close the dashboard so it can be dismissed.
6. The dashboard is showing → nothing to do, unless another dashboard's window has started, "Cast now" was pressed, or it was started before Home Assistant (re)started.
7. Another app is running → leave it alone, unless it has been paused or stopped longer than the paused app timeout.
8. Idle for less than the grace period → wait.
9. The last attempt failed → wait (15 s, doubling up to 5 min).
10. Otherwise → cast.

When casting is switched back on, the grace period is skipped.

<details>
<summary>As a flowchart</summary>

```mermaid
flowchart TD
    A([Change]) --> B{Connected?}
    B -- no --> W1[Wait]
    B -- yes --> C{Casting on?}
    C -- no --> S1[Close dashboard]
    C -- yes --> D{In a time window?}
    D -- no --> S1
    D -- yes --> E{Speaker group playing?}
    E -- yes --> L1[Leave alone]
    E -- no --> F{Assistant, timer or alarm?}
    F -- yes --> S1
    F -- no --> G{Dashboard showing?}
    G -- yes --> N[Nothing to do]
    G -- no --> H{Other app running?}
    H -- "yes, playing" --> L1
    H -- "paused longer than timeout" --> I
    H -- no --> I{Idle longer than grace period?}
    I -- no --> W1
    I -- yes --> J{Failed recently?}
    J -- yes --> W1
    J -- no --> K([Cast])
```

</details>

## Entities

Per display:

| Entity | |
|---|---|
| `sensor.<display>_status` | `active`, `casting`, `waiting_for_idle`, `other_app`, `assistant_active`, `speaker_group_active`, `outside_window`, `disabled`, `backoff`, `disconnected`, `searching`. Attributes: current dashboard and window, running app, last cast, last error. |
| `binary_sensor.<display>_connectivity` | Connection to the display. |
| `switch.<display>_casting` | Turn casting off (the dashboard is closed) or on. Kept across restarts. |
| `button.<display>_cast_now` | Reload the dashboard. Does not interrupt another app. |

To switch all displays at once, target several switches in one action, or use the global switch entity.

## Automation examples

Displays off at night:

```yaml
automation:
  - alias: "Dashboards off at night"
    triggers:
      - trigger: state
        entity_id: input_boolean.night_mode
        to: "on"
    actions:
      - action: switch.turn_off
        target:
          entity_id: [switch.kitchen_casting, switch.office_casting]

  - alias: "Dashboards on in the morning"
    triggers:
      - trigger: state
        entity_id: input_boolean.night_mode
        to: "off"
    actions:
      - action: switch.turn_on
        target:
          entity_id: [switch.kitchen_casting, switch.office_casting]
```

Notification when a display is unreachable:

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.kitchen_display_connectivity
    to: "off"
    for: "00:05:00"
actions:
  - action: notify.mobile_app_phone
    data:
      message: "The kitchen display has been unreachable for 5 minutes."
```

Notification when a display keeps failing:

```yaml
triggers:
  - trigger: state
    entity_id: sensor.kitchen_display_status
    to: backoff
    for: "00:10:00"
actions:
  - action: notify.mobile_app_phone
    data:
      message: "The kitchen display has not shown its dashboard for 10 minutes."
```

## Switching from the original

The configuration of the original (and of this integration before 4.0, then called ccd-next) is not converted. After installing, Home Assistant shows the integration as failed to migrate:

1. Delete the integration entry under Settings → Devices & services.
2. Remove a `continuously_casting_dashboards:` section from `configuration.yaml`, if there is one.
3. Set it up again (a few minutes per display).

Things that work differently from the original:

- Services are replaced by entities: `switch.<display>_casting` instead of `stop_casting` / `resume_casting`, and `button.<display>_cast_now` instead of a recast. Casting stays off until switched on again.
- The switch entity is global. For a per-display rule, switch that display's casting switch in an automation.
- A dashboard without a volume leaves the display's volume unchanged.
- The six summary sensors are gone; each display has its own entities.

To go back, remove this integration, install the original and set it up again.

## Trusted networks

Displays cannot log in, so Home Assistant has to let them in by IP address using the [trusted networks auth provider](https://www.home-assistant.io/docs/authentication/providers/#trusted-networks):

```yaml
homeassistant:
  auth_providers:
    - type: trusted_networks
      trusted_networks:
        - 192.168.1.50/32 # Kitchen display
      trusted_users:
        192.168.1.50: YOUR_USER_ID
      allow_bypass_login: true
    - type: homeassistant
```

Your user ID is in the URL of your profile page. Give each display a fixed IP address in your router. A separate non-admin user for the displays is a good idea.

## Troubleshooting

- **Status `searching`**: the display was not found. Set its IP address under Reconfigure, and give it a fixed IP in your router.
- **Dashboard closes after about 10 minutes**: ha-catt-fix is missing or not loaded as a dashboard resource.
- **Login page on the display**: the display's IP is not in trusted networks.
- **Login page although trusted networks are set up**: check Settings → System → Network → Reverse proxy. If the display's IP is inside a [trusted proxy](https://www.home-assistant.io/integrations/http/#trusted_proxies) network, Home Assistant refuses trusted-network logins from it without logging anything. List only your actual proxies there.
- **"DashCast" notifications on Android phones**: Settings → Google → Devices & sharing → Cast options → turn off media controls for Cast devices.
- **Dashboard does not come back after music**: expected while the app is open. It comes back once the app has been paused, stopped or stuck buffering for the paused app timeout.

Debug log:

```yaml
logger:
  logs:
    custom_components.continuously_casting_dashboards: debug
```

Diagnostics: Settings → Devices & services → this integration → ⋮ → Download diagnostics. Query strings of dashboard URLs are redacted. Please attach the file when you [open an issue](https://github.com/superurban/castkeeper/issues).

## Development

```bash
uv sync --python 3.14
uv run pytest
uv run ruff check . && uv run mypy
```

| File | |
|---|---|
| [`policy.py`](custom_components/continuously_casting_dashboards/policy.py) | The decision as one pure function, tested without Home Assistant. |
| [`schedule.py`](custom_components/continuously_casting_dashboards/schedule.py) | Time windows. |
| [`controller.py`](custom_components/continuously_casting_dashboards/controller.py) | Runs one display. |
| [`chromecast.py`](custom_components/continuously_casting_dashboards/chromecast.py) | Wraps PyChromecast. |
| [`discovery.py`](custom_components/continuously_casting_dashboards/discovery.py) | Finds displays by mDNS and by IP address. |
| [`config_flow.py`](custom_components/continuously_casting_dashboards/config_flow.py) | Setup in the UI. |

[CI](.github/workflows/ci.yml) runs ruff, mypy (strict), pytest with at least 90 % coverage, [hassfest](https://developers.home-assistant.io/blog/2020/04/16/hassfest/) and the [HACS action](https://hacs.xyz/docs/publish/action/), on every push and once a week.

## Credits and links

- [b0mbays/continuously_casting_dashboards](https://github.com/b0mbays/continuously_casting_dashboards): the original integration this is based on.
- [PyChromecast](https://github.com/home-assistant-libs/pychromecast): Cast protocol library.
- [DashCast](https://github.com/stestagg/dashcast): Cast receiver app that shows a web page.
- [ha-catt-fix](https://github.com/swiergot/ha-catt-fix): keeps the dashboard session alive.
- [kiosk-mode](https://github.com/NemesisRE/kiosk-mode): hides header and sidebar.
- [catt](https://github.com/skorokithakis/catt): the tool the original integration uses.
- Home Assistant developer docs: [integrations](https://developers.home-assistant.io/docs/creating_component_index/), [config flows](https://developers.home-assistant.io/docs/config_entries_config_flow_handler/), [diagnostics](https://developers.home-assistant.io/docs/core/integration_diagnostics/).
- [Google Cast](https://developers.google.com/cast).

## License

[MIT](LICENSE), as the original. Original work © 2024 b0mbays, rewrite © 2026 superurban.
