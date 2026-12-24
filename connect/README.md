# connect/: Debezium connector settings

JSON files cannot hold comments, so each setting is explained here.

## phase0-connector.json

This file tells Debezium to watch the Phase 0 test table and send every new row to Kafka. `crash_test.py` registers it automatically by sending it to Kafka Connect's REST API at `PUT http://localhost:8083/connectors/phase0-events/config`. A `PUT` is safe to repeat, because it creates the connector or updates it.

| Setting | Meaning | Safe to change? |
|---|---|---|
| `connector.class` | Use Debezium's Postgres connector. | No |
| `plugin.name: pgoutput` | Use Postgres's built-in logical decoding plugin, so no extra install is needed. | No |
| `database.*` | How Debezium logs in to Postgres, from inside the Docker network. **CAREFUL:** the local-only practice password. Later phases use a least-privilege user. | Only together with `compose.yaml` |
| `topic.prefix: phase0` | The first part of the Kafka topic name. The full topic is `phase0.public.phase0_events` (prefix.schema.table). | Yes, but update `crash_consumer.py` too |
| `table.include.list` | Watch only this table. | Yes |
| `slot.name` | The name of Debezium's bookmark in the Postgres WAL. **CAREFUL:** a slot left behind with no reader keeps WAL. `max_slot_wal_keep_size` in `compose.yaml` caps that. | Yes |
| `publication.name` / `publication.autocreate.mode: filtered` | A publication is Postgres's list of tables to stream. `filtered` means Debezium creates it with only the included table. | Yes |
| `snapshot.mode: initial` | On first start, send rows that already exist (`op = "r"`, for read), then stream new changes (`op = "c"`, for create). | Yes |
| `tombstones.on.delete: false` | Do not send an extra empty message after deletes. Phase 0 never deletes. | Yes |
| `*.converter` + `schemas.enable: false` | Send plain JSON without a schema block, so messages are small and easy to read. | Yes, but the consumer would need changes |

## Useful commands

The PowerShell commands below assume the `core` profile is running.

```powershell
# List connectors.
curl.exe http://localhost:8083/connectors
# Check whether the connector and its task are RUNNING.
curl.exe http://localhost:8083/connectors/phase0-events/status
```
