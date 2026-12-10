#!/usr/bin/env python3
"""Excel table "Ihre Verbrauchsmengen" like the utility's annual statement, filled from the database.

For each tariff (HT, NT) one row per billing period (Zeitraum), with the meter reading (Zählerstand) at
the start and the end of the period and the consumption (Verbrauch) in between, plus a Summe row.
The readings are the last database reading at or before 00:00 (local time) of the period boundary,
rounded to whole kWh like on the statement; Verbrauch is end minus start (an Excel formula).

The boundaries are the first day of each period, plus the day after the last one:
    --boundaries 2025-11-01,2026-01-01,2026-02-01,2026-02-10,2026-03-13,2026-11-01
gives 01.11.25-31.12.25, 01.01.26-31.01.26, 01.02.26-09.02.26, 10.02.26-12.03.26, 13.03.26-31.10.26.

Database settings come from the same METER_DB_* / METER_DEVICE_ID variables as the other scripts
(see presentation/email/three-phase-meter-mail.env.example). The meter number is decoded from the
database unless --meter is given.

    python3 billing_statement_excel.py --output statement.xlsx
"""
import argparse
import os
import re
import sys
from datetime import date, datetime, timedelta

import pytz
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side

DEFAULT_BOUNDARIES = "2025-11-01,2026-01-01,2026-02-01,2026-02-10,2026-03-13,2026-11-01"
TARIFFS = [("HT", "SML_1_8_1__Bezug_HT"), ("NT", "SML_1_8_2__Bezug_NT")]
TITLE_COLOR = "E8685D"
LINE = Side(style="thin", color="333333")
HEAD_LINE = Side(style="medium", color="333333")


def parse_boundaries(text):
    days = [date.fromisoformat(p.strip()) for p in text.split(",") if p.strip()]
    if len(days) < 2 or days != sorted(set(days)):
        raise ValueError("--boundaries needs at least two ascending, distinct dates")
    return days


def decode_meter_number(hex_id):
    """Same decoding as meter_reading2consumption.decode_meter_number, without the blanks: 1EBZ0102572678 style."""
    h = (hex_id or "").strip()
    if len(h) < 14 or not re.fullmatch(r"[0-9A-Fa-f]+", h):
        raise ValueError(f"Cannot decode meter number from {hex_id!r}")
    sparte = int(h[2:4], 16)
    hersteller = bytes.fromhex(h[4:10]).decode("ascii")
    block = f"{int(h[10:12], 16):02d}"
    nummer = str(int(h[12:], 16)).zfill(8)[:8]
    return f"{sparte}{hersteller}{block}{nummer}"


def local_midnight_utc(day, tz):
    return tz.localize(datetime(day.year, day.month, day.day)).astimezone(pytz.utc).replace(tzinfo=None)


def whole_kwh(x):
    return int(x + 0.5)


def read_boundary(cur, table, column, day, tz):
    """(reading time UTC, value) of the last reading at or before local midnight of `day`."""
    limit = local_midnight_utc(day, tz)
    cur.execute(f"SELECT `time`, `{column}` FROM `{table}` WHERE `time` <= %s AND `{column}` IS NOT NULL "
                "ORDER BY `time` DESC LIMIT 1", (limit.strftime("%Y-%m-%d %H:%M:%S"),))
    row = cur.fetchone()
    if not row:
        raise ValueError(f"No {column} reading at or before {day} in {table}")
    return row[0], float(row[1]), limit


def load_readings(db_config, device_id, boundaries, tz, meter=None):
    import mysql.connector
    if not re.fullmatch(r"[A-Za-z0-9_]+", device_id or ""):
        raise ValueError(f"Invalid device id {device_id!r}")
    table = f"tasmota_{device_id}_SENSOR"
    conn = mysql.connector.connect(**db_config)
    try:
        cur = conn.cursor()
        if meter is None:
            cur.execute(f"SELECT `SML_96_1_0` FROM `{table}` WHERE `SML_96_1_0` IS NOT NULL ORDER BY `time` DESC LIMIT 1")
            row = cur.fetchone()
            if not row:
                raise ValueError(f"No SML_96_1_0 in {table} and no --meter given")
            meter = decode_meter_number(row[0])
        readings = {}
        for name, column in TARIFFS:
            readings[name] = []
            for day in boundaries:
                t, value, limit = read_boundary(cur, table, column, day, tz)
                if limit - t > timedelta(hours=1):
                    print(f"warning: the reading for {day} ({name}) is from {t} UTC, "
                          f"{limit - t} before the boundary", file=sys.stderr)
                readings[name].append(value)
        cur.close()
    finally:
        conn.close()
    return meter, readings


