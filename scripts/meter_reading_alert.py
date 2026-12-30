#!/usr/bin/env python3
"""ntfy alert when the meter readings in the database stop, and when they come back.

Meant to run from cron every minute. "Stopped" means that the total import counter
(SML_1_8_0) has not changed for more than LIMIT. The age of the newest row is not
enough: a reader that lost the meter keeps sending its last values, and those are
stored again after a telegraf restart.

  offline for more than 10 minutes   alert at once, then every hour
  counter changes again              one message
  database unreachable               the same rules, with its own messages

All messages are German and have the highest ntfy priority. State is kept in a
small JSON file; it only advances when a message was really delivered, so a
failed delivery is retried on the next run.

Environment (see meter-reading-alert.env.example):
  METER_DB_HOST, METER_DB_USER, METER_DB_PASSWORD, METER_DB_NAME, METER_DEVICE_ID
  NTFY_SERVER, NTFY_TOKEN, NTFY_TOPIC_METER, NTFY_TITLE_METER (optional)
"""

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

LIMIT = timedelta(minutes=10)
# Slightly under an hour, so that the start-up time of cron does not shift every reminder by a minute.
REPEAT = timedelta(minutes=59, seconds=30)
LOCAL = ZoneInfo("Europe/Berlin")
COUNTER = "`SML_1_8_0__Bezug_Gesamt`"


def local(moment):
    return moment.replace(tzinfo=timezone.utc).astimezone(LOCAL).strftime("%d.%m. %H:%M Uhr")


def duration(delta):
    minutes = int(delta.total_seconds() // 60)
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    parts = [f"{days} {'Tag' if days == 1 else 'Tage'}"] if days else []
    if hours:
        parts.append(f"{hours} Std.")
    parts.append(f"{minutes} Min.")
    return " ".join(parts)


def due(entry, now):
    sent = entry.get("sent")
    return sent is None or now - datetime.fromisoformat(sent) >= REPEAT


def check_readings(state, now, reading, recovered_at):
    """Return (message or None, state after the message was delivered).

    reading: (value, first time this value was stored) of the newest counter value.
    recovered_at: function(value, since) -> first time after "since" with another value.
    Times are naive UTC, as in the database.
    """
    value, since = reading
    offline = state.get("readings")
    stale = now - since > LIMIT

    if offline and value != offline["value"]:
        began = datetime.fromisoformat(offline["since"])
        back = recovered_at(offline["value"], began) or since
        text = (f"Die Zählerwerte kommen wieder an (seit {local(back)}). "
                f"Ausfall: {duration(back - began)}")
        # If the readings stopped again in the meantime, the next run reports that.
        return (text, "white_check_mark"), {**state, "readings": None}

    if (stale or offline) and due(offline or {}, now):
        text = (f"Seit {local(since)} kommen keine neuen Zählerwerte an "
                f"(seit {duration(now - since)}). Bitte den Lesekopf prüfen.")
        entry = {"value": value, "since": since.isoformat(), "sent": now.isoformat()}
        return (text, "warning"), {**state, "readings": entry}

    return None, state


def check_database(state, now, error):
    """Same idea for an unreachable database. error is None when it answered."""
    down = state.get("database")
    if error is None:
        if down and down.get("sent"):
            began = datetime.fromisoformat(down["since"])
            text = f"Die Zählerdatenbank ist wieder erreichbar. Ausfall: {duration(now - began)}"
            return (text, "white_check_mark"), {**state, "database": None}
        return None, {**state, "database": None}

    down = down or {"since": now.isoformat()}
    began = datetime.fromisoformat(down["since"])
    if now - began > LIMIT and due(down, now):
        text = f"Die Zählerdatenbank ist seit {local(began)} nicht erreichbar."
        return (text, "warning"), {**state, "database": {**down, "sent": now.isoformat()}}
    return None, {**state, "database": down}


def connect():
    import mysql.connector

    device = os.environ["METER_DEVICE_ID"]
    if not re.fullmatch(r"[A-Za-z0-9_]+", device):
        raise ValueError("METER_DEVICE_ID may only contain letters, digits and _")
    conn = mysql.connector.connect(
        host=os.environ.get("METER_DB_HOST", "localhost"),
        user=os.environ["METER_DB_USER"],
        password=os.environ["METER_DB_PASSWORD"],
        database=os.environ["METER_DB_NAME"],
        connection_timeout=15,
    )
    return conn, f"`tasmota_{device}_SENSOR`"


def latest_reading(cur, table):
    # A reader that restarts without a meter reports 0: that is no reading.
    valid = f"{COUNTER} > 0"
    cur.execute(f"SELECT {COUNTER}, `time` FROM {table} WHERE {valid} ORDER BY `time` DESC LIMIT 1")
    row = cur.fetchone()
    if row is None:
        raise RuntimeError(f"no readings in {table}")
    value, newest = row
    cur.execute(f"SELECT `time` FROM {table} WHERE {valid} AND {COUNTER} <> %s ORDER BY `time` DESC LIMIT 1", (value,))
    previous = cur.fetchone()
    cur.execute(f"SELECT MIN(`time`) FROM {table} WHERE {valid} AND `time` > %s",
                (previous[0] if previous else datetime(1970, 1, 2),))
    return value, cur.fetchone()[0] or newest


def publish(text, tag):
    body = {
        "topic": os.environ["NTFY_TOPIC_METER"],
        "title": os.environ.get("NTFY_TITLE_METER", "Stromablesung"),
        "message": text,
        "priority": 5,
        "tags": [tag],
    }
    headers = {"Content-Type": "application/json"}
    if os.environ.get("NTFY_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['NTFY_TOKEN']}"
    request = urllib.request.Request(os.environ["NTFY_SERVER"], json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=20):
        pass


def load_state(path):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state))
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state", type=Path, default=Path.home() / ".local/state/meter-reading-alert.json")
    parser.add_argument("--dry-run", action="store_true", help="print the message, send and save nothing")
    args = parser.parse_args()

    for name in ("NTFY_SERVER", "NTFY_TOPIC_METER"):
        if not os.environ.get(name):
            sys.exit(f"{name} is not set")

    state = load_state(args.state)
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def deliver(message, new_state):
        nonlocal state
        if args.dry_run:
            if message:
                print(f"would send: {message[0]}")
            return
        if message:
            publish(*message)
            print(f"{local(now)} sent: {message[0]}", flush=True)
        if new_state != state:
            save_state(args.state, new_state)
            state = new_state

    try:
        conn, table = connect()
        cur = conn.cursor()
        reading = latest_reading(cur, table)
    except (KeyError, ValueError):
        raise
    except Exception as error:
        print(f"database: {error}", file=sys.stderr)
        deliver(*check_database(state, now, error))
        return

    def recovered_at(value, since):
        cur.execute(f"SELECT `time` FROM {table} WHERE `time` > %s AND {COUNTER} > 0 AND {COUNTER} <> %s "
                    "ORDER BY `time` LIMIT 1", (since, value))
        row = cur.fetchone()
        return row[0] if row else None

    deliver(*check_database(state, now, None))
    deliver(*check_readings(state, now, reading, recovered_at))
    conn.close()


if __name__ == "__main__":
    main()
