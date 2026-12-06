# Presentation: Excel workbook from the database

The same workbook the SMGW pipeline builds (a `Verbrauch` sheet with one row per
month, one `YYYY_MM` sheet per month, gap block, `Summe` and `Plausibilitätstest`
rows), but with the readings taken from the MariaDB/MySQL table that telegraf fills
(see `../../persistence/mysql/`) instead of from a smart meter gateway.
`scripts/meter_reading2consumption.py --from-database` does it; the workbook code is
the one the SMGW pipeline uses, so both look the same.

## What is different from the SMGW workbook

| | SMGW | Database |
|---|---|---|
| Source | gateway export files | `tasmota_<device-id>_SENSOR` |
| Registers | one | three: `SML_1_8_0` Gesamt, `SML_1_8_1` HT, `SML_1_8_2` NT |
| Month sheet | time, reading, meter | time, Gesamt, HT, NT, meter |
| `Verbrauch` sheet | columns A-G, gaps from I | A-G for Gesamt, H-K for HT, L-O for NT, gaps from Q |
| Interval | 15 minutes | `--resolution`, default `1h` |
| Gap threshold | 20 minutes | 4/3 of the resolution (80 minutes for `1h`) |
| Meter name | id from the gateway export | decoded from `SML_96_1_0` (e.g. `1 ABC01 1234 5678`) |

An SMGW run is unchanged: `scripts/test_meter_reading2consumption.py` compares every
cell of a generated SMGW workbook with a stored reference.

## Times

- The raw table keeps UTC. The workbook shows **Europe/Berlin wall-clock time**
  (`--timezone`), converted with the time zone database, so summer and winter time are
  right.
- The repeated hour at the end of summer time (02:00-02:59 occurs twice) keeps both
  passes. The two rows have the same local time; the sheet lists the later one first.
  Because of that a database sheet identifies a reading by time **and** Gesamt value
  when merging.
- The hour that does not exist in spring is simply absent and is not reported as a gap.
- The reading of an interval is the **first reading at or after the interval start**
  (UTC grid); its own time is shown, so `08:00:09` is normal. The interval must divide a
  day (`15min`, `30min`, `1h`, `2h`, `6h`, ...).

## Usage

Credentials come from the environment (the file of the mail report works:
`~/.config/three-phase-meter-mail.env` with `METER_DB_HOST/USER/PASSWORD/NAME` and
`METER_DEVICE_ID`); a read-only user is enough.

```bash
. ~/.config/three-phase-meter-mail.env

# once: the complete history into a new workbook in the current directory
python3 scripts/meter_reading2consumption.py --from-database --add-gaps --output /path/to/workbooks

# nightly: add the newest readings to that workbook, in place (the file name's _to_<date>
# changes after every merge, hence the ls)
XLSX=$(ls -t /path/to/workbooks/*_from_*.xlsx | head -1)
python3 scripts/meter_reading2consumption.py --from-database --append-to "$XLSX" --add-gaps
```

Options: `--annual-reading-date 10-31` adds the table **Zählerstand zum Stichtag** (the reading
on that day of every year and the consumption since the year before, same rule as the mail
report) below the `Plausibilitätstest` row, after two empty rows; the default is
`$REPORT_ANNUAL_READING_DATE`. It also works for the SMGW workbook (`--annual-reading-date 03-31`,
Gesamt only). `--start-date 2025-08-01` ignores earlier readings. `--resolution 15min` for a finer sheet, `--meter` to name the meter yourself
instead of decoding it, `--db-host/--db-port` for a non-default server (for example an
SSH tunnel). Only Excel output is available in this mode.

The monthly `Verbrauch` values equal the rollup tables of the database within a few
hundredths of a kWh: the workbook chains month boundaries by interpolation, the rollup
uses the last reading of the month.

See `crontab.example` for the nightly job.
