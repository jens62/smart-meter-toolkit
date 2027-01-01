#!/usr/bin/env python3
"""Export the readings of one meter for import into MeterTwin.

Reads MariaDB/MySQL or InfluxDB 2 (read-only) and writes MeterTwin's exchange format: JSON Lines, a first
line naming format, version, kind and meter, then one line per reading with its time in UTC.
Requirement: docs/requirements/metertwin-export.md

  # water or gas from InfluxDB: one measurement holds the counter in m3
  export_metertwin.py --source influxdb --kind gas --column total_m3=<measurement> \\
      --meter <meter> --output gas.jsonl
  # electricity from the telegraf table in MariaDB; the SML columns and the meter number are found by themselves
  export_metertwin.py --source mariadb --kind electricity --table tasmota_<device>_SENSOR \\
      --output electricity.jsonl
  # any other table: name the time column and the column of each field
  export_metertwin.py --source mariadb --kind temperature --table <table> --time-column time_utc \\
      --column temperature_C=<column> --column temperature_C_min=<column> --output room.jsonl

Environment (see metertwin-export.env.example); a value that is needed and missing stops the script:
  mariadb:  METER_DB_HOST (default localhost), METER_DB_USER, METER_DB_PASSWORD, METER_DB_NAME
  influxdb: INFLUXDB_URL, INFLUXDB_TOKEN, INFLUXDB_ORG, INFLUXDB_BUCKET
"""

import argparse
import contextlib
import csv
import io
import json
import math
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# The fields MeterTwin takes per kind, and those of which a line needs at least one.
REGISTERS = [f"{direction}.8.{tariff}" for direction in (1, 2) for tariff in (0, 1, 2)]
FIELDS = {
    "electricity": REGISTERS + ["power_W", "L1_W", "L2_W", "L3_W", "L1_V", "L2_V", "L3_V"],
    "water": ["total_m3"],
    "gas": ["total_m3"],
    "temperature": ["temperature_C", "temperature_C_min", "temperature_C_max"],
}
REQUIRED = {"electricity": REGISTERS + ["power_W"], "water": ["total_m3"], "gas": ["total_m3"],
            "temperature": ["temperature_C"]}
# A counter of 0 is what a reader that lost its meter reports: no reading.
COUNTERS = set(REGISTERS + ["total_m3"])
# The columns telegraf creates for a Tasmota SML meter.
TASMOTA = {
    "1.8.0": "SML_1_8_0__Bezug_Gesamt", "1.8.1": "SML_1_8_1__Bezug_HT", "1.8.2": "SML_1_8_2__Bezug_NT",
    "2.8.0": "SML_2_8_0", "power_W": "SML_16_7_0", "L1_W": "SML_36_7_0", "L2_W": "SML_56_7_0",
    "L3_W": "SML_76_7_0", "L1_V": "SML_32_7_0", "L2_V": "SML_52_7_0", "L3_V": "SML_72_7_0",
}


def decode_meter_number(hex_id):
    """Readable meter number from the hex-encoded SML 96.1.0, as meter_reading2consumption.py shows it."""
    h = (hex_id or "").strip()
    if len(h) < 14 or not re.fullmatch(r"[0-9A-Fa-f]+", h):
        raise ValueError(f"Cannot decode a meter number from {hex_id!r}")
    number = str(int(h[12:], 16)).zfill(8)[:8]
    maker = bytes.fromhex(h[4:10]).decode("ascii")
    return f"{int(h[2:4], 16)} {maker}{int(h[10:12], 16):02d} {number[:4]} {number[4:]}"


def utc(moment):
    """A datetime (naive: already UTC) or an RFC 3339 text as "2026-01-01T00:00:00.000Z"."""
    if isinstance(moment, str):
        text = moment.strip().replace("Z", "+00:00")
        # Python before 3.11 takes at most six digits of a second.
        text = re.sub(r"(\.\d{6})\d+", r"\1", text)
        moment = datetime.fromisoformat(text)
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment.isoformat(timespec="milliseconds") + "Z"


