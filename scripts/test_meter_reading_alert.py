#!/usr/bin/env python3
"""Tests for the decisions in meter_reading_alert.py (made-up readings, no database, no ntfy)."""

import unittest
from datetime import datetime, timedelta

from meter_reading_alert import check_database, check_readings

START = datetime(2026, 1, 15, 12, 0)


def at(minutes):
    return START + timedelta(minutes=minutes)


class Readings(unittest.TestCase):
    def run_at(self, state, minute, value, since):
        return check_readings(state, at(minute), (value, since), lambda old, began: since)

    def test_quiet_while_values_change_or_gap_is_short(self):
        for minute in (0, 9, 10):
            message, _ = self.run_at({}, minute, 100.0, START)
            self.assertIsNone(message)

    def test_alert_after_ten_minutes_then_hourly(self):
        sent = []
        state = {}
        for minute in range(0, 135):
            message, state = self.run_at(state, minute, 100.0, START)
            if message:
                sent.append(minute)
        self.assertEqual(sent, [11, 71, 131])

    def test_back_only_once(self):
        _, state = self.run_at({}, 11, 100.0, START)
        message, state = self.run_at(state, 45, 101.0, at(45))
        self.assertIn("wieder an", message[0])
        self.assertIn("Ausfall: 45 Min.", message[0])
        message, _ = self.run_at(state, 46, 101.1, at(46))
        self.assertIsNone(message)

    def test_same_value_stored_again_is_not_back(self):
        _, state = self.run_at({}, 11, 100.0, START)
        message, _ = self.run_at(state, 30, 100.0, START)
        self.assertIsNone(message)

    def test_undelivered_message_is_repeated(self):
        first, _ = self.run_at({}, 11, 100.0, START)
        again, _ = self.run_at({}, 12, 100.0, START)
        self.assertTrue(first and again)


class Database(unittest.TestCase):
    def test_short_outage_is_silent(self):
        _, state = check_database({}, at(0), OSError())
        message, state = check_database(state, at(5), None)
        self.assertIsNone(message)
        self.assertIsNone(state["database"])

    def test_long_outage_and_return(self):
        _, state = check_database({}, at(0), OSError())
        message, state = check_database(state, at(11), OSError())
        self.assertIn("nicht erreichbar", message[0])
        message, _ = check_database(state, at(20), None)
        self.assertIn("wieder erreichbar", message[0])


if __name__ == "__main__":
    unittest.main()
