# ha-smobot

A Home Assistant custom integration for the [Smobot](https://www.mysmobot.com/) kamado smoker
controller. Monitors the device over its local network API and exposes its status, with an
optional set point control.

> **Unofficial — not affiliated with or endorsed by IOT Controls LLC.** Use at your own risk.
> The Smobot's own controller and PID loop stay in charge of your fire at all times: this
> integration only polls status over the local network, and the only write it can ever send is
> a clamped set point change you (or an automation you build) explicitly request - never sent
> automatically by an alert. If Home Assistant, this integration, or your network goes down, the
> cook continues exactly as it would without any of this installed.

## Requirements

- A Smobot on your local network, reachable by IP or hostname from Home Assistant.
- **Reserve the Smobot's address in your router's DHCP settings.** The local API exposes no
  serial number or MAC address to identify the device by, so this integration uses the host
  itself as the unique ID. If the address ever changes anyway, use the integration's
  **Reconfigure** option rather than removing and re-adding it, so you don't lose entity history.
- **Don't leave the Smobot's own web page open** while Home Assistant is polling it. Its web
  server appears to only comfortably handle one client at a time; a second one connecting (its
  own page polls every second) can cause connection resets for both.

## Install

Not yet on the Home Assistant Marketplace (HACS default repos) - add this repository as a
custom repository first:

1. HACS → the ⋮ menu → **Custom repositories**
2. Add `https://github.com/smobot-community/ha-smobot`, category **Integration**
3. Install "Smobot", restart Home Assistant
4. Settings → Devices & services → **Add integration** → search "Smobot" → enter its host

## Entities

| Entity | Notes |
|---|---|
| Grill temperature, Food probe 1, Food probe 2 | °F; unknown when the device reports no reading (probe unplugged) |
| Damper output | %; unknown whenever the controller isn't actively driving the damper (e.g. manual mode) |
| Set point (number) | 150-600 °F, step 5. The only write this integration ever sends - never automatic |
| Connected | Off once polling has failed for longer than the configured offline window |
| Controlling | Whether the controller is actively driving the damper |
| Damper fault | Best-effort, from an undocumented status bit - a single observed case |
| Pit probe problem | On when the grill (pit) probe reading is lost |
| Lid open (device flag) | **Disabled by default.** The device's own lid detection is unreliable - it has missed real openings and stuck "open" for hours with the lid closed. A hint, not a sensor you can trust alone |
| PID terms, gains, raw status flags | Diagnostic, disabled by default - for troubleshooting |

A diagnostics download is available from the integration's device page, including the last 20
raw status payloads (with the host redacted).

## Options

- **Poll interval** (default 15 s, 5-60): how often to ask the Smobot for a status update.
- **Offline window** (default 90 s): how long to tolerate failed polls - the device can reset a
  connection if something else is also talking to it - before marking it offline. A single bad
  poll never trips this; only sustained failure past the window does.

## Development

```bash
scripts/setup    # install dependencies (Python 3.14; see .devcontainer.json)
scripts/develop  # run a local Home Assistant with this integration loaded
scripts/lint     # ruff format + check
scripts/test     # pytest
```

Or open this repo in the devcontainer (VS Code: "Reopen in Container").

## Credit

Built on [`ludeeus/integration_blueprint`](https://github.com/ludeeus/integration_blueprint) and
[`pysmobot`](https://github.com/smobot-community/pysmobot), which credits
[`eavanvalkenburg/smobot`](https://github.com/eavanvalkenburg/smobot) as prior work on this
device's API.

## License

[MIT](LICENSE) © Greg Fisbeck and smobot-community contributors.