def convert(kind, time, values, factor=1.0):
    """One line of the file, or None where no required value is left."""
    line = {"time": utc(time)}
    for field in FIELDS[kind]:
        value = values.get(field)
        if value is None or value == "":
            continue
        value = float(value)
        if field in COUNTERS:
            value *= factor
            if value <= 0:
                continue
            value = round(value, 6)
        if math.isfinite(value):
            line[field] = value
    return line if any(field in line for field in REQUIRED[kind]) else None


def write(out, kind, meter, rows, factor=1.0):
    """Writes the file from (time, {field: value}) rows in order of time: (written, skipped, first, last)."""
    head = {"format": "metertwin-readings", "version": 1, "kind": kind}
    if meter:
        head["meter"] = meter
    out.write(json.dumps(head, ensure_ascii=False) + "\n")
    written = skipped = 0
    first = last = None
    for time, values in rows:
        line = None if time is None else convert(kind, time, values, factor)
        if line is None:
            skipped += 1
            continue
        out.write(json.dumps(line) + "\n")
        written += 1
        first = first or line["time"]
        last = line["time"]
    return written, skipped, first, last


def need(name):
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"{name} is not set (see metertwin-export.env.example)")
    return value


def identifier(name):
    if not re.fullmatch(r"[A-Za-z0-9_]+", name or ""):
        raise SystemExit(f"Not a table or column name: {name!r}")
    return f"`{name}`"


def database():
    """A connection with the login of the environment, by whichever of the two drivers is installed."""
    login = {"host": os.environ.get("METER_DB_HOST", "localhost"), "user": need("METER_DB_USER"),
             "password": need("METER_DB_PASSWORD"), "database": need("METER_DB_NAME")}
    try:
        import mysql.connector
        return mysql.connector.connect(**login)
    except ImportError:
        import pymysql
        from pymysql.cursors import SSCursor
        return pymysql.connect(cursorclass=SSCursor, **login)


def existing_columns(cursor, table):
    cursor.execute(f"SHOW COLUMNS FROM {identifier(table)}")
    return {row[0] for row in cursor.fetchall()}


def mariadb_rows(cursor, table, time_column, columns, start=None, end=None):
    names = ", ".join(identifier(column) for column in columns.values())
    query = f"SELECT {identifier(time_column)}, {names} FROM {identifier(table)}"
    conditions, parameters = [], []
    for operator, bound in ((">=", start), ("<", end)):
        if bound:
            conditions.append(f"{identifier(time_column)} {operator} %s")
            parameters.append(utc(bound)[:-1].replace("T", " "))
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    cursor.execute(query + f" ORDER BY {identifier(time_column)}", parameters)
    while batch := cursor.fetchmany(5000):
        for row in batch:
            yield row[0], dict(zip(columns, row[1:]))


def flux(bucket, measurement, field, start=None, end=None):
    """The Flux query for one measurement; texts are quoted, so a name cannot change the query."""
    bounds = f"start: {utc(start) if start else 0}" + (f", stop: {utc(end)}" if end else "")
    return (f"from(bucket: {json.dumps(bucket)}) |> range({bounds}) "
            f"|> filter(fn: (r) => r._measurement == {json.dumps(measurement)} and r._field == {json.dumps(field)}) "
            '|> group() |> sort(columns: ["_time"]) |> keep(columns: ["_time", "_value"])')


def flux_values(lines):
    """(time, value) of an InfluxDB CSV answer, header and annotation lines left out."""
    time_at = value_at = None
    for row in csv.reader(lines):
        if not row or row[0].startswith("#"):
            continue
        if "_time" in row:
            time_at, value_at = row.index("_time"), row.index("_value")
        elif time_at is not None:
            yield row[time_at], row[value_at]


def influx_query(text):
    request = urllib.request.Request(
        need("INFLUXDB_URL").rstrip("/") + "/api/v2/query?" + urllib.parse.urlencode({"org": need("INFLUXDB_ORG")}),
        data=text.encode(), method="POST",
        headers={"Authorization": "Token " + need("INFLUXDB_TOKEN"), "Accept": "application/csv",
                 "Content-Type": "application/vnd.flux"})
    with urllib.request.urlopen(request, timeout=600) as response:
        yield from flux_values(io.TextIOWrapper(response, encoding="utf-8", newline=""))