def build_workbook(meter, boundaries, readings, path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Verbrauchsmengen"
    ws.sheet_view.showGridLines = False
    base = Font(name="Arial", size=11, color="000000")
    bold = Font(name="Arial", size=11, bold=True, color="000000")
    right = Alignment(horizontal="right", vertical="center")
    left = Alignment(horizontal="left", vertical="center")

    ws["A1"] = "Ihre Verbrauchsmengen"
    ws["A1"].font = Font(name="Arial", size=14, bold=True, color=TITLE_COLOR)

    heads = {1: "Zählernummer", 3: "Zeitraum", 4: "Zählerstand", 6: "Verbrauch"}
    for col in range(1, 7):
        c = ws.cell(row=3, column=col, value=heads.get(col))
        c.font = bold
        c.border = Border(bottom=HEAD_LINE)
        c.alignment = left if col == 1 else right
    ws.merge_cells("D3:E3")

    r = 4
    for name, _ in TARIFFS:
        first = r
        for i in range(len(boundaries) - 1):
            start, end = boundaries[i], boundaries[i + 1] - timedelta(days=1)
            vals = readings[name]
            row = [meter if i == 0 else None, name,
                   f"{start:%d.%m.%y} - {end:%d.%m.%y}",
                   whole_kwh(vals[i]), whole_kwh(vals[i + 1]), f"=E{r}-D{r}"]
            for col, v in enumerate(row, start=1):
                c = ws.cell(row=r, column=col, value=v)
                c.font = base
                c.border = Border(bottom=LINE)
                c.alignment = left if col == 1 else right
            ws.cell(row=r, column=4).number_format = '#,##0" -"'
            ws.cell(row=r, column=5).number_format = '#,##0'
            ws.cell(row=r, column=6).number_format = '#,##0" kWh"'
            r += 1
        last = r - 1
        ws.cell(row=r, column=1, value="Summe")
        ws.cell(row=r, column=3, value=f"{boundaries[0]:%d.%m.%y} - {boundaries[-1] - timedelta(days=1):%d.%m.%y}")
        ws.cell(row=r, column=6, value=f"=SUM(F{first}:F{last})")
        for col in range(1, 7):
            c = ws.cell(row=r, column=col)
            c.font = bold
            c.border = Border(bottom=HEAD_LINE)
            c.alignment = left if col == 1 else right
        ws.cell(row=r, column=6).number_format = '#,##0" kWh"'
        r += 1

    for col, width in zip("ABCDEF", (20, 8, 24, 14, 12, 16)):
        ws.column_dimensions[col].width = width
    wb.save(path)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--boundaries", default=DEFAULT_BOUNDARIES,
                   help="First day of each period plus the day after the last one (default: the statement's dates)")
    p.add_argument("--output", required=True, help="Excel file to write")
    p.add_argument("--meter", help="Meter number to print (default: decoded from the database, e.g. 1ABC0012345678)")
    p.add_argument("--timezone", default="Europe/Berlin")
    p.add_argument("--db-host", default=os.environ.get("METER_DB_HOST", "localhost"))
    p.add_argument("--db-port", type=int, default=int(os.environ.get("METER_DB_PORT", "3306")))
    p.add_argument("--db-user", default=os.environ.get("METER_DB_USER"))
    p.add_argument("--db-password", default=os.environ.get("METER_DB_PASSWORD"))
    p.add_argument("--db-name", default=os.environ.get("METER_DB_NAME"))
    p.add_argument("--device-id", default=os.environ.get("METER_DEVICE_ID"))
    args = p.parse_args()
    missing = [n for n, v in (("--db-user", args.db_user), ("--db-password", args.db_password),
                              ("--db-name", args.db_name), ("--device-id", args.device_id)) if not v]
    if missing:
        p.error(f"needs {', '.join(missing)} (or the METER_DB_*/METER_DEVICE_ID variables)")
    boundaries = parse_boundaries(args.boundaries)
    db = dict(host=args.db_host, port=args.db_port, user=args.db_user, password=args.db_password,
              database=args.db_name)
    meter, readings = load_readings(db, args.device_id, boundaries, pytz.timezone(args.timezone), args.meter)
    build_workbook(meter, boundaries, readings, args.output)
    print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
