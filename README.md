# Sungrow SH5.0RS MQTT Poller

Production-ready read-only poller for a Sungrow SH5.0RS behind a WiNet-S2 gateway. It reads the validated register set from the Modbus TCP server, validates values before publishing, and pushes retained MQTT topics for openHAB to consume.

## What this repo is

This service is intentionally limited to read-only polling and MQTT publishing. It does not include EMS or battery control writes. Those stay in a separate, manually-triggered tool.

## Goals

- poll the inverter at a conservative interval
- avoid busy retries and lockups against the WiNet-S2
- publish retained values to MQTT
- publish LWT status and failure counters
- expose a HTTP health endpoint for Docker / Unraid monitoring
- keep openHAB logic in openHAB, not in the poller

## Environment variables

See `.env.example` for a complete starter config.

| Variable | Required | Default | Notes |
|---|---|---|---|
| `SUNGROW_HOST` | yes | - | WiNet-S2 IP |
| `SUNGROW_PORT` | no | `502` | Modbus TCP port |
| `SUNGROW_UNIT_ID` | no | `1` | Modbus unit id |
| `POLL_INTERVAL_SECONDS` | no | `15` | minimum enforced at `10` |
| `REGISTER_CATEGORIES` | no | `all` | comma-separated categories |
| `MQTT_HOST` | yes | - | MQTT broker host |
| `MQTT_PORT` | no | `1883` | |
| `MQTT_TLS` | no | `false` | set to `true` when the broker requires TLS (for example `8883`) |
| `MQTT_USERNAME` | no | - | optional |
| `MQTT_PASSWORD` | no | - | optional |
| `MQTT_BASE_TOPIC` | no | `sungrow/sh5.0rs` | |
| `MQTT_DISCOVERY_ENABLED` | no | `true` | publish auto-discovery configs for openHAB / Home Assistant |
| `MQTT_DISCOVERY_PREFIX` | no | `homeassistant` | discovery topic root; leave as-is for openHAB, which only scans `homeassistant/#` |
| `MQTT_DISCOVERY_DEVICE_ID` | no | slug of `MQTT_BASE_TOPIC` | node id in the discovery topic, also the `unique_id` prefix |
| `MQTT_DISCOVERY_DEVICE_NAME` | no | `Sungrow Inverter` | Thing name shown in openHAB |
| `MQTT_DISCOVERY_DEVICE_MODEL` | no | - | optional model shown on the Thing |
| `LOG_LEVEL` | no | `INFO` | |
| `HEALTHCHECK_PORT` | no | `8080` | internal HTTP health endpoint |
| `DEBUG_MODE` | no | `false` | skip MQTT publish validation during setup/debugging |
| `DEBUG_MODE` | no | `false` | set to `true` during setup/debugging to skip MQTT publish validation while testing the app |

## Start locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# optional during setup/debugging:
# DEBUG_MODE=true
python -m app.poller
```

## Docker

```bash
cp .env.example .env
docker compose up --build -d
```

## MQTT topics

The default topic layout is:

```text
sungrow/sh5.0rs/<category>/<register_slug>
sungrow/sh5.0rs/status
sungrow/sh5.0rs/status/last_success
sungrow/sh5.0rs/status/consecutive_failures
homeassistant/sensor/sungrow_sh5_0rs/<register_slug>/config
```

Example:

```text
sungrow/sh5.0rs/production/total_dc_power_pv_production
sungrow/sh5.0rs/status online
```

## Health check

The service exposes `GET /health` and `GET /healthz` on `HEALTHCHECK_PORT`.

- `200 OK` = healthy
- `503 Service Unavailable` = unhealthy or stale

This is suitable for Docker health status or Unraid monitoring.

## Design notes

- one Modbus TCP connection only
- no busy retry loops
- 20–50 ms pause between registers inside a cycle
- failure count with cooldown/backoff
- a dropped Modbus connection (for example `Broken pipe` after the WiNet-S2 closes the socket) is closed and reopened on the next cycle instead of being reused
- a cycle that publishes no valid value counts as a failure, so `/health` turns `503` and `status` goes `offline` when data stops flowing
- the poller waits for the MQTT broker at startup instead of exiting, so it survives starting before the broker container after a host reboot
- values are published as retained MQTT messages
- unsupported or no-data registers are skipped rather than blindly published
- auto-discovery configs are retained, announced once per register, and never block a value publish
- an MQTT outage cannot end the poll loop: status publishes on the failure path log instead of raising
- retained topics are re-announced after every MQTT reconnect, for brokers that do not persist them across a restart
- QoS 1 publishes are flushed before disconnecting, so nothing queued is dropped on shutdown

## openHAB

Two options. Auto-discovery is the fast one - no manual channel wiring at all.

### Option A: MQTT auto-discovery (recommended)

The poller publishes retained Home Assistant style discovery configs, which the openHAB MQTT binding understands natively (`org.openhab.binding.mqtt.homeassistant`). One Thing appears with one ready-typed channel per value, including units and the LWT as availability.

1. Install the **MQTT Binding** *and* the separate **MQTT HomeAssistant Convention** add-on (`org.openhab.binding.mqtt.homeassistant`). The base MQTT binding alone gives you generic topic Things but does no Home Assistant discovery at all - the Inbox simply stays empty with nothing logged. Check with `bundle:list | grep -i mqtt` in the console.
2. Create an **MQTT Broker** Thing pointing at your broker. It must be ONLINE before discovery works.
3. Make sure the broker Thing has `Enable Discovery` on (advanced setting, default on). openHAB scans the fixed `homeassistant/#` root, so keep `MQTT_DISCOVERY_PREFIX=homeassistant`.
4. Start the poller. Within one poll cycle a Thing named after `MQTT_DISCOVERY_DEVICE_NAME` shows up in the openHAB Inbox, as thing type `homeassistant:device`.
5. Approve it, then create items from the channels (*Add equipment to model* creates them all in one go).