def merged(series):
    """Several {field: [(time, value)]} as rows in order of time, one row per moment."""
    rows = {}
    for field, values in series.items():
        for time, value in values:
            rows.setdefault(utc(time), {})[field] = value
    return sorted(rows.items())


def parse_columns(kind, pairs):
    columns = {}
    for pair in pairs:
        field, _, name = pair.partition("=")
        if field not in FIELDS[kind] or not name:
            raise SystemExit(f"--column {pair!r}: expected FIELD=NAME with FIELD one of {', '.join(FIELDS[kind])}")
        columns[field] = name
    return columns


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True, choices=["mariadb", "influxdb"])
    parser.add_argument("--kind", required=True, choices=sorted(FIELDS))
    parser.add_argument("--output", required=True, help="the file to write")
    parser.add_argument("--meter", default="", help="meter number of the first line; electricity from a telegraf "
                        "table: decoded from SML_96_1_0 when left out")
    parser.add_argument("--table", help="mariadb: the table to read")
    parser.add_argument("--time-column", default="time", help="mariadb: the column with the time in UTC "
                        "(rollup tables: time_utc; default: time)")
    parser.add_argument("--column", action="append", default=[], metavar="FIELD=NAME",
                        help="the column (mariadb) or measurement (influxdb) of a field; repeat for more")
    parser.add_argument("--influx-field", default="value", help="influxdb: the _field to read (default: value)")
    parser.add_argument("--from", dest="start", help="first time, UTC unless an offset is given")
    parser.add_argument("--to", dest="end", help="time before which to stop")
    parser.add_argument("--factor", type=float, default=1.0, help="multiplies the counters, e.g. 0.001 for litres")
    args = parser.parse_args(argv)
    columns = parse_columns(args.kind, args.column)
    meter = args.meter

    with contextlib.ExitStack() as stack:
        if args.source == "influxdb":
            if not columns:
                raise SystemExit("influxdb needs --column FIELD=MEASUREMENT")
            bucket = need("INFLUXDB_BUCKET")
            rows = merged({field: influx_query(flux(bucket, name, args.influx_field, args.start, args.end))
                           for field, name in columns.items()})
        else:
            if not args.table:
                raise SystemExit("mariadb needs --table")
            connection = database()
            stack.callback(connection.close)
            cursor = connection.cursor()
            present = existing_columns(cursor, args.table)
            if not columns and args.kind == "electricity":
                columns = {field: name for field, name in TASMOTA.items() if name in present}
            if not columns:
                raise SystemExit("mariadb needs --column FIELD=COLUMN for this kind and table")
            missing = [name for name in [args.time_column, *columns.values()] if name not in present]
            if missing:
                raise SystemExit(f"No column {', '.join(missing)} in {args.table}")
            if not meter and args.kind == "electricity" and "SML_96_1_0" in present:
                cursor.execute(f"SELECT `SML_96_1_0` FROM {identifier(args.table)} WHERE `SML_96_1_0` IS NOT NULL "
                               f"ORDER BY {identifier(args.time_column)} DESC LIMIT 1")
                found = cursor.fetchall()
                meter = decode_meter_number(found[0][0]) if found else ""
            rows = mariadb_rows(cursor, args.table, args.time_column, columns, args.start, args.end)

        # Written beside the target and moved over it at the end, so that a run that fails leaves no half file.
        partial = args.output + ".part"
        try:
            with open(partial, "w", encoding="utf-8", newline="\n") as out:
                written, skipped, first, last = write(out, args.kind, meter, rows, args.factor)
            if not written:
                raise SystemExit(f"No readings ({skipped} rows without a value); nothing written")
            os.replace(partial, args.output)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(partial)

    print(f"{written} lines written, {skipped} skipped, {first} to {last} -> {args.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
