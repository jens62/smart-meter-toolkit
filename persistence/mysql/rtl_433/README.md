# rtl_433 frames: where they go

[rtl_433](https://github.com/merbanan/rtl_433) publishes every received radio frame as JSON on MQTT.
Telegraf reads them (metric name `rtl_433_events`) and a Starlark processor decides, per frame,
which table it belongs in, so that **a new sensor, a new field or a strange frame can never block
the INSERT of the sensors you rely on**.

## Files

| File | Purpose |
|---|---|
| `schema_rtl_433.sql` | The tables and columns below. Idempotent; run it **before** the telegraf config that uses them. |
| `telegraf-rtl_433-routing.conf.example` | The Starlark processor and the one-output-per-table blocks (placeholders for the DSN). |

The temperature roll-ups (`../temperature/`) read `rtl_433_events` only.

## Tables

| Table | Receives | Layout |
|---|---|---|
| `rtl_433_events` | Sensors whose fields are all known: `model`, `id`, `channel`, `battery_ok`, `temperature_F/C`, `humidity`, `mic`, `button`, `status`, `moisture`, `transmit`. Consecutive identical frames are dropped. | typed columns |
| `rtl_433_remote` | Remote controls (`REMOTE_MODELS`): `cmd`, `tristate`, `channel`, `control`, `zone`. A button press sends many identical frames; repeats within 2 s are dropped. | typed columns |
| `rtl_433_dev_<model>` (`..._smoke_gs558`, `..._secplus_v1`, `..._regency_remote`) | One table per known device model (`DEVICE_MODELS`), one typed nullable column per JSON field, including the garage door `fixed`/`rolling` codes. Fields outside the model's list go to `rtl_433_unknown`. Repeats within 2 s are dropped. | typed columns |
| `rtl_433_unknown` | **Alarm table.** Anything that fits nowhere else: a field that has no column, a frame missing a required field (`model`, `id`, `channel`; per model for remotes), a new model. | `model`, `id`, `payload` JSON |

`rtl_433_unknown` is meant to stay empty. A new row means "look at this": decide whether the frame
is noise (ignore), a new field of a known sensor (add a column), or a new device (see below). A
Grafana alert on new rows (mail) is the way to notice.

## How a frame is routed

1. `DEVICE_MODELS` -> the model's own table; a frame without a required field goes completely to
   `rtl_433_unknown`, fields without a column go there as an extra row.
2. `REMOTE_MODELS` -> `rtl_433_remote`; a frame without a required field of its model goes completely
   to `rtl_433_unknown`; fields without a column go to `rtl_433_unknown` as an extra row.
3. Everything else is a sensor: a frame without `model`/`id`/`channel` goes completely to
   `rtl_433_unknown`; fields not in `RTL_433_KNOWN_FIELDS` are moved to `rtl_433_unknown` as an
   extra row, the rest stays in `rtl_433_events`.

Each table has its own `[[outputs.sql]]` block (`namepass`). A failing INSERT is retried with its
whole batch, so with one output per table a problem in one table does not hold back the others.
The generic output for the meter uses `namedrop`: **add every new metric name there**, otherwise
the meter output tries to write it as well.

## Changing it safely

The order matters, because telegraf's SQL output cannot add columns (an INSERT with an unknown
column fails for the whole table):

1. **Database first**, additive only: `ALTER TABLE ... ADD COLUMN ... NULL` or `CREATE TABLE`
   (`schema_rtl_433.sql`). Nothing writes the new column yet, so nothing changes.
2. **Test the processor** without touching a table: a temporary telegraf with only the MQTT input
   (another topic and `client_id`), the same `[[processors.starlark]]` and `[[outputs.file]]`
   (`data_format = "json"`). Publish sample frames with `mosquitto_pub` and check the metric names
   in the output. Include a frame with a new field and a frame of an unknown model: both must
   still end up in `rtl_433_unknown`.
3. **Then the live config**: add the field to `RTL_433_KNOWN_FIELDS` / the model to `REMOTE_MODELS`
   or `DEVICE_MODELS`, add the output block and the `namedrop` entry, restart telegraf and watch the
   log and the newest `time` of every table for a few minutes.
4. **Back-fill** history from `rtl_433_unknown` with one-off SQL (`JSON_VALUE` on `payload`) in a
   transaction that only commits if the row counts are as expected, and delete the migrated rows
   afterwards. Delete only rows you have just verified; the alarm table should end up empty.

Rollback: restore the previous telegraf config, restart; the added columns and tables are empty
and can be dropped. Keep a dump of `rtl_433_unknown` before back-filling.

### A new model

| It looks like | Put it in |
|---|---|
| a sensor with `model`, `id`, `channel` and measurements | `rtl_433_events` (add a column for each new measurement) |
| a remote control or switch with a few fields | `rtl_433_remote` (add columns, add the model to `REMOTE_MODELS`, set its required fields) |
| a device with its own odd fields or without `channel`/`id` | its own `rtl_433_dev_<model>` table: one column per field from the rtl_433 source (`output_fields`), entry in `DEVICE_MODELS`, output block, `namedrop` entry |
| a neighbour's device or noise | leave it in `rtl_433_unknown`, or drop it in the Starlark processor |

Note the de-duplication: identical consecutive frames of a sensor are dropped, also for a newly
known field (a repeated moisture value in a frame whose temperature did not change is not stored).

## History

The routing was split out of `rtl_433_unknown` on 2026-12-06: the soil sensor's `moisture` and
`transmit` moved into `rtl_433_events` (matching row within 1 s), the awning remote into
`rtl_433_remote`, the smoke detector, garage door remote and a fan remote first into a JSON table `rtl_433_other`, later
(same day) into one typed table per model (`rtl_433_dev_*`, with `fixed`/`rolling` stored too; the JSON
table was dropped, a dump is in the backups; an Oregon and two soil frames went back to `rtl_433_unknown`),
and frames that were identical to rows already in `rtl_433_remote` were deleted.