Channel types openHAB derives from the configs: `number` for everything with a unit, `switch` for the availability binary sensor, and `string` for the unitless code registers (`Running state`, `Power Flow Status`) and for `Last successful poll`. Link those three to `String` items, not `Number`/`DateTime`.

Discovery topics published:

```text
homeassistant/sensor/<device_id>/<register_slug>/config
homeassistant/binary_sensor/<device_id>/availability/config
homeassistant/sensor/<device_id>/last_success/config
homeassistant/sensor/<device_id>/consecutive_failures/config
```

Configs are announced lazily - a register is announced the first time it publishes a value that passed validation. Registers this inverter does not expose (Illegal Data Address) therefore never become dead openHAB channels. It also means the channel list fills up over the first cycles rather than all at once.

Manage discovery without running a poll loop:

```bash
python -m app.discovery --publish-all   # announce every selected register up front
python -m app.discovery --clear         # wipe discovery configs (e.g. after changing device id)
```

Change `MQTT_DISCOVERY_DEVICE_ID` or `MQTT_BASE_TOPIC` only after `--clear`, otherwise the old retained configs keep a stale Thing alive in openHAB.

**Broker permissions.** The discovery topics live outside `MQTT_BASE_TOPIC`, so on an ACL-enforcing broker the poller's MQTT user needs write access to the discovery prefix as well - and openHAB's user needs read access to it. Mosquitto acknowledges publishes it rejects by ACL and then drops them silently, so this fails with no error anywhere: the poller logs `discovery_published` for every register while nothing appears on the broker or in the openHAB inbox. Minimal mosquitto ACL for the poller's user:

```text
topic write homeassistant/sensor/<device_id>/#
topic write homeassistant/binary_sensor/<device_id>/#
```

To confirm what actually landed: `mosquitto_sub -t 'homeassistant/#' -v` with the *poller's* credentials.

Set `MQTT_DISCOVERY_ENABLED=false` if you do not want the extra retained topics.

### Option B: generated text configuration

For file based openHAB setups, generate `.things`, `.items` and a `.sitemap` from the register catalog:

```bash
python -m tools.generate_openhab_config                              # uses REGISTER_CATEGORIES from .env
python -m tools.generate_openhab_config --categories all             # every register in the catalog
python -m tools.generate_openhab_config --broker-id mybroker --no-bridge   # reuse an existing broker Bridge
```

Then copy into your openHAB config folders:

```text
openhab/things/sungrow.things    -> $OPENHAB_CONF/things/
openhab/items/sungrow.items      -> $OPENHAB_CONF/items/
openhab/sitemaps/sungrow.sitemap -> $OPENHAB_CONF/sitemaps/
```

By default the file declares its own Bridge from your `MQTT_HOST` / `MQTT_PORT`. If the broker Bridge already exists (UI, JSON DB or YAML config), pass `--no-bridge` together with `--broker-id <its thing id>` - declaring the same Bridge UID twice is an error. Credentials are never written to the files, add them yourself. Generated output is gitignored because it contains your broker host and topic names.

Do not use both options at once: an approved discovery Thing plus these files means two sets of items on the same topics.

Retained topics mean openHAB sees the last known value immediately on subscribe, with either option.

## License

MIT
