# Requirement: export meter readings from MariaDB or InfluxDB for import into MeterTwin

Status: built as `scripts/export_metertwin.py` (2027-01-01). Tried against the live databases: electricity (every
reading and the daily rollup) and temperature (hourly rollup) from MariaDB, gas from InfluxDB, whose file MeterTwin
accepts in the preview of its import. Not tried: water as a run of the script, and raw temperature tables.

## Statement

A script of the toolkit reads the readings of one meter from the MariaDB or the InfluxDB database and writes them to a file in
MeterTwin's exchange format, for electricity, water, gas and temperature.

## The format

The format is defined once, by the import requirement of the MeterTwin app (MTW-436, "Readings are imported from a
file of a defined structure"). This script follows it and does not extend it. In short: JSON Lines, a first line
with `format` `metertwin-readings`, `version` `1`, `kind` and optionally `meter`, then one line per reading with
`time` (UTC) and the fields of the kind.

## Details

- Where it lives: `scripts/`, documented in `docs/scripts-reference.md`. It runs on the host that reaches the database.
- One run writes one file for one meter. The kind and the source are given explicitly; nothing falls back to a
  built-in meter, table or file name, and a missing value stops the script with a message.
- Database login comes from a configuration file outside the repository (as the other jobs read
  `~/.config/smgw-pipeline.env`), with an example file holding placeholders. It is never an argument and never printed.
- The database is only read.
- Options: the span (`from`, `to`), the output file, and the resolution: every stored reading, or the rolled-up one
  per hour or per day.
- `time` is written in UTC. Counter values are cumulative readings; the consumption columns of the rollup tables are
  not exported.
- Missing values (`NULL`) leave the field out; a row without any required value is skipped and counted.
- A unit that differs from the format's (for example a counter in litres) is converted by a factor given with the source.
- The script ends with the number of lines written and skipped, and the first and last time.

## Sources by kind

| Kind | Source in the database | Fields |
|------|------------------------|--------|
| electricity, every reading | the raw table `tasmota_<device>_SENSOR`: `time` (UTC) | `SML_1_8_0__Bezug_Gesamt`, `..._HT`, `..._NT` → `1.8.0`, `1.8.1`, `1.8.2`; `SML_2_8_0` → `2.8.0`; `SML_16_7_0` → `power_W`; `SML_36_7_0`, `SML_56_7_0`, `SML_76_7_0` → `L1_W` to `L3_W`; `SML_32_7_0`, `SML_52_7_0`, `SML_72_7_0` → `L1_V` to `L3_V` |
| electricity, per hour or day | `tasmota_<device>_SENSOR_CONSUMPTION_hourly` / `_daily`: `time_utc`, the time of the period's last reading | the `Bezug` registers only; rows without `time_utc` are reported |
| temperature, every reading or per hour | the table of the rtl_433 sensor, or `rtl_433_TEMPERATURE_hourly` and the like | `temperature_C`, with minimum and maximum where the table has them |
| water, gas from InfluxDB | one measurement per meter (for example an openHAB item), field `value` | value → `total_m3` |
| water, gas from MariaDB | a table and its time and counter columns, named in the source's configuration; the toolkit's schema has no table of its own for them | counter → `total_m3` |

The meter number for the first line of an electricity file is decoded from `SML_96_1_0`, as the daily report does.

## To be verified when it is built

- The unit of every column against the live database, and which tables hold water and gas readings, if any.
- Which columns of the temperature tables hold the mean, minimum and maximum.

## Checks

A test with made-up rows for each kind, writing a file that MeterTwin's import accepts; no real identifiers in the
tests or the examples.

## Source

The owner (2027-01-01): "i want tu load the data from the maria db [...]. But we need to define an exchange format."
and "write to server script to smart-meter-toolkit. It does not belong to metertwin. In metertwin just the file
import with a defined structure should live. make sure that it handled all kind of meters, not only electricity."

InfluxDB was added as a source on 2027-01-01, when the gas and water history turned out to be there.
