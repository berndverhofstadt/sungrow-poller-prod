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
- values are published as retained MQTT messages
- unsupported or no-data registers are skipped rather than blindly published

## openHAB

Use the MQTT binding with a Generic MQTT Thing and one Number channel per value topic. Retained topics mean openHAB sees the last known value immediately on subscribe.

## License

MIT
