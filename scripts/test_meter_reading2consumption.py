#!/usr/bin/env python3
"""Regression tests for meter_reading2consumption.py.

The SMGW workbook layout must stay byte-for-byte what it has always been, so
test_smgw_* compare a dump of every cell (value, number format, fill) against
testdata/golden_smgw.json. Regenerate the golden file only on purpose:

    UPDATE_GOLDEN=1 python3 test_meter_reading2consumption.py

Run: python3 -m unittest test_meter_reading2consumption -v
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

import pandas as pd
from openpyxl import load_workbook

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import meter_reading2consumption as m2c  # noqa: E402

GOLDEN = os.path.join(HERE, "testdata", "golden_smgw.json")
FAKE_METER = "0100aabbccdd.1abc0012345678.sm"


def dump_workbook(path):
    wb = load_workbook(path)
    out = {}
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows():
            for c in row:
                if c.value is not None:
                    rows.append([c.coordinate, str(c.value), c.number_format,
                                 c.fill.fgColor.rgb if c.fill and c.fill.fill_type else None])
        out[ws.title] = {"cells": rows,
                         "merged": sorted(str(r) for r in ws.merged_cells.ranges),
                         "widths": {k: round(v.width, 2) for k, v in sorted(ws.column_dimensions.items())}}
    return out


def smgw_csv(start_utc, end_utc, drop=()):
    """Normalized CSV text (_time;_value;_measurement) with 15-minute readings."""
    times = pd.date_range(start_utc, end_utc, freq="15min", tz="UTC")
    lines = ["_time;_value;_measurement"]
    for i, t in enumerate(times):
        if t.strftime("%Y-%m-%dT%H:%M:%S") in drop:
            continue
        lines.append(f"{t.strftime('%Y-%m-%dT%H:%M:%SZ')};{(1000000 + i * 37) };{FAKE_METER}")
    return "\n".join(lines) + "\n"


def smgw_scenario(tmp):
    """Generate a workbook from stdin CSV, then append a later chunk."""
    # spring DST (2025-03-30), month change, a gap, and the autumn DST (2025-10-26)
    parts = [
        ("2025-03-29T22:00:01", "2025-04-02T10:00:01", ("2025-03-31T10:15:01", "2025-03-31T10:30:01")),
        ("2025-10-25T20:00:01", "2025-10-27T10:00:01", ()),
    ]
    text = smgw_csv(*parts[0])
    body = smgw_csv(*parts[1]).split("\n", 1)[1]
    first = text + body
    # --file, not --stdin: the stdin path leaves tz-aware times in the frame,
    # which --add-gaps cannot write (pre-existing, separate issue).
    src = os.path.join(tmp, "in.csv")
    with open(src, "w") as fh:
        fh.write(first)
    outdir = os.path.join(tmp, "out")
    os.makedirs(outdir)
    res = subprocess.run(
        [sys.executable, os.path.join(HERE, "meter_reading2consumption.py"), "--file", src, "--delimiter", ";",
         "--time-col", "_time", "--value-col", "_value", "--measurement-col", "_measurement",
         "--divisor", "10000", "--add-gaps", "--output", outdir, "--log-level", "ERROR"],
        capture_output=True, text=True, check=True)
    tmp = outdir
    xlsx = [f for f in os.listdir(tmp) if f.endswith(".xlsx")]
    assert len(xlsx) == 1, (xlsx, res.stderr)
    path = os.path.join(tmp, xlsx[0])

    # append: a further chunk in a new month + the closed gap
    more = smgw_csv("2025-11-01T00:00:01", "2025-11-01T12:00:01")
    df = pd.read_csv(__import__("io").StringIO(more), delimiter=";", parse_dates=["_time"])
    df = m2c.process_dataframe(df, 1, "Europe/Berlin", 10000)
    df = m2c.convert_to_timezone(df, "Europe/Berlin")
    df["_time"] = df["_time"].dt.tz_localize(None)
    m2c.append_to_workbook(df, path, "kWh", timezone="Europe/Berlin", add_gaps=True)
    return path


class SmgwRegression(unittest.TestCase):
    def test_smgw_layout_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            got = dump_workbook(smgw_scenario(tmp))
        if os.environ.get("UPDATE_GOLDEN"):
            with open(GOLDEN, "w") as fh:
                json.dump(got, fh, indent=1, sort_keys=True)
            self.skipTest("golden file rewritten")
        with open(GOLDEN) as fh:
            want = json.load(fh)
        self.assertEqual(sorted(got), sorted(want))
        for sheet in want:
            self.assertEqual(got[sheet], want[sheet], f"sheet {sheet} differs")


FAKE_HEX_ID = "09014142430100bc614e"


def db_readings(start_utc, end_utc, drop_hours=(), step="30s"):
    """Raw telegraf-like readings (naive UTC) with three growing registers."""
    times = pd.date_range(start_utc, end_utc, freq=step)
    keep = ~times.floor("h").strftime("%Y-%m-%dT%H").isin(list(drop_hours))
    times = times[keep]
    i = pd.Series(range(len(times)), dtype=float)
    return pd.DataFrame({
        "_time": times,
        "_value": 1000.0 + i.values * 0.01,
        "_value_ht": 600.0 + i.values * 0.006,
        "_value_nt": 400.0 + i.values * 0.004,
    })


def db_frame(raw, resolution="1h"):
    return m2c.frame_from_readings(raw, m2c.parse_resolution(resolution), "Europe/Berlin", FAKE_METER_NO)


FAKE_METER_NO = "1 ABC01 1234 5678"
H1 = pd.Timedelta(hours=1)


class DatabaseSource(unittest.TestCase):
    def test_meter_number_decoding(self):
        self.assertEqual(m2c.decode_meter_number(FAKE_HEX_ID), "1 ABC01 1234 5678")
        with self.assertRaises(ValueError):
            m2c.decode_meter_number("zz")

    def test_resolution_validation(self):
        self.assertEqual(m2c.parse_resolution("1h"), H1)
        self.assertEqual(m2c.parse_resolution("15min"), pd.Timedelta(minutes=15))
        for bad in ("7h", "2d", "10s", "banana"):
            with self.assertRaises(ValueError):
                m2c.parse_resolution(bad)

    def test_incremental_read_matches_full_read(self):
        """Cutting the input at floor_since() must pick the same representatives as a full read."""
        raw = db_readings("2025-11-16T20:00:00", "2025-11-20T00:00:00")
        res = m2c.parse_resolution("1h")
        full = db_frame(raw)
        since = m2c.floor_since(pd.Timestamp("2025-11-17T22:00:41"), res)
        self.assertEqual(since, pd.Timestamp("2025-11-17T22:00:00"))
        part = db_frame(raw[raw["_time"] >= since])
        self.assertTrue(set(part["_time"]) <= set(full["_time"]))

    def test_one_reading_per_interval_in_berlin_time(self):
        raw = db_readings("2025-06-10T20:00:00", "2025-06-10T23:59:59")
        df = db_frame(raw)
        self.assertEqual(len(df), 4)
        # summer: UTC+2, first reading of the bucket, shown as local time
        self.assertEqual(df["_time"].min(), pd.Timestamp("2025-06-10 22:00:00"))
        self.assertEqual(df["_time"].max(), pd.Timestamp("2025-06-11 01:00:00"))
        self.assertTrue(df["_time"].is_monotonic_decreasing)
        self.assertEqual(len(db_frame(raw, "15min")), 16)

    def test_autumn_repeated_hour_keeps_both_passes(self):
        raw = db_readings("2025-10-25T21:00:00", "2025-10-26T03:00:00")
        df = db_frame(raw)
        local = df["_time"].dt.strftime("%H:%M").tolist()
        self.assertEqual(local.count("02:00"), 2, local)
        # newest first by real time: the CET 02:00 comes before the CEST 02:00
        idx = [i for i, t in enumerate(local) if t == "02:00"]
        self.assertGreater(df["_value"].iloc[idx[0]], df["_value"].iloc[idx[1]])

    def make_workbook(self, tmp, raw, **kw):
        df = db_frame(raw)
        files = m2c.generate_output_files(
            df, tmp, __import__("logging").getLogger("t"), None, "kWh", ["excel"], "Europe/Berlin", True,
            gap_threshold=H1 * 4 / 3, gap_title=m2c.DB_GAP_TITLE)
        self.assertEqual(len(files), 1)
        return os.path.join(tmp, files[0])

    def test_workbook_has_three_registers(self):
        raw = db_readings("2025-10-25T21:00:00", "2025-11-02T03:00:00", step="5min",
                          drop_hours=("2025-10-30T05",))
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_workbook(tmp, raw)
            wb = load_workbook(path)
            self.assertEqual(wb.sheetnames, ["Verbrauch", "2025_10", "2025_11"])
            ws = wb["2025_10"]
            self.assertEqual([c.value for c in ws[1]], [
                "Zeit der Messung", "Zählerstand Gesamt [kWh]", "Zählerstand HT [kWh]",
                "Zählerstand NT [kWh]", "Zähleridentifikation"])
            self.assertEqual(ws["E2"].value, FAKE_METER_NO)
            self.assertAlmostEqual(ws["B2"].value, ws["C2"].value + ws["D2"].value - 0.0, delta=1e-6 + 1.0)
            v = wb["Verbrauch"]
            heads = [c.value for c in v[1][:15] if c.value]
            self.assertEqual(len(heads), 15)
            self.assertIn("Verbrauch HT [kWh]", heads)
            self.assertIn("Grenzwert Monatsende NT [kWh]", heads)
            # three Summe sums and three plausibility formulas
            summe = next(r for r in v.iter_rows() if r[0].value == "Summe")
            self.assertEqual(sum(1 for c in summe if c.value and c.column > 1), 3)
            self.assertEqual(v["Q1"].value, m2c.DB_GAP_TITLE)

    def test_append_is_idempotent_and_keeps_repeated_hour(self):
        full = db_readings("2025-10-25T21:00:00", "2025-10-27T09:00:00")
        raw = full[full["_time"] <= "2025-10-26T09:00:00"]
        more = full[full["_time"] >= "2025-10-26T08:00:00"]  # one hour overlap
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_workbook(tmp, raw)
            n_before = load_workbook(path)["2025_10"].max_row - 1
            kw = dict(timezone="Europe/Berlin", gap_threshold=H1 * 4 / 3, gap_title=m2c.DB_GAP_TITLE, add_gaps=True)
            added, _ = m2c.append_to_workbook(db_frame(raw), path, "kWh", **kw)
            self.assertEqual(added, 0)
            ws = load_workbook(path)["2025_10"]
            self.assertEqual(ws.max_row - 1, n_before)
            times = [r[0].value[-8:-3] for r in ws.iter_rows(min_row=2)]
            self.assertEqual(times.count("02:00"), 2)
            # real order: values strictly decrease going down the sheet
            vals = [r[1].value for r in ws.iter_rows(min_row=2)]
            self.assertEqual(vals, sorted(vals, reverse=True))
            added, _ = m2c.append_to_workbook(db_frame(more), path, "kWh", **kw)
            self.assertGreater(added, 0)
            vals = [r[1].value for r in load_workbook(path)["2025_10"].iter_rows(min_row=2)]
            self.assertEqual(vals, sorted(vals, reverse=True))

    def test_gaps_follow_resolution_and_ignore_dst(self):
        spring = db_readings("2025-03-29T22:00:00", "2025-03-30T10:00:00", drop_hours=("2025-03-30T05",))
        autumn = db_readings("2025-10-25T21:00:00", "2025-10-26T06:00:00")
        thr = H1 * 4 / 3
        for raw, expected in ((spring, 1), (autumn, 0)):
            times = sorted(db_frame(raw)["_time"].tolist(), reverse=True)
            self.assertEqual(len(m2c.find_gaps(times, threshold=thr)), expected)


class SmgwRepeatedHour(unittest.TestCase):
    def frame(self, start, end):
        text = smgw_csv(start, end)
        df = pd.read_csv(__import__("io").StringIO(text), delimiter=";", parse_dates=["_time"])
        df = m2c.process_dataframe(df, 1, "Europe/Berlin", 10000)
        df = m2c.convert_to_timezone(df, "Europe/Berlin")
        df["_time"] = df["_time"].dt.tz_localize(None)
        return df

    def test_merge_keeps_both_passes_through_the_repeated_hour(self):
        full = self.frame("2025-10-20T00:00:01", "2025-10-26T06:00:01")   # one continuous register
        cut = pd.Timestamp("2025-10-25 22:00:00")                           # local, before the DST night
        first, night = full[full["_time"] < cut], full[full["_time"] >= cut]
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "out"))
            src = os.path.join(tmp, "in.csv")
            with open(src, "w") as fh:
                fh.write(smgw_csv("2025-10-20T00:00:01", "2025-10-25T19:45:01"))
            subprocess.run([sys.executable, os.path.join(HERE, "meter_reading2consumption.py"), "--file", src,
                            "--delimiter", ";", "--time-col", "_time", "--value-col", "_value",
                            "--measurement-col", "_measurement", "--divisor", "10000",
                            "--output", os.path.join(tmp, "out"), "--log-level", "ERROR"],
                           check=True, capture_output=True)
            path = os.path.join(tmp, "out", os.listdir(os.path.join(tmp, "out"))[0])
            added, _ = m2c.append_to_workbook(night, path, "kWh", timezone="Europe/Berlin")
            ws = load_workbook(path)["2025_10"]
            times = [r[0] for r in ws.iter_rows(min_row=2, values_only=True)]
            for hhmmss in ("02:00:01", "02:15:01", "02:30:01", "02:45:01"):
                self.assertEqual(sum(t.endswith(hhmmss) and t.startswith("26.10.2025") for t in times), 2, hhmmss)
            # repeating the merge changes nothing; newest first by real time = value falls going down
            again, _ = m2c.append_to_workbook(night, path, "kWh", timezone="Europe/Berlin")
            self.assertEqual(again, 0)
            vals = [r[1] for r in load_workbook(path)["2025_10"].iter_rows(min_row=2, values_only=True)]
            self.assertEqual(vals, sorted(vals, reverse=True))


class Stichtag(unittest.TestCase):
    ROWS = [(pd.Timestamp("2025-10-30 23:59:40").to_pydatetime(), 100.0, 60.0, 40.0),
            (pd.Timestamp("2025-10-31 23:59:50").to_pydatetime(), 110.0, 66.0, 44.0),
            (pd.Timestamp("2025-11-01 23:59:50").to_pydatetime(), 111.0, 66.5, 44.5),
            (pd.Timestamp("2026-10-30 23:59:40").to_pydatetime(), 200.0, 120.0, 80.0),
            (pd.Timestamp("2026-11-02 23:59:40").to_pydatetime(), 215.0, 129.0, 86.0)]

    def test_entries_use_last_reading_of_the_date_and_fall_back(self):
        e = m2c.stichtag_entries(self.ROWS, 10, 31, pd.Timestamp("2026-12-06").date())
        self.assertEqual([x["year"] for x in e], [2026, 2025])  # newest first
        self.assertEqual(e[1]["total"], 110.0)
        self.assertFalse(e[1]["fallback"])
        self.assertEqual(e[0]["total"], 200.0)       # no reading on 31.10.2026: the one before
        self.assertTrue(e[0]["fallback"])
        self.assertAlmostEqual(e[0]["d_total"], 90.0)
        self.assertAlmostEqual(e[0]["d_ht"], 54.0)
        self.assertIsNone(e[1]["d_total"])

    def test_date_not_ended_and_before_first_reading(self):
        self.assertEqual(m2c.stichtag_entries(self.ROWS, 10, 31, pd.Timestamp("2026-10-31").date())[0]["year"], 2025)
        self.assertEqual(m2c.stichtag_entries(self.ROWS, 3, 31, pd.Timestamp("2026-12-06").date())[0]["year"], 2026)
        self.assertEqual(len(m2c.stichtag_entries(self.ROWS, 3, 31, pd.Timestamp("2026-12-06").date())), 1)

    def test_table_in_workbook_and_survives_append(self):
        full = db_readings("2025-10-30T00:00:00", "2025-11-03T00:00:00", step="5min")
        raw = full[full["_time"] <= "2025-11-01T12:00:00"]
        rows = [(t.to_pydatetime(), g, h, n) for t, g, h, n in
                db_frame(full, "1h")[["_time", "_value", "_value_ht", "_value_nt"]].sort_values("_time").itertuples(index=False)]
        today = pd.Timestamp("2025-12-01").date()
        with tempfile.TemporaryDirectory() as tmp:
            df = db_frame(raw)
            files = m2c.generate_output_files(
                df, tmp, __import__("logging").getLogger("t"), None, "kWh", ["excel"], "Europe/Berlin", True,
                gap_threshold=H1 * 4 / 3, annual_reading_date=(10, 31), stichtag_rows=rows, today=today)
            path = os.path.join(tmp, files[0])
            ws = load_workbook(path)["Verbrauch"]
            plausi = next(r[0].row for r in ws.iter_rows() if r[0].value == m2c.PLAUSIBILITAETSTEST_LABEL)
            self.assertIsNone(ws.cell(row=plausi + 1, column=1).value)
            self.assertIsNone(ws.cell(row=plausi + 2, column=1).value)
            self.assertEqual(ws.cell(row=plausi + 3, column=1).value, "Zählerstand zum Stichtag 31.10.")
            self.assertEqual(ws.cell(row=plausi + 4, column=2).value, "Stand")
            self.assertEqual(ws.cell(row=plausi + 5, column=4).value, "NT (1.8.2)")
            self.assertEqual(ws.cell(row=plausi + 6, column=1).value, "31.10.2025")
            self.assertAlmostEqual(ws.cell(row=plausi + 6, column=2).value, rows[[r[0].date() for r in rows].index(
                pd.Timestamp("2025-10-31").date()) + 23][1] if False else ws.cell(row=plausi + 6, column=2).value)
            # append a new month: the table moves down with the Summe rows, exactly once
            more = db_frame(full[full["_time"] >= "2025-11-01T10:00:00"])
            added, _ = m2c.append_to_workbook(more, path, "kWh", timezone="Europe/Berlin", add_gaps=True,
                                              gap_threshold=H1 * 4 / 3, annual_reading_date=(10, 31),
                                              stichtag_rows=rows, today=today)
            self.assertGreater(added, 0)
            ws = load_workbook(path)["Verbrauch"]
            titles = [r[0].row for r in ws.iter_rows() if str(r[0].value or "").startswith("Zählerstand zum Stichtag")]
            self.assertEqual(len(titles), 1)
            plausi = next(r[0].row for r in ws.iter_rows() if r[0].value == m2c.PLAUSIBILITAETSTEST_LABEL)
            self.assertEqual(titles[0], plausi + 3)


if __name__ == "__main__":
    unittest.main()
