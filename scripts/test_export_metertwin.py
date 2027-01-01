#!/usr/bin/env python3
"""Tests for export_metertwin.py (made-up readings, no database)."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime
from unittest import mock

import export_metertwin as export


class Cursor:
    """A table of made-up rows that answers the script's queries."""

    def __init__(self, columns, rows):
        self.columns, self.rows, self.queries = columns, rows, []

    def execute(self, query, parameters=()):
        self.queries.append(query)
        if query.startswith("SHOW COLUMNS"):
            self.answer = [(name,) for name in self.columns]
        elif query.startswith("SELECT `SML_96_1_0`"):
            self.answer = [("0A01414243000001E240",)]
        else:
            names = [part.strip(" `") for part in query[len("SELECT "):query.index(" FROM")].split(",")]
            self.answer = [tuple(row.get(name) for name in names) for row in self.rows]

    def fetchall(self):
        answer, self.answer = self.answer, []
        return answer

    def fetchmany(self, size):
        answer, self.answer = self.answer[:size], self.answer[size:]
        return answer


def run(arguments, cursor=None, answers=None):
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "out.jsonl")
        connection = mock.Mock(**{"cursor.return_value": cursor})
        with mock.patch.object(export, "database", return_value=connection), \
                mock.patch.object(export, "influx_query", side_effect=lambda query: iter(answers.pop(0))), \
                mock.patch.dict(os.environ, {"INFLUXDB_BUCKET": "made-up"}), \
                contextlib.redirect_stderr(io.StringIO()) as said:
            export.main(arguments + ["--output", path])
        with open(path, encoding="utf-8") as file:
            return [json.loads(line) for line in file], said.getvalue()


class Export(unittest.TestCase):
    def test_electricity_from_the_telegraf_table(self):
        cursor = Cursor(["time", "SML_1_8_0__Bezug_Gesamt", "SML_16_7_0", "SML_96_1_0"], [
            {"time": datetime(2026, 1, 1, 0, 0, 5), "SML_1_8_0__Bezug_Gesamt": 100.5, "SML_16_7_0": -20.0},
            {"time": datetime(2026, 1, 1, 0, 0, 15), "SML_1_8_0__Bezug_Gesamt": 0.0},
        ])
        lines, said = run(["--source", "mariadb", "--kind", "electricity", "--table", "tasmota_METER1_SENSOR"], cursor)
        self.assertEqual(lines, [
            {"format": "metertwin-readings", "version": 1, "kind": "electricity", "meter": "1 ABC00 0012 3456"},
            {"time": "2026-01-01T00:00:05.000Z", "1.8.0": 100.5, "power_W": -20.0}])
        self.assertIn("1 lines written, 1 skipped", said)

    def test_gas_and_water_from_influxdb(self):
        answer = [("2026-01-01T00:00:00.123456789Z", "5000"), ("2026-01-01T01:00:00Z", "")]
        for kind in ("gas", "water"):
            lines, _ = run(["--source", "influxdb", "--kind", kind, "--column", "total_m3=Made_up_total",
                            "--meter", "M1", "--factor", "0.001"], answers=[list(answer)])
            self.assertEqual(lines[0]["kind"], kind)
            self.assertEqual(lines[1:], [{"time": "2026-01-01T00:00:00.123Z", "total_m3": 5.0}])

    def test_temperature_with_columns_of_its_own(self):
        cursor = Cursor(["time_utc", "mean", "low"], [
            {"time_utc": datetime(2026, 1, 1, 12), "mean": -3.5, "low": -4.0},
            {"time_utc": None, "mean": 1.0, "low": 0.0},
        ])
        lines, said = run(["--source", "mariadb", "--kind", "temperature", "--table", "room", "--time-column",
                           "time_utc", "--column", "temperature_C=mean", "--column", "temperature_C_min=low"], cursor)
        self.assertEqual(lines[1:], [{"time": "2026-01-01T12:00:00.000Z", "temperature_C": -3.5,
                                      "temperature_C_min": -4.0}])
        self.assertIn("1 skipped", said)

    def test_what_is_missing_or_odd_stops_the_run(self):
        for arguments in (["--source", "mariadb", "--kind", "water"],
                          ["--source", "influxdb", "--kind", "water"],
                          ["--source", "influxdb", "--kind", "water", "--column", "1.8.0=x"],
                          ["--source", "mariadb", "--kind", "water", "--table", "a; DROP TABLE b"]):
            with self.assertRaises(SystemExit):
                run(arguments, Cursor([], []), [])

    def test_the_answer_of_influxdb_and_the_query(self):
        answer = ["#group,false\r\n", ",result,table,_time,_value\r\n", ",,0,2026-01-01T00:00:00Z,1.5\r\n", "\r\n"]
        self.assertEqual(list(export.flux_values(answer)), [("2026-01-01T00:00:00Z", "1.5")])
        self.assertIn('r._measurement == "a\\"b"', export.flux("bucket", 'a"b', "value"))


if __name__ == "__main__":
    unittest.main()
