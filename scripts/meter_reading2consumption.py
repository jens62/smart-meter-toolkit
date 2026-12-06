#!/usr/bin/env python3

import os
import sys
import re
import glob
import io
import bisect
import subprocess
import tempfile
import logging
import pandas as pd
import argparse
from datetime import datetime, date, timedelta
import pytz
import json
import xml.etree.ElementTree as ET
from xml.dom import minidom
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, PatternFill, Font, Border, Side
from openpyxl.utils import get_column_letter, column_index_from_string

NUMBER_FORMAT = '#,##0.0000;[Red]-#,##0.0000'

# A dataframe normally has one register column, '_value' (the SMGW case: the
# sheets keep the layout they have always had). A database source with a
# two-tariff meter adds '_value_ht' and '_value_nt': every month sheet then
# gets one reading column per register and the Verbrauch sheet one block of
# columns per register.
REGISTER_COLS = ('_value', '_value_ht', '_value_nt')
REGISTER_LABELS = ('Gesamt', 'HT', 'NT')


def value_columns(df):
    """The register columns present in df, in sheet order."""
    return [c for c in REGISTER_COLS if c in df.columns]


def register_labels(n):
    return [None] if n == 1 else list(REGISTER_LABELS[:n])


def sheet_value_letters(n):
    """Column letters of the register columns in a month sheet (B, C, D)."""
    return [get_column_letter(2 + k) for k in range(n)]


def verbrauch_columns(n):
    """Per register, the Verbrauch sheet letters (verbrauch, letzter wert, erster wert
    Folgemonat, grenzwert). The first register keeps the classic B/D/F/G; the
    time columns C and E are shared by all registers."""
    cols = [('B', 'D', 'F', 'G')]
    nxt = 8
    for _ in range(1, n):
        cols.append(tuple(get_column_letter(nxt + i) for i in range(4)))
        nxt += 4
    return cols


def default_gaps_start_col(n):
    """First free Verbrauch column (after a blank one) for the Luecken block."""
    return 'I' if n == 1 else get_column_letter(8 + 4 * (n - 1) + 1)


def month_headers(unit, n):
    if n == 1:
        return ["Zeit der Messung", f"Zählerstand [{unit}]", "Zähleridentifikation"]
    return (["Zeit der Messung"] + [f"Zählerstand {lab} [{unit}]" for lab in register_labels(n)]
            + ["Zähleridentifikation"])


def verbrauch_headers(unit, n):
    if n == 1:
        return [
            "Monat",
            f"Verbrauch [{unit}]",
            "Letzte Messung [Zeit]",
            f"Letzte Messung [{unit}]",
            "Erste Messung Folgemonat [Zeit]",
            f"Erste Messung Folgemonat [{unit}]",
            f"Grenzwert Monatsende [{unit}]",
        ]
    labels = register_labels(n)
    first = labels[0]
    headers = [
        "Monat",
        f"Verbrauch {first} [{unit}]",
        "Letzte Messung [Zeit]",
        f"Letzte Messung {first} [{unit}]",
        "Erste Messung Folgemonat [Zeit]",
        f"Erste Messung Folgemonat {first} [{unit}]",
        f"Grenzwert Monatsende {first} [{unit}]",
    ]
    for lab in labels[1:]:
        headers += [
            f"Verbrauch {lab} [{unit}]",
            f"Letzte Messung {lab} [{unit}]",
            f"Erste Messung Folgemonat {lab} [{unit}]",
            f"Grenzwert Monatsende {lab} [{unit}]",
        ]
    return headers

NORMALIZE_AWK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "normalize_meter_csv.awk")

def setup_logging(log_level=logging.INFO):
    """Configure logging with custom formatter and specified log level."""
    logger = logging.getLogger()
    logger.setLevel(log_level)
    
    ch = logging.StreamHandler()
    ch.setLevel(log_level)
    
    formatter = logging.Formatter(
        '%(asctime)-15s %(name)-8s %(lineno)d %(levelname)s: %(message)s'
    )
    ch.setFormatter(formatter)
    
    if not logger.handlers:
        logger.addHandler(ch)
    
    return logger

# Extract part between dots and format it, if length is 14 chars, according to DIN 43863-5
# see https://netze.estw.de/erlangenGips/Erlangen/__attic__20210120_155237__estw1.de/Kopfnavigation/Netze/Messwesen/Messwesen/Herstelleruebergreifende-Identifikationsnummer-fuer-Messeinrichtungen.pdf
# Zeichen 1: Spartenkennung
# Zeichen 2-4: Herstellerkennzeichnung
# Zeichen 5-6: Fabrikationsblock
# Zeichen 7-14: Fabrikationsnummer
#
# Kennung;Sparte;Erläuterung
# 0;–;Die 0 ist wegen unterschiedlicher Darstellung und Verwendung in den Geräteverwaltungssystemen nicht zu verwenden.
# 1;Elektrizität;     
# 2;–;  
# 3;–;   
# 4;Heizkosten;  
# 5;Kälte;   
# 6;Wärme;   
# 7;Gas; 
# 8;Wasser, kalt;Temperatur Medium < 30 °C  
# 9;Wasser, heiß;Temperatur Medium 30 °C … 90 °C und 90 °C  
# A;–    ;
# B;–    ;
# C;–    ;
# D;–    ;
# E;    Kommunikation;Kommunikationsgeräte wie z. B. Datensammler stellen eine eigene Sparte dar und sind daher mit einer eigenen Kennung zu versehen.  
# F;    Bisher nicht spezifizierte Sparten;Um eine Konvertierung der Sparten nach OBIS zu anderen Kodierungen zu ermöglichen, wird der Buchstabe F als „Jokerzeichen“ für hier nicht weiter aufgeführte Sparten verwendet.
def format_measurement(x):
    parts = x.split(".")
    if len(parts) > 1 and len(parts[1]) == 14:
        return re.sub(r'^(.{1})(.{3})(.{2})(.{4})(.{4})$', 
                     r'\1 \2\3 \4 \5', 
                     parts[1]).upper()
    return x.rsplit(".", 1)[0]

def convert_to_timezone(df, timezone, logger=None):
    """Convert dataframe timestamps to specified timezone."""
    if not isinstance(timezone, str):
        raise ValueError(f"Timezone must be string (e.g. 'Europe/Berlin'), got {type(timezone)}")
    
    if logger and logger.level <= logging.DEBUG:
        logger.debug(f"Converting timestamps to timezone: {timezone}")
    
    # Ensure timestamps are timezone-aware (UTC)
    if df["_time"].dt.tz is None:
        df["_time"] = df["_time"].dt.tz_localize('UTC')
    
    # Convert to target timezone
    tz = pytz.timezone(timezone)
    df["_time"] = df["_time"].dt.tz_convert(tz)
    return df

def process_dataframe(df, keep_every, timezone, divisor, logger=None):
    """Apply common processing steps to a dataframe."""
    try:
        # 0. Normalize timestamps by removing fractions of seconds while preserving timezone
        if pd.api.types.is_datetime64_any_dtype(df['_time']):
            # For already parsed timestamps
            if df['_time'].dt.tz is None:
                # If no timezone, assume UTC
                df['_time'] = pd.to_datetime(df['_time']).dt.tz_localize('UTC').dt.floor('s')
            else:
                # If timezone exists, keep it
                df['_time'] = df['_time'].dt.floor('s')
        else:
            # For string timestamps, parse while preserving timezone info
            df['_time'] = pd.to_datetime(
                df['_time'].str.replace(r'(\.\d+)(?=[Z+-])', '', regex=True),  # Remove fractions before timezone
                utc=True  # Parse timezone-aware
            ).dt.floor('s')

        # 0.5 Apply downsampling if requested
        if keep_every != 1:
            if logger:
                logger.info(f"Downsampling data (keeping every {keep_every if keep_every > 0 else 'first/last per month'})")
            df = downsample_data(df, keep_every, timezone, logger)

        # 1. Format measurement column
        df['_measurement'] = df['_measurement'].apply(format_measurement)

        # 2. Sort by _time in descending order (youngest first)
        df = df.sort_values('_time', ascending=False)

        # 3. Remove duplicate rows (keeping the first occurrence - which will be the youngest due to sorting)
        df = df.drop_duplicates()

        # 4. Apply divisor if needed
        if divisor != 1:
            df['_value'] = df['_value'] / divisor

        # Ensure required columns exist and in correct order
        if not all(col in df.columns for col in ['_time', '_value', '_measurement']):
            raise ValueError("Missing required columns in input data")
    
        return df[['_time', '_value', '_measurement']]
    
    except Exception as e:
        if logger:
            logger.error(f"Error processing dataframe: {str(e)}")
        raise    

def load_from_stdin(time_col, value_col, measurement_col, delimiter, keep_every, timezone, divisor, logger=None):
    """Load and process data from stdin."""
    if logger:
        logger.info("Reading data from stdin...")
    
    try:
        df = pd.read_csv(sys.stdin, parse_dates=[time_col], delimiter=delimiter)
        df = df.rename(columns={
            time_col: '_time',
            value_col: '_value',
            measurement_col: '_measurement'
        })
        
        return process_dataframe(df, keep_every, timezone, divisor, logger)
    
    except Exception as e:
        if logger:
            logger.error(f"Error reading from stdin: {str(e)}")
        raise

def downsample_data(df, keep_every_n, timezone, logger=None):
    """
    Downsample data while preserving:
    - Original timestamps
    - Always keeps newest/oldest per timezone-based year-month
    - Maintains measurement boundaries
    """
    if keep_every_n <= 1:
        return df

    try:
        # Create timezone-aware copy just for grouping
        df_group = df.copy()
        df_group = convert_to_timezone(df_group, timezone, logger)
        df_group['_year_month'] = df_group['_time'].dt.strftime('%Y-%m')
        
        # Track indices to keep from original df
        keep_indices = set()
        
        for (year_month, measurement), group_indices in df_group.groupby(
            ['_year_month', '_measurement']).groups.items():
            
            group_size = len(group_indices)
            
            # Always keep newest and oldest
            keep_indices.add(group_indices[0])  # Newest (after sort)
            keep_indices.add(group_indices[-1]) # Oldest
            
            # Add sampled points between them
            if group_size > 2 and keep_every_n > 1:
                keep_indices.update(group_indices[1:-1:keep_every_n])
        
        # Return filtered original dataframe (with original timestamps)
        return df.iloc[sorted(keep_indices)].copy()
    
    except Exception as e:
        if logger:
            logger.error(f"Downsampling failed: {str(e)}")
        raise

def load_and_process_data(input_path, file_pattern, timezone, column_mapping, keep_every, divisor, logger=None, delimiter=','):
    """Load and process data from file(s)."""
    if logger:
        logger.info(f"Processing data with timezone: {timezone}")
    
    if os.path.isfile(input_path):
        df = pd.read_csv(input_path, parse_dates=[column_mapping['_time']], delimiter=delimiter)
    else:
        data_frames = []
        pattern = re.compile(file_pattern)
        
        for file in os.listdir(input_path):
            if pattern.search(file):
                try:
                    df = pd.read_csv(os.path.join(input_path, file), 
                                   parse_dates=[column_mapping['_time']], 
                                   delimiter=delimiter)
                    data_frames.append(df)
                except Exception as e:
                    if logger:
                        logger.error(f"Error processing file {file}: {str(e)}")
                    continue
        
        if not data_frames:
            raise ValueError(f"No files matching pattern '{file_pattern}' found")
        df = pd.concat(data_frames, ignore_index=True)
    
    # Rename columns
    df = df.rename(columns={v: k for k, v in column_mapping.items()})
    
    try:
        df = process_dataframe(df, keep_every, timezone, divisor, logger)
        df = convert_to_timezone(df, timezone, logger)
        df['_time'] = df['_time'].dt.tz_localize(None)  # Remove tz for processing
        return df
    except Exception as e:
        if logger:
            logger.error(f"Error processing data: {str(e)}")
        raise

def apply_german_number_format(ws, value_col_idx):
    """Apply German number formatting to value column"""
    german_number_format = '#,##0.0000;[Red]-#,##0.0000'
    for row in ws.iter_rows(min_row=2, min_col=value_col_idx, max_col=value_col_idx):
        for cell in row:
            if isinstance(cell.value, (int, float)):
                # cell.value = round(cell.value, 4)  # Ensure 4 decimal places
                cell.number_format = german_number_format

def apply_zebra_formatting(ws, header_style):
    """Apply zebra striping with borders to all cells"""
    light_fill = PatternFill(start_color="F2F2F2", end_color="F2F2F2", fill_type="solid")
    white_fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
    
    for row in ws.iter_rows():
        for cell in row:
            # Header row
            if cell.row == 1:
                for attr, value in header_style.items():
                    setattr(cell, attr, value)
            # Data rows
            else:
                fill = light_fill if cell.row % 2 == 0 else white_fill
                cell.fill = fill
                cell.border = header_style['border']

def set_dynamic_column_widths(ws, df, is_consumption=False):
    """Set optimized column widths including header text"""
    if is_consumption:
        # Verbrauch sheet columns
        header_lengths = {
            col: len(ws[f'{col}1'].value)
            for col in ('A', 'B', 'C', 'D', 'E', 'F', 'G')
        }
        content_lengths = {
            'A': max(len(str(v.value)) for v in ws['A']),
            'B': max(len(f"{v.value:,.4f}") if isinstance(v.value, (int, float)) else len(str(v.value))
                   for v in ws['B'])
        }

        # Use whichever is longer - header or content
        ws.column_dimensions['A'].width = min(max(header_lengths['A'], content_lengths['A']) + 2, 15)
        ws.column_dimensions['B'].width = min(max(header_lengths['B'], content_lengths['B']) + 2, 20)

        # C-G hold formulas; their computed values aren't known until Excel opens
        # the file, so size them from the header text plus headroom for the
        # eventual date/time or number display.
        for col, min_width in (('C', 20), ('D', 15), ('E', 20), ('F', 15), ('G', 15)):
            ws.column_dimensions[col].width = min(max(header_lengths[col], min_width) + 2, 35)
        for letters in verbrauch_columns(len(value_columns(df)))[1:]:
            for col in letters:
                ws.column_dimensions[col].width = min(max(len(ws[f'{col}1'].value), 15) + 2, 35)

    else:
        # Monthly sheet columns
        vcols = value_columns(df)
        headers = month_headers("kWh", len(vcols))
        meas_letter = get_column_letter(2 + len(vcols))

        # Apply widths with header consideration
        content_a = max(len(row[df.columns.get_loc('_time')].strftime("%d.%m.%Y %H:%M:%S")) for row in df.itertuples(index=False))
        ws.column_dimensions['A'].width = min(max(len(headers[0]), content_a) + 2, 22)
        for letter, header, col in zip(sheet_value_letters(len(vcols)), headers[1:-1], vcols):
            content = max(len(f"{v:,.4f}") if isinstance(v, (int, float)) else len(str(v))
                          for v in df[col])
            ws.column_dimensions[letter].width = min(max(len(header), content) + 2, 20)
        content_m = max(len(str(v)) for v in df["_measurement"])
        ws.column_dimensions[meas_letter].width = min(max(len(headers[-1]), content_m) + 2, 35)

def build_header_style():
    """Style dict shared by the initial-generation and append code paths."""
    return {
        'font': Font(bold=True, color="FFFFFF"),
        'fill': PatternFill(start_color="4F81BD", end_color="4F81BD", fill_type="solid"),
        'border': Border(
            left=Side(style='thin'),
            right=Side(style='thin'),
            top=Side(style='thin'),
            bottom=Side(style='thin'),
        ),
    }


def build_month_sheet(wb, ws_consumption, year_month, month_df, unit, header_style, row_num=None):
    """Create one monthly sheet and write its Verbrauch summary row.

    Shared by generate_excel_output() (full regeneration) and
    append_to_workbook() (adding newer months to an existing workbook), so
    the sheet layout and the Verbrauch formulas stay identical either way.

    row_num, if given, is the exact Verbrauch row to write into (used by
    append_to_workbook() when inserting ahead of hand-added rows below the
    last month, e.g. a "Summe" total row). Defaults to appending at the end.
    """
    number_format = NUMBER_FORMAT
    datetime_format = 'dd.mm.yyyy hh:mm:ss'

    # Create worksheet with German headers
    vcols = value_columns(month_df)
    n_reg = len(vcols)
    ws = wb.create_sheet(title=year_month)
    ws.append(month_headers(unit, n_reg))

    # Get column indices once
    time_idx = month_df.columns.get_loc('_time')
    value_idxs = [month_df.columns.get_loc(c) for c in vcols]
    meas_idx = month_df.columns.get_loc('_measurement')

    # Add data rows using column indices
    for row in month_df.itertuples(index=False):
        ws.append([
            row[time_idx].strftime("%d.%m.%Y %H:%M:%S"),
            *[row[i] for i in value_idxs],
            row[meas_idx]
        ])

    # Apply German number formatting
    for k in range(n_reg):
        apply_german_number_format(ws, value_col_idx=2 + k)

    # Apply zebra formatting with borders
    apply_zebra_formatting(ws, header_style)

    # Set dynamic column widths
    set_dynamic_column_widths(ws, month_df)

    # Add consumption row. Rather than a naive MAX-MIN per month (which
    # drops the reading interval between two months' sheets, and would
    # be wrong anyway if the meter's value isn't strictly monotonic,
    # e.g. with feed-in/production), this chains each month's boundary
    # value to the next: the value is looked up at the exact moment of
    # the month boundary, linearly interpolated between this month's
    # last reading and next month's first reading if they don't land
    # exactly on the boundary. process_dataframe() sorts newest-first,
    # so a month's own latest reading is its first data row (row 2)
    # and its own oldest reading is its last data row.
    if row_num is None:
        row_num = ws_consumption.max_row + 1
    next_row = row_num + 1

    # NOTE: openpyxl writes formula text straight into the workbook's
    # XML, which always uses the canonical English function names and
    # comma argument separators, regardless of the user's Excel
    # locale. Excel translates this to the display locale (e.g.
    # WENN/ISTLEER + semicolons in German Excel) automatically when
    # the file is opened - writing localized names/separators here
    # instead produces a file Excel flags as corrupted.
    letzte_zeit = (
        f"""=DATEVALUE(INDIRECT("'"&A{row_num}&"'!A2"))"""
        f"""+TIMEVALUE(INDIRECT("'"&A{row_num}&"'!A2"))"""
    )
    erste_zeit_folgemonat = (
        f"""=IF(ISBLANK(A{next_row}),"","""
        f"""DATEVALUE(INDEX(INDIRECT("'"&A{next_row}&"'!A:A"),COUNTA(INDIRECT("'"&A{next_row}&"'!A:A"))))"""
        f"""+TIMEVALUE(INDEX(INDIRECT("'"&A{next_row}&"'!A:A"),COUNTA(INDIRECT("'"&A{next_row}&"'!A:A")))))"""
    )

    # One block of formulas per register. The time columns (C, E) are shared;
    # a single-register workbook is exactly the classic A-G layout.
    cells = {'A': year_month, 'C': letzte_zeit, 'E': erste_zeit_folgemonat}
    for sheet_col, (v, l, e, g) in zip(sheet_value_letters(n_reg), verbrauch_columns(n_reg)):
        letzter_wert = f"""=INDIRECT("'"&A{row_num}&"'!{sheet_col}2")"""
        erster_wert_folgemonat = (
            f"""=IF(ISBLANK(A{next_row}),"","""
            f"""INDEX(INDIRECT("'"&A{next_row}&"'!{sheet_col}:{sheet_col}"),COUNTA(INDIRECT("'"&A{next_row}&"'!A:A"))))"""
        )
        grenzwert = (
            f"""=IF(ISBLANK(A{next_row}),{l}{row_num},"""
            f"""{l}{row_num}+({e}{row_num}-{l}{row_num})*"""
            f"""(DATE(VALUE(LEFT(A{next_row},4)),VALUE(RIGHT(A{next_row},2)),1)-C{row_num})"""
            f"""/(E{row_num}-C{row_num}))"""
        )
        if row_num == 2:
            # Oldest month has no predecessor: use its own earliest reading.
            verbrauch = (
                f"""={g}{row_num}-INDEX(INDIRECT("'"&A{row_num}&"'!{sheet_col}:{sheet_col}"),"""
                f"""COUNTA(INDIRECT("'"&A{row_num}&"'!A:A")))"""
            )
        else:
            verbrauch = f"={g}{row_num}-{g}{row_num - 1}"
        cells.update({v: verbrauch, l: letzter_wert, e: erster_wert_folgemonat, g: grenzwert})

    for letter, value in cells.items():
        ws_consumption.cell(row=row_num, column=column_index_from_string(letter), value=value)

    # Apply number formats to the newly added row's formula cells
    # (openpyxl doesn't evaluate formulas, so this can't rely on the
    # isinstance-based apply_german_number_format() helper)
    for letter in cells:
        if letter == 'A':
            continue
        fmt = datetime_format if letter in ('C', 'E') else number_format
        ws_consumption.cell(row=row_num, column=column_index_from_string(letter)).number_format = fmt


PLAUSIBILITAETSTEST_LABEL = "Plausibilitätstest: jüngster Wert - ältester Wert"


def add_summe_and_plausibility_rows(ws_consumption, last_month_row, header_style, n_registers=1):
    """Append the fixed trailing block below the last month row: a blank
    spacer row, a "Summe" total, and a "Plausibilitaetstest" cross-check.

    The blank row is what keeps the last month's own ISBLANK(A{next_row})
    "is there a next month" check working unchanged - it lands on the blank
    row, not on "Summe", so no ISBLANK/ISREF rewrite is needed there.

    The Plausibilitaetstest formula (newest overall reading minus oldest
    overall reading) is a pure telescoping-sum identity: it must always
    equal Summe exactly if the per-month boundary-chaining formulas
    (generate_excel_output()'s "Verbrauch" column) are correct, making it a
    built-in regression check on those formulas rather than a data check.
    """
    summe_row = last_month_row + 2
    plausi_row = summe_row + 1

    ws_consumption.cell(row=summe_row, column=1, value="Summe")
    ws_consumption.cell(row=plausi_row, column=1, value=PLAUSIBILITAETSTEST_LABEL)
    for sheet_col, (v, _l, _e, _g) in zip(sheet_value_letters(n_registers), verbrauch_columns(n_registers)):
        vcol = column_index_from_string(v)
        ws_consumption.cell(row=summe_row, column=vcol, value=f"=SUM({v}2:{v}{last_month_row})")
        ws_consumption.cell(row=plausi_row, column=vcol, value=(
            f"""=INDIRECT("'"&A{last_month_row}&"'!{sheet_col}2")-"""
            f"""INDEX(INDIRECT("'"&A2&"'!{sheet_col}:{sheet_col}"),COUNTA(INDIRECT("'"&A2&"'!A:A")))"""
        ))
        ws_consumption.cell(row=summe_row, column=vcol).number_format = NUMBER_FORMAT
        ws_consumption.cell(row=plausi_row, column=vcol).number_format = NUMBER_FORMAT
    summe_cols = [1] + [column_index_from_string(v) for v, *_ in verbrauch_columns(n_registers)]
    for col in summe_cols:
        cell = ws_consumption.cell(row=summe_row, column=col)
        for attr, value in header_style.items():
            setattr(cell, attr, value)


STICHTAG_TITLE = "Zählerstand zum Stichtag"


def parse_annual_reading_date(value):
    """'10-31' -> (10, 31) (the day of the year the energy provider's reading is due)."""
    try:
        parsed = datetime.strptime("2000-" + value, "%Y-%m-%d")   # 2000 is a leap year
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected MM-DD (e.g. 10-31), got {value!r}")
    return parsed.month, parsed.day


def stichtag_entries(rows, month, day, today):
    """Meter reading as of the same date every year, newest year first.

    rows: ascending (datetime, total, ht, nt) readings in local time; ht/nt may be None. The
    reading of a date is the last one on or before that date (the last of the day; if the date has
    no reading, e.g. after an outage, the last earlier one - `fallback` is then True and its real
    time is kept). Dates that have not ended yet and years before the first reading are left out.
    Same rule as annual_reading_rows() in presentation/email. `d_*` is the consumption since the
    previous year's date, None for the oldest.
    """
    result = []
    if not rows:
        return result
    times = [r[0] for r in rows]
    for year in range(times[0].year, today.year + 1):
        try:
            nominal = date(year, month, day)
        except ValueError:                       # 29 Feb in a non-leap year
            nominal = None
        cutoff = nominal if nominal else date(year, 3, 1) - timedelta(days=1)
        if cutoff >= today:
            continue
        end = datetime(cutoff.year, cutoff.month, cutoff.day) + timedelta(days=1)
        idx = bisect.bisect_left(times, end) - 1
        if idx < 0:
            continue
        time_, total, ht, nt = rows[idx]
        result.append({"year": year, "nominal": nominal, "time": time_, "total": total, "ht": ht, "nt": nt,
                       "fallback": nominal is None or time_.date() != nominal})
    result.sort(key=lambda r: r["year"])
    for prev, cur in zip([None] + result, result):
        for key in ("total", "ht", "nt"):
            cur["d_" + key] = (None if prev is None or cur[key] is None or prev[key] is None
                               else cur[key] - prev[key])
    result.reverse()
    return result


def clear_stichtag_block(ws_consumption):
    """Remove a Stichtag table written by write_stichtag_block() (A-G, from its title row down)."""
    start = None
    for r in range(1, ws_consumption.max_row + 1):
        if str(ws_consumption.cell(row=r, column=1).value or "").startswith(STICHTAG_TITLE):
            start = r
            break
    if start is None:
        return
    last = ws_consumption.max_row
    for merged_range in list(ws_consumption.merged_cells.ranges):
        if merged_range.min_row >= start and merged_range.max_col <= 7:
            ws_consumption.unmerge_cells(str(merged_range))
    for r in range(start, last + 1):
        for c in range(1, 8):
            ws_consumption._cells.pop((r, c), None)


def write_stichtag_block(ws_consumption, entries, month, day, n_registers, header_style):
    """Write the 'Zählerstand zum Stichtag' table below the Plausibilitätstest row, after two
    empty rows. Static values (no formulas): it is rewritten on every run."""
    if not entries:
        return
    plausi_row = None
    for r in range(2, ws_consumption.max_row + 1):
        if ws_consumption.cell(row=r, column=1).value == PLAUSIBILITAETSTEST_LABEL:
            plausi_row = r
    if plausi_row is None:
        return
    title_row = plausi_row + 3
    n = n_registers
    labels = ["Gesamt (1.8.0)", "HT (1.8.1)", "NT (1.8.2)"][:n] if n > 1 else ["Gesamt (1.8.0)"]
    fmt = '#,##0.000;[Red]-#,##0.000'
    border = header_style['border']

    def style_header(cell):
        for attr, value in header_style.items():
            setattr(cell, attr, value)
        cell.alignment = Alignment(horizontal="center", vertical="center")

    ws_consumption.cell(row=title_row, column=1, value=f"{STICHTAG_TITLE} {day:02d}.{month:02d}.").font = Font(bold=True)
    r1, r2 = title_row + 1, title_row + 2
    ws_consumption.cell(row=r1, column=1, value="Stichtag")
    ws_consumption.merge_cells(start_row=r1, start_column=1, end_row=r2, end_column=1)
    ws_consumption.cell(row=r1, column=2, value="Stand")
    ws_consumption.cell(row=r1, column=2 + n, value="Verbrauch in Periode")
    if n > 1:
        ws_consumption.merge_cells(start_row=r1, start_column=2, end_row=r1, end_column=1 + n)
        ws_consumption.merge_cells(start_row=r1, start_column=2 + n, end_row=r1, end_column=1 + 2 * n)
    for k, label in enumerate(labels):
        ws_consumption.cell(row=r2, column=2 + k, value=label)
        ws_consumption.cell(row=r2, column=2 + n + k, value=label)
    for r in (r1, r2):
        for c in range(1, 2 + 2 * n):
            style_header(ws_consumption.cell(row=r, column=c))

    notes = []
    row = r2
    for e in entries:
        row += 1
        label = e["nominal"].strftime("%d.%m.%Y") if e["nominal"] else f"{day:02d}.{month:02d}.{e['year']}"
        if e["fallback"]:
            notes.append(f"* {label}: keine Ablesung an diesem Tag, letzte Ablesung davor am "
                         f"{e['time'].strftime('%d.%m.%Y %H:%M')}.")
            label += " *"
        ws_consumption.cell(row=row, column=1, value=label)
        keys = ["total", "ht", "nt"][:n]
        for k, key in enumerate(keys):
            ws_consumption.cell(row=row, column=2 + k, value=e[key]).number_format = fmt
            ws_consumption.cell(row=row, column=2 + n + k, value=e["d_" + key]).number_format = fmt
        for c in range(1, 2 + 2 * n):
            cell = ws_consumption.cell(row=row, column=c)
            cell.border = border
            if c > 1:
                cell.alignment = Alignment(horizontal="right")
    for note in notes:
        row += 1
        ws_consumption.cell(row=row, column=1, value=note)


def readings_for_stichtag(df):
    """Ascending (datetime, total, ht, nt) rows from a workbook dataframe."""
    cols = value_columns(df)
    d = df.sort_values('_time')
    rows = []
    for t, *vals in d[['_time', *cols]].itertuples(index=False):
        rows.append((t, vals[0], vals[1] if len(vals) > 1 else None, vals[2] if len(vals) > 2 else None))
    return rows


def add_gaps_block(ws_consumption, gaps, start_col='I', logger=None, title="Lücken (keine Daten vom SMGW)"):
    """Write a "Luecken" Start/Ende/Dauer block into the Verbrauch sheet.

    Folds generate_excel/add_gaps_to_verbrauch.py's layout directly into
    the main generation path (its detection logic is find_gaps(), already
    shared with append_to_workbook() rather than duplicated) instead of it
    being a separate post-processing script/step.
    """
    if not gaps:
        if logger:
            logger.info("No gaps found - Luecken block left empty")
        return

    # find_gaps() walks its input newest-first, so its output comes out
    # newest-gap-first too - re-sort oldest-first (ascending by start) for
    # display, matching add_gaps_to_verbrauch.py's original ordering.
    gaps = sorted(gaps, key=lambda g: g[0])

    start_idx = column_index_from_string(start_col)
    end_idx = start_idx + 1
    duration_idx = start_idx + 2
    start_letter = start_col
    end_letter = get_column_letter(end_idx)
    duration_letter = get_column_letter(duration_idx)

    header_font = Font(bold=True, color="FFFFFFFF")
    header_fill = PatternFill(start_color="FF4F81BD", end_color="FF4F81BD", fill_type="solid")
    thin_border = Border(
        left=Side(style="thin"), right=Side(style="thin"),
        top=Side(style="thin"), bottom=Side(style="thin"),
    )
    light_fill = PatternFill(start_color="FFF0F0F0", end_color="FFF0F0F0", fill_type="solid")
    dark_fill = PatternFill(start_color="FFD3D3D3", end_color="FFD3D3D3", fill_type="solid")
    center = Alignment(horizontal="center")
    date_fmt = "dd.mm.yyyy hh:mm:ss"
    duration_fmt = "d hh:mm:ss"

    ws_consumption.merge_cells(f"{start_letter}1:{duration_letter}1")
    ws_consumption[f"{start_letter}1"] = title
    for addr in (f"{start_letter}1", f"{end_letter}1", f"{duration_letter}1"):
        ws_consumption[addr].font = header_font
        ws_consumption[addr].fill = header_fill
        ws_consumption[addr].alignment = center

    ws_consumption.cell(row=2, column=start_idx, value="Start")
    ws_consumption.cell(row=2, column=end_idx, value="Ende")
    ws_consumption.cell(row=2, column=duration_idx, value="Dauer")
    for col in (start_idx, end_idx, duration_idx):
        cell = ws_consumption.cell(row=2, column=col)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = thin_border
        cell.alignment = center

    for i, (gap_start, gap_end, _duration) in enumerate(gaps, start=2):
        row = i + 1
        fill = light_fill if i % 2 == 0 else dark_fill
        ws_consumption.cell(row=row, column=start_idx, value=gap_start)
        ws_consumption.cell(row=row, column=end_idx, value=gap_end)
        ws_consumption.cell(row=row, column=duration_idx, value=f"={end_letter}{row}-{start_letter}{row}")
        for col in (start_idx, end_idx):
            cell = ws_consumption.cell(row=row, column=col)
            cell.number_format = date_fmt
            cell.border = thin_border
            cell.alignment = center
            cell.fill = fill
        duration_cell = ws_consumption.cell(row=row, column=duration_idx)
        duration_cell.number_format = duration_fmt
        duration_cell.border = thin_border
        duration_cell.alignment = center
        duration_cell.fill = fill

    ws_consumption.column_dimensions[start_letter].width = 19
    ws_consumption.column_dimensions[end_letter].width = 19
    ws_consumption.column_dimensions[duration_letter].width = 14

    if logger:
        logger.info(f"Added {len(gaps)} gap(s) to the Luecken block")


def generate_excel_output(df, output_dir, measurement_name, unit, timezone, logger=None, add_gaps=False,
                          gap_threshold=None, gap_title=None, stichtag=None):
    """Generate Excel output with professional German formatting.

    stichtag: optional ((month, day), entries) - adds the "Zählerstand zum Stichtag" table below
    the Plausibilitätstest row (entries from stichtag_entries()).
    """
    try:
        if logger:
            logger.info("Generating Excel output...")

        time_range = f"from_{df['_time'].min().strftime('%Y-%m-%d_%H-%M-%S')}_to_{df['_time'].max().strftime('%Y-%m-%d_%H-%M-%S')}"
        output_filename = f"{measurement_name}_{time_range}.xlsx"

        # df['_time'] is already naive Europe/Berlin local time at this point
        df_excel = df.copy()

        wb = Workbook()
        wb.remove(wb.active)

        header_style = build_header_style()

        # ===== VERBRAUCH SHEET =====
        ws_consumption = wb.create_sheet(title="Verbrauch")
        n_reg = len(value_columns(df))
        ws_consumption.append(verbrauch_headers(unit, n_reg))

        # Apply header style
        for cell in ws_consumption[1]:
            for attr, value in header_style.items():
                setattr(cell, attr, value)

        # ===== MONTHLY SHEETS =====
        df_excel["_year_month"] = df_excel["_time"].dt.strftime("%Y_%m")
        for year_month, month_df in df_excel.groupby("_year_month"):
            build_month_sheet(wb, ws_consumption, year_month, month_df, unit, header_style)

        # ===== FINALIZE VERBRAUCH SHEET =====
        # Runs before the Summe/Plausibilitaetstest/Luecken blocks below,
        # since apply_zebra_formatting() blanket-restripes every row/column
        # already in the sheet's used range - adding those blocks first
        # would just get their own custom colors immediately overwritten.
        apply_zebra_formatting(ws_consumption, header_style)
        set_dynamic_column_widths(ws_consumption, df_excel, is_consumption=True)

        # ===== SUMME / PLAUSIBILITAETSTEST =====
        last_month_row = ws_consumption.max_row
        add_summe_and_plausibility_rows(ws_consumption, last_month_row, header_style, n_registers=n_reg)

        # ===== LUECKEN (optional) =====
        if add_gaps:
            gap_kwargs = {} if gap_title is None else {"title": gap_title}
            gaps = find_gaps(
                sorted(df_excel['_time'].tolist(), reverse=True),
                threshold=GAP_THRESHOLD if gap_threshold is None else gap_threshold,
                timezone=timezone,
            )
            add_gaps_block(ws_consumption, gaps, start_col=default_gaps_start_col(n_reg), logger=logger,
                           **gap_kwargs)

        # ===== STICHTAG (optional) =====
        if stichtag is not None:
            (st_month, st_day), st_entries = stichtag
            write_stichtag_block(ws_consumption, st_entries, st_month, st_day, n_reg, header_style)

        # Save workbook
        wb.save(os.path.join(output_dir, output_filename))
        return output_filename

    except Exception as e:
        if logger:
            logger.error(f"Error generating Excel output: {str(e)}")
        raise

def generate_csv_output(df, measurement_name, unit, timezone, logger=None):
    """Generate CSV formatted output with period and consumption data."""
    try:
        if logger:
            logger.debug("Generating CSV output with period data")
        
        # df['_time'] is already naive Europe/Berlin local time at this point
        df_csv = df.copy()

        # Add year and month columns
        df_csv["year"] = df_csv["_time"].dt.strftime("%Y")
        df_csv["month"] = df_csv["_time"].dt.strftime("%m")
        
        # Calculate min and max values per period
        grouped = df_csv.groupby(["year", "month", "_measurement"])
        min_values = grouped["_value"].min().reset_index()
        max_values = grouped["_value"].max().reset_index()
        
        # Calculate consumption per period
        consumption = max_values.copy()
        consumption["period_consumption"] = max_values["_value"] - min_values["_value"]
        
        # Merge with original data
        result = pd.merge(df_csv, consumption[["year", "month", "_measurement", "period_consumption"]],
                         on=["year", "month", "_measurement"])
        
        # Rename columns for output
        result = result.rename(columns={
            "_time": "time",
            "_value": "reading",
            "_measurement": "meter_id"
        })
        
        # Add unit information
        result["reading_unit"] = unit
        result["consumption_unit"] = unit
        
        # Select and order columns
        output_columns = [
            "time", "reading", "reading_unit", 
            "meter_id", "year", "month", 
            "period_consumption", "consumption_unit"
        ]
        
        return result[output_columns].to_csv(index=False)
    except Exception as e:
        if logger:
            logger.error(f"Error generating CSV: {str(e)}")
        raise

def generate_json_output(df, measurement_name, unit, timezone, logger=None):
    """Generate JSON formatted output."""
    try:
        if logger:
            logger.debug("Generating JSON output")
        
        # df['_time'] is already naive Europe/Berlin local time at this point
        df_json = df.copy()

        output_data = {"consumption": []}
        
        # Group by year, month AND meter - mixing two meters' readings into
        # one max-minus-min would compute a meaningless number, since
        # they're different physical registers with unrelated absolute
        # values.
        df_json["_year"] = df_json["_time"].dt.strftime("%Y")
        df_json["_month"] = df_json["_time"].dt.strftime("%m")

        for (year, month, meter), month_df in df_json.groupby(["_year", "_month", "_measurement"]):
            max_val = month_df["_value"].max()
            min_val = month_df["_value"].min()
            consumption = max_val - min_val

            meter_values = []
            for _, row in month_df.iterrows():
                meter_values.append({
                    "time": row["_time"].isoformat(),
                    "reading": {
                        "value": round(row["_value"], 4),
                        "unit": unit
                    },
                    "meter_id": row["_measurement"]
                })

            output_data["consumption"].append({
                "year": year,
                "month": month,
                "meter_id": meter,
                "consumption_month": {
                    "value": round(consumption, 4),
                    "unit": unit
                },
                "meter_values": meter_values
            })
        
        return json.dumps(output_data, indent=2)
    except Exception as e:
        if logger:
            logger.error(f"Error generating JSON: {str(e)}")
        raise

def generate_xml_output(df, measurement_name, unit, timezone, logger=None):
    """Generate XML formatted output."""
    try:
        if logger:
            logger.debug("Generating XML output")
        
        # df['_time'] is already naive Europe/Berlin local time at this point
        df_xml = df.copy()

        # Create root element
        root = ET.Element("consumption_data")
        
        # Group by year, month AND meter - see generate_json_output()'s note
        # on why mixing meters into one max-minus-min would be meaningless.
        df_xml["_year"] = df_xml["_time"].dt.strftime("%Y")
        df_xml["_month"] = df_xml["_time"].dt.strftime("%m")

        for (year, month, meter), month_df in df_xml.groupby(["_year", "_month", "_measurement"]):
            max_val = month_df["_value"].max()
            min_val = month_df["_value"].min()
            consumption = max_val - min_val

            period = ET.SubElement(root, "period")
            ET.SubElement(period, "year").text = year
            ET.SubElement(period, "month").text = month
            ET.SubElement(period, "meter_id").text = meter

            consumption_month = ET.SubElement(period, "consumption_month")
            ET.SubElement(consumption_month, "value").text = str(round(consumption, 4))
            ET.SubElement(consumption_month, "unit").text = unit
            
            meter_values = ET.SubElement(period, "meter_values")
            for _, row in month_df.iterrows():
                item = ET.SubElement(meter_values, "item")
                ET.SubElement(item, "time").text = row["_time"].isoformat()
                
                reading = ET.SubElement(item, "reading")
                ET.SubElement(reading, "value").text = str(round(row["_value"], 4))
                ET.SubElement(reading, "unit").text = unit
                
                ET.SubElement(item, "meter_id").text = row["_measurement"]
        
        # Create pretty printed XML
        rough_string = ET.tostring(root, 'utf-8')
        reparsed = minidom.parseString(rough_string)
        return reparsed.toprettyxml(indent="  ")
    except Exception as e:
        if logger:
            logger.error(f"Error generating XML: {str(e)}")
        raise

def generate_output_files(df, output_dir, logger, measurement_name=None, unit="kWh", out_formats=None, timezone=None, add_gaps=False,
                          gap_threshold=None, gap_title=None, annual_reading_date=None, stichtag_rows=None, today=None):
    """Generate output files in specified formats - one full set per
    distinct meter found in df["_measurement"], not one combined set.

    A folder of raw exports can span more than one meter (e.g. a
    contract/meter swap over the years, or multiple contracts polled in
    parallel) - mixing their readings into one workbook/CSV/etc. would
    silently combine two different registers' values. Each meter's own
    rows instead get their own complete output, named from that meter's
    own id and its own date range within the data - reusing
    generate_excel_output() etc. completely unchanged, just called once
    per meter.
    """
    if out_formats is None:
        out_formats = ["excel"]

    if "none" in out_formats:
        return []

    if "_measurement" not in df.columns or df["_measurement"].empty:
        meters = [None]
    else:
        meters = sorted(df["_measurement"].unique())

    if len(meters) > 1:
        if measurement_name is not None:
            logger.warning(
                f"{len(meters)} distinct meters found in the input - ignoring the explicit "
                "measurement_name override and naming each meter's output from its own id"
            )
            measurement_name = None
        logger.info(f"Detected {len(meters)} distinct meter(s): {', '.join(meters)}")

    output_files = []
    for meter in meters:
        meter_df = df[df["_measurement"] == meter].copy() if meter is not None else df
        this_name = measurement_name
        if this_name is None:
            this_name = meter.replace(" ", "_") if meter else "unknown"

        if "excel" in out_formats:
            try:
                stichtag = None
                if annual_reading_date:
                    rows = stichtag_rows if stichtag_rows is not None else readings_for_stichtag(meter_df)
                    stichtag = (annual_reading_date,
                                stichtag_entries(rows, *annual_reading_date, today or date.today()))
                excel_file = generate_excel_output(meter_df, output_dir, this_name, unit, timezone, logger, add_gaps,
                                                   gap_threshold=gap_threshold, gap_title=gap_title,
                                                   stichtag=stichtag)
                output_files.append(excel_file)
                logger.info(f"Created Excel file: {excel_file}")
            except Exception as e:
                logger.error(f"Failed to generate Excel output for '{meter}': {str(e)}")

        if "json" in out_formats:
            try:
                json_file = generate_json_output_to_file(meter_df, output_dir, this_name, unit, timezone, logger)
                output_files.append(json_file)
                logger.info(f"Created JSON file: {json_file}")
            except Exception as e:
                logger.error(f"Failed to generate JSON output for '{meter}': {str(e)}")

        if "xml" in out_formats:
            try:
                xml_file = generate_xml_output_to_file(meter_df, output_dir, this_name, unit, timezone, logger)
                output_files.append(xml_file)
                logger.info(f"Created XML file: {xml_file}")
            except Exception as e:
                logger.error(f"Failed to generate XML output for '{meter}': {str(e)}")

        if "csv" in out_formats:
            try:
                csv_file = generate_csv_output_to_file(meter_df, output_dir, this_name, unit, timezone, logger)
                output_files.append(csv_file)
                logger.info(f"Created CSV file: {csv_file}")
            except Exception as e:
                logger.error(f"Failed to generate CSV output for '{meter}': {str(e)}")

    return output_files

def generate_csv_output_to_file(df, output_dir, measurement_name, unit, timezone, logger=None):
    """Generate CSV output to file."""
    csv_content = generate_csv_output(df, measurement_name, unit, timezone, logger)
    time_range = f"from_{df['_time'].min().strftime('%Y-%m-%d_%H-%M-%S')}_to_{df['_time'].max().strftime('%Y-%m-%d_%H-%M-%S')}"
    output_filename = f"{measurement_name}_{time_range}.csv"
    
    with open(os.path.join(output_dir, output_filename), 'w') as f:
        f.write(csv_content)
    
    return output_filename

def generate_json_output_to_file(df, output_dir, measurement_name, unit, timezone, logger=None):
    """Generate JSON output to file."""
    json_content = generate_json_output(df, measurement_name, unit, timezone, logger)
    time_range = f"from_{df['_time'].min().strftime('%Y-%m-%d_%H-%M-%S')}_to_{df['_time'].max().strftime('%Y-%m-%d_%H-%M-%S')}"
    output_filename = f"{measurement_name}_{time_range}.json"
    
    with open(os.path.join(output_dir, output_filename), 'w') as f:
        f.write(json_content)
    
    return output_filename

def generate_xml_output_to_file(df, output_dir, measurement_name, unit, timezone, logger=None):
    """Generate XML output to file."""
    xml_content = generate_xml_output(df, measurement_name, unit, timezone, logger)
    time_range = f"from_{df['_time'].min().strftime('%Y-%m-%d_%H-%M-%S')}_to_{df['_time'].max().strftime('%Y-%m-%d_%H-%M-%S')}"
    output_filename = f"{measurement_name}_{time_range}.xml"
    
    with open(os.path.join(output_dir, output_filename), 'w') as f:
        f.write(xml_content)
    
    return output_filename

def detect_meter_id_for_file(csv_file):
    """Read the meter id from one raw export's own .json/.xml sibling, or
    None if it has neither (or neither carries an id).

    The per-window export CSVs (id;value;scaler;unit;status;capture_time)
    don't carry the meter id themselves - it only lives once per export in
    the sibling JSON/XML file's top-level "id" (JSON) / id attribute (XML).
    """
    base = os.path.splitext(csv_file)[0]
    json_file = base + ".json"
    xml_file = base + ".xml"
    if os.path.isfile(json_file):
        try:
            with open(json_file) as f:
                data = json.load(f)
            if data.get("id"):
                return data["id"]
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            pass  # empty/corrupt sibling (seen in years-old archived exports) - try XML next
    if os.path.isfile(xml_file):
        try:
            root_id = ET.parse(xml_file).getroot().attrib.get("id")
            if root_id:
                return root_id
        except ET.ParseError:
            pass  # empty/corrupt sibling - fall through to None
    return None


def group_files_by_detected_meter(csv_files):
    """Group raw export files by the meter id detected from each file's own
    .json/.xml sibling - keyed by that id, or by None for files with no
    sibling (or whose sibling carries no id).

    Needed because a folder's export_*.csv files can belong to different
    meters (e.g. a contract/meter swap over the years, or multiple
    contracts polled in parallel) - a single meter id can't be assumed for
    the whole folder. This only actually matters for schema-2 rows
    (id;value;...), which have no meter id of their own; schema-1 rows
    (logical_name;...) already carry their own meter id per row and are
    unaffected by whichever group they end up in.
    """
    groups = {}
    for csv_file in csv_files:
        meter_id = detect_meter_id_for_file(csv_file)
        groups.setdefault(meter_id, []).append(csv_file)
    return groups


def get_workbook_cutoff(xlsx_path, logger=None):
    """Return (cutoff, last_sheet_name): the newest reading already in xlsx_path.

    Monthly sheets are named YYYY_MM (sorts correctly as plain strings) and
    store rows newest-first, so the last sheet's row 2 holds the newest
    reading in the whole workbook.
    """
    wb = load_workbook(xlsx_path, read_only=True)
    try:
        month_sheets = sorted(s for s in wb.sheetnames if s != "Verbrauch")
        if not month_sheets:
            raise ValueError(f"No monthly sheets found in {xlsx_path}")
        last_sheet = month_sheets[-1]
        ws = wb[last_sheet]
        first_data_row = next(ws.iter_rows(min_row=2, max_row=2, values_only=True), None)
        if first_data_row is None:
            raise ValueError(f"Sheet '{last_sheet}' in {xlsx_path} has no data rows")
        cutoff = datetime.strptime(first_data_row[0], "%d.%m.%Y %H:%M:%S")
        return cutoff, last_sheet
    finally:
        wb.close()


def fix_literal_newlines(csv_files, tmp_dir, logger=None):
    """Some archived multi-contract exports (schema 3 in
    normalize_meter_csv.awk: no;meter;id;... / no;cis;meter;id;...) have
    every row joined by a literal two-character '\\n' escape instead of a
    real newline - a bug in whatever produced them, seen in a handful of
    2023 exports, not a normal CSV. awk reads files by real newlines, so
    such a file is otherwise seen as a single unparseable line.

    Only peeks at the first ~200 bytes (cheap even across tens of
    thousands of files) to decide whether a file needs rewriting; only
    matching files get read in full and copied into tmp_dir with real
    newlines restored. Everything else's path is returned unchanged.
    """
    fixed = []
    patched = 0
    for f in csv_files:
        with open(f, 'r', errors='replace') as fh:
            head = fh.read(200)
        if head.startswith('no;') and '\\n' in head:
            with open(f, 'r', errors='replace') as fh:
                content = fh.read()
            new_path = os.path.join(tmp_dir, os.path.basename(f))
            with open(new_path, 'w') as fh:
                fh.write(content.replace('\\n', '\n'))
            fixed.append(new_path)
            patched += 1
        else:
            fixed.append(f)
    if patched and logger:
        logger.info(f"Restored real newlines in {patched} malformed export file(s)")
    return fixed


def load_raw_export_folder(folder, meter, lo_iso, hi_iso, timezone, divisor, logger=None, newer_than_mtime=None):
    """Normalize a folder of raw export_*.csv files into a processed dataframe.

    Shells out to normalize_meter_csv.awk (the same schema-detecting
    normalizer the rest of the pipeline uses) restricted to [lo_iso, hi_iso),
    then runs the result through the same process_dataframe()/
    convert_to_timezone() steps load_and_process_data() uses for already
    -normalized input.

    newer_than_mtime, if given, skips any file whose own mtime is no newer
    than it - not a content-date filter. A file dropped in today covering
    an old month (e.g. a backfilled May reading found in July) still has
    today's mtime, so it's still picked up; a file already sitting there
    unchanged since the last successful run is skipped, since merge dedup
    guarantees it was already incorporated. Keeps re-runs from re-parsing
    every file in an ever-growing raw-export folder every single night.
    """
    # Recursive: a raw-export folder can end up with nested subdirectories
    # (e.g. a tarball extracted into itself) that a single-level glob would
    # silently skip - seen in practice in local-assets/data/data/.
    csv_files = sorted(glob.glob(os.path.join(folder, "**", "export_*.csv"), recursive=True))
    if not csv_files:
        raise ValueError(f"No export_*.csv files found in {folder}")

    if newer_than_mtime is not None:
        before = len(csv_files)
        csv_files = [f for f in csv_files if os.path.getmtime(f) > newer_than_mtime]
        if logger:
            logger.info(f"{len(csv_files)}/{before} export file(s) modified since the workbook's last save")
        if not csv_files:
            return pd.DataFrame(columns=['_time', '_value', '_measurement'])

    if meter is not None:
        # Explicit override: apply uniformly to every file's schema-2 rows
        # (schema-1 rows ignore it regardless, since they carry their own
        # meter id per row).
        groups = {meter: csv_files}
    else:
        groups = group_files_by_detected_meter(csv_files)
        if None in groups:
            raise ValueError(
                f"{len(groups[None])} export file(s) in {folder} have no .json/.xml sibling to "
                "detect a meter id from, and no --meter override was given. Pass --meter explicitly "
                "to label these - there is deliberately no hidden fallback here, since silently "
                "guessing would mislabel real data under whatever meter happened to be hardcoded."
            )
        if logger:
            for meter_id, files in groups.items():
                logger.info(f"{len(files)} export file(s) detected as meter '{meter_id}'")

    AWK_BATCH_SIZE = 1500  # stay well under ARG_MAX with thousands of files
    normalized_chunks = []
    with tempfile.TemporaryDirectory(prefix="m2c_fixed_newlines_") as tmp_dir:
        for meter_id, files in groups.items():
            # meter_id is never None here: the explicit-override branch above
            # only ever produces one non-None key, and the detected-groups
            # branch already raised if a None-keyed group existed.
            awk_args = ["awk", "-v", f"lo={lo_iso}", "-v", f"hi={hi_iso}", "-v", f"meter={meter_id}"]
            for i in range(0, len(files), AWK_BATCH_SIZE):
                batch = files[i:i + AWK_BATCH_SIZE]
                # Sibling-based meter detection above needs each file's own
                # directory, so this can only rewrite the (rare) malformed
                # ones now, right before awk sees them - not earlier.
                batch = fix_literal_newlines(batch, tmp_dir, logger)
                result = subprocess.run(
                    awk_args + ["-f", NORMALIZE_AWK, "--"] + batch,
                    capture_output=True, text=True, check=True,
                )
                normalized_chunks.append(result.stdout)

    normalized = "_time;_value;_measurement\n" + "".join(normalized_chunks)
    df = pd.read_csv(io.StringIO(normalized), delimiter=';', parse_dates=['_time'])
    if df.empty:
        return df

    df = process_dataframe(df, keep_every=1, timezone=timezone, divisor=divisor, logger=logger)
    df = convert_to_timezone(df, timezone, logger)
    df['_time'] = df['_time'].dt.tz_localize(None)
    return df


DB_REGISTER_COLUMNS = {
    '_value': 'SML_1_8_0__Bezug_Gesamt',
    '_value_ht': 'SML_1_8_1__Bezug_HT',
    '_value_nt': 'SML_1_8_2__Bezug_NT',
}
DB_GAP_TITLE = "Lücken (keine Daten in der Datenbank)"


def decode_meter_number(hex_id):
    """Readable meter number from the hex-encoded SML 96.1.0 (server id).

    Same decoding as get_meter_number() in presentation/email: one byte
    Sparte, three ASCII bytes manufacturer, one byte Fabrikationsblock and
    the serial number as a decimal number, shown like "1 ABC01 1234 5678".
    """
    h = (hex_id or "").strip()
    if len(h) < 14 or not re.fullmatch(r'[0-9A-Fa-f]+', h):
        raise ValueError(f"Cannot decode meter number from {hex_id!r}")
    sparte = int(h[2:4], 16)
    hersteller = bytes.fromhex(h[4:10]).decode('ascii')
    block = f"{int(h[10:12], 16):02d}"
    nummer = str(int(h[12:], 16)).zfill(8)[:8]
    return f"{sparte} {hersteller}{block} {nummer[:4]} {nummer[4:]}"


def parse_resolution(text):
    """Reading interval as a Timedelta ("15min", "30min", "1h", "2h", ...).

    Buckets sit on the UTC grid (Berlin's offsets are whole hours, so the
    grid is the same on the local clock), which requires an interval that
    divides a day evenly.
    """
    try:
        res = pd.Timedelta(text)
    except ValueError:
        raise ValueError(f"Cannot parse resolution {text!r} (examples: 15min, 30min, 1h, 2h)")
    if res < pd.Timedelta(minutes=1) or res > pd.Timedelta(hours=12) or pd.Timedelta(days=1) % res:
        raise ValueError(
            f"Resolution {text!r} must be between 1min and 12h and divide a day evenly "
            "(for example 15min, 30min, 1h, 2h, 6h)"
        )
    return res


def floor_since(since_utc, resolution):
    """Lower bound of an incremental read, moved back to a bucket boundary."""
    return pd.Timestamp(since_utc).floor(resolution)


def pick_readings(df_utc, resolution):
    """One reading per resolution bucket: the first one at or after the bucket start.

    df_utc has a naive UTC '_time' column. Returns the picked rows sorted
    newest-first (by UTC), still with UTC times.
    """
    df = df_utc.sort_values('_time', kind='stable')
    bucket = df['_time'].dt.floor(resolution)
    picked = df[~bucket.duplicated(keep='first')]
    return picked.sort_values('_time', ascending=False, kind='stable')


def utc_to_local_naive(times_utc, timezone):
    """Naive UTC datetimes -> naive wall clock of `timezone` (DST-correct)."""
    return times_utc.dt.tz_localize('UTC').dt.tz_convert(pytz.timezone(timezone)).dt.tz_localize(None)


def load_stichtag_rows(db_config, device_id, start_local=None):
    """(local time, Gesamt, HT, NT) of the last reading of each local day, ascending, from the
    daily rollup table - the same source as the mail report's Stichtag table."""
    import mysql.connector
    if not re.fullmatch(r'[A-Za-z0-9_]+', device_id or ""):
        raise ValueError(f"Invalid device id {device_id!r}")
    query = (f"SELECT `time`, `{DB_REGISTER_COLUMNS['_value']}`, `{DB_REGISTER_COLUMNS['_value_ht']}`, "
             f"`{DB_REGISTER_COLUMNS['_value_nt']}` FROM `tasmota_{device_id}_SENSOR_CONSUMPTION_daily`")
    params = []
    if start_local is not None:
        query += " WHERE `time` >= %s"
        params.append(start_local.strftime("%Y-%m-%d %H:%M:%S"))
    query += " ORDER BY `time`"
    conn = mysql.connector.connect(**db_config)
    try:
        cur = conn.cursor()
        cur.execute(query, params)
        rows = [(r[0], float(r[1]), None if r[2] is None else float(r[2]), None if r[3] is None else float(r[3]))
                for r in cur.fetchall() if r[1] is not None]
        cur.close()
    finally:
        conn.close()
    return rows


def load_from_database(db_config, device_id, resolution, timezone, since_utc=None, meter=None, logger=None):
    """Read the three SML registers from the telegraf MySQL/MariaDB table
    tasmota_<device_id>_SENSOR and return a dataframe for the workbook code.

    `_time` is the naive local (`timezone`) wall clock, readings are one per
    `resolution` bucket. The readable meter number comes from `meter` or is
    decoded from the table's SML_96_1_0.
    """
    if not re.fullmatch(r'[A-Za-z0-9_]+', device_id or ""):
        raise ValueError(f"Invalid device id {device_id!r}")
    import mysql.connector  # imported here: the SMGW paths do not need it

    table = f"tasmota_{device_id}_SENSOR"
    cols = ", ".join(f"`{c}`" for c in DB_REGISTER_COLUMNS.values())
    query = f"SELECT `time`, {cols} FROM `{table}` WHERE `{DB_REGISTER_COLUMNS['_value']}` IS NOT NULL"
    params = []
    if since_utc is not None:
        # Start on a bucket boundary: a cut inside a bucket would pick a later
        # reading as its representative than a full run does, and the merge
        # would then see a second, different row for that interval.
        since_utc = floor_since(since_utc, resolution)
        query += " AND `time` >= %s"
        params.append(since_utc.strftime("%Y-%m-%d %H:%M:%S"))
    query += " ORDER BY `time`"

    conn = mysql.connector.connect(**db_config)
    try:
        cur = conn.cursor()
        cur.execute(query, params)
        rows = cur.fetchall()
        if meter is None:
            cur.execute(f"SELECT `SML_96_1_0` FROM `{table}` WHERE `SML_96_1_0` IS NOT NULL "
                        "ORDER BY `time` DESC LIMIT 1")
            row = cur.fetchone()
            if not row:
                raise ValueError(f"No SML_96_1_0 (meter id) in {table} and no --meter given")
            meter = decode_meter_number(row[0])
        cur.close()
    finally:
        conn.close()

    df = pd.DataFrame(rows, columns=['_time', *DB_REGISTER_COLUMNS])
    if logger:
        logger.info(f"Read {len(df)} reading(s) from {table}")
    return frame_from_readings(df, resolution, timezone, meter, logger)


def frame_from_readings(df, resolution, timezone, meter, logger=None):
    """Raw DB readings (UTC `_time`, three register columns) -> workbook frame."""
    if df.empty:
        return pd.DataFrame(columns=['_time', *DB_REGISTER_COLUMNS, '_measurement'])
    df = df.copy()
    df['_time'] = pd.to_datetime(df['_time']).dt.floor('s')
    df = df.dropna(subset=list(DB_REGISTER_COLUMNS))
    for c in DB_REGISTER_COLUMNS:
        df[c] = df[c].astype(float)
    picked = pick_readings(df, resolution)
    if logger:
        logger.info(f"Kept {len(picked)} reading(s) at a resolution of {resolution}")
    picked = picked.copy()
    picked['_time'] = utc_to_local_naive(picked['_time'], timezone)
    picked['_measurement'] = meter
    return picked[['_time', *DB_REGISTER_COLUMNS, '_measurement']].reset_index(drop=True)


MONTH_TAG_RE = re.compile(r'^\d{4}_\d{2}$')
GAP_THRESHOLD = pd.Timedelta(minutes=20)


def find_insertion_row_for_month(ws_consumption, year_month):
    """Row where a new month's Verbrauch row belongs, keeping month rows in
    chronological (YYYY_MM string) order ahead of any trailing hand-added
    content (Summe, blanks, ...) - not just after whatever the last row is,
    since a backfilled month can land earlier than months already present."""
    insert_row = 2
    for r in range(2, ws_consumption.max_row + 1):
        cell_val = str(ws_consumption.cell(row=r, column=1).value or "")
        if not MONTH_TAG_RE.match(cell_val):
            break
        if cell_val < year_month:
            insert_row = r + 1
        else:
            break
    return insert_row


def find_gaps(sorted_desc_times, threshold=GAP_THRESHOLD, timezone='Europe/Berlin'):
    """(gap_start, gap_end, duration) for each consecutive-reading gap over
    `threshold`, given timestamps sorted newest-first.

    A plain naive-datetime diff misreports every DST spring-forward
    transition (e.g. 2025-03-30's clocks jumping 02:00->03:00 CEST) as a
    ~75-minute gap, even though the underlying readings are exactly 15
    minutes apart in real time. Re-localizing to `timezone`-aware and
    diffing that fixes it - but only gets applied to pairs that already
    exceed `threshold` under the naive diff: pytz can't tell which of a
    DST fall-back's two ambiguous occurrences (e.g. 2025-10-26's repeated
    02:00-02:59) a naive time belongs to, so blindly re-localizing every
    pair around a fall-back can manufacture a gap that was never even a
    candidate. Restricting the DST-aware recheck to already-over-threshold
    naive diffs means it can only rule a candidate OUT, never invent one.
    """
    tz = pytz.timezone(timezone)
    gaps = []
    for newer, older in zip(sorted_desc_times, sorted_desc_times[1:]):
        naive_delta = newer - older
        if naive_delta <= threshold:
            continue
        real_delta = tz.localize(newer) - tz.localize(older)
        if real_delta > threshold:
            gaps.append((older, newer, real_delta))
    return gaps


def read_month_rows(ws):
    """(datetime, time_str, values, meas) tuples for a month sheet's data rows.

    values is a tuple with one entry per register column (one for an SMGW
    sheet; Gesamt/HT/NT for a database sheet).
    """
    rows = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        time_str = row[0]
        if time_str is None:
            continue
        rows.append((datetime.strptime(time_str, "%d.%m.%Y %H:%M:%S"), time_str, tuple(row[1:-1]), row[-1]))
    return rows


def write_month_rows(ws, rows, header_style):
    """Replace a month sheet's data rows (header kept) with `rows`, which
    must already be sorted newest-first."""
    if ws.max_row >= 2:
        ws.delete_rows(2, amount=ws.max_row - 1)
    n_reg = len(rows[0][2]) if rows else 1
    for _, time_str, values, meas in rows:
        ws.append([time_str, *values, meas])
    for k in range(n_reg):
        apply_german_number_format(ws, value_col_idx=2 + k)
    apply_zebra_formatting(ws, header_style)
    width_df = pd.DataFrame(
        [(r[0], *r[2], r[3]) for r in rows], columns=['_time', *REGISTER_COLS[:n_reg], '_measurement']
    )
    set_dynamic_column_widths(ws, width_df)


def merge_month_sheet(ws, month_df, header_style, timezone='Europe/Berlin', gap_threshold=GAP_THRESHOLD):
    """Merge newly-normalized rows into an existing month sheet.

    Dedupes by exact timestamp (already-present readings are skipped),
    re-sorts newest-first, and rewrites the sheet's data rows. Readings can
    be older than, newer than, or interleaved with what's already there -
    e.g. backfilling an archived day alongside topping up with today's live
    export in the same run.
    """
    vcols = value_columns(month_df)
    existing = read_month_rows(ws)
    if existing and len(existing[0][2]) != len(vcols):
        raise ValueError(
            f"Sheet '{ws.title}' has {len(existing[0][2])} register column(s) but the new data has "
            f"{len(vcols)} - a database workbook and an SMGW workbook cannot be merged"
        )

    # A reading is known by its time string - except in the repeated hour of the
    # autumn DST change, where two different readings have the same local time
    # (02:00:01 CEST and 02:00:01 CET). There the first register's value is part
    # of the key, otherwise the second pass would be dropped as a "duplicate".
    tz = pytz.timezone(timezone)

    def is_ambiguous(dt):
        if hasattr(dt, "to_pydatetime"):      # pytz ignores is_dst=None for a pandas Timestamp
            dt = dt.to_pydatetime()
        try:
            tz.localize(dt, is_dst=None)
            return False
        except pytz.exceptions.AmbiguousTimeError:
            return True
        except pytz.exceptions.NonExistentTimeError:
            return False

    def dup_key(dt, time_str, values):
        return (time_str, round(values[0], 6)) if is_ambiguous(dt) else time_str

    known = {dup_key(r[0], r[1], r[2]) for r in existing}
    time_idx = month_df.columns.get_loc('_time')
    value_idxs = [month_df.columns.get_loc(c) for c in vcols]
    meas_idx = month_df.columns.get_loc('_measurement')

    added = 0
    for row in month_df.itertuples(index=False):
        dt = row[time_idx]
        time_str = dt.strftime("%d.%m.%Y %H:%M:%S")
        values = tuple(row[i] for i in value_idxs)
        key = dup_key(dt, time_str, values)
        if key in known:
            continue
        existing.append((dt, time_str, values, row[meas_idx]))
        known.add(key)
        added += 1

    # Newest first by real time. Sorting by the local time alone would interleave the two passes
    # through the repeated hour (02:45, 02:45, 02:30, 02:30, ...). A cumulative register only
    # grows, so of two readings with the same ambiguous local time the lower value is the first
    # (summer time) pass.
    first_pass = {}
    by_time = {}
    for r in existing:
        if is_ambiguous(r[0]):
            by_time.setdefault(r[1], []).append(r)
    for group in by_time.values():
        group.sort(key=lambda r: r[2][0])
        first_pass[id(group[0])] = True
        for r in group[1:]:
            first_pass[id(r)] = False

    def real_time(r):
        dt = r[0].to_pydatetime() if hasattr(r[0], "to_pydatetime") else r[0]
        return tz.localize(dt, is_dst=first_pass.get(id(r), False)).astimezone(pytz.utc)

    existing.sort(key=real_time, reverse=True)
    if added:
        write_month_rows(ws, existing, header_style)

    gaps = find_gaps([r[0] for r in existing], threshold=gap_threshold, timezone=timezone)
    return added, gaps


def find_last_month_row(ws_consumption):
    """Row number of the last Monat row (column A == YYYY_MM), scanning from
    the top rather than assuming it's the sheet's last row - real workbooks
    in this pipeline have hand-added rows (a "Summe" total, blank spacer
    rows, ad-hoc lookup blocks) below the last month."""
    last = 1
    for r in range(2, ws_consumption.max_row + 1):
        if MONTH_TAG_RE.match(str(ws_consumption.cell(row=r, column=1).value or "")):
            last = r
    return last


def extend_summe_formula(ws_consumption, old_last_row, new_last_row, logger=None, columns=('B',)):
    """Bump a hand-added 'Summe' row's =SUM(B<start>:B<old_last_row>) total
    to cover the newly-inserted month rows too. Only touches cells matching
    that exact pattern - any other custom formula in/after the Summe row is
    left untouched, since this workbook's Verbrauch sheet carries hand-added
    columns/blocks this script has no business rewriting."""
    patched = 0
    for col_letter in columns:
        pattern = re.compile(rf'^=SUM\((\$?[A-Z]+)(\d+):(\$?){col_letter}{old_last_row}\)$')
        for row in ws_consumption.iter_rows():
            for cell in row:
                if cell.value == "Summe" and cell.column == 1:
                    for c in row:
                        if isinstance(c.value, str):
                            m = pattern.match(c.value)
                            if m:
                                c.value = f"=SUM({m.group(1)}{m.group(2)}:{m.group(3)}{col_letter}{new_last_row})"
                                patched += 1
    if logger:
        if patched:
            logger.info(f"Extended {patched} 'Summe' SUM(...) formula(s) to include the new month row(s)")
        else:
            logger.warning(
                "No 'Summe' B-column SUM(...) formula found to extend - if this workbook has a "
                "hand-added total row, double check it still covers the new month row(s)"
            )


def restyle_summe_row(ws_consumption, header_style, columns=(1, 2)):
    """Re-apply header-style coloring to a "Summe" row's A/B cells.

    apply_zebra_formatting() has no way to skip specific rows - it
    unconditionally restripes every cell's fill/border in the sheet's used
    range - so this must be called every time that runs, not just when a
    new month was just inserted.
    """
    for row in ws_consumption.iter_rows():
        for cell in row:
            if cell.column == 1 and cell.value == "Summe":
                for col in columns:
                    c = ws_consumption.cell(row=cell.row, column=col)
                    for attr, value in header_style.items():
                        setattr(c, attr, value)


def extend_plausibilitaetstest_formula(ws_consumption, old_last_row, new_last_row, logger=None, n_registers=1):
    """Bump add_summe_and_plausibility_rows()'s Plausibilitaetstest row's
    reference to the last month's own sheet (A{old_last_row}) so it still
    points at the newest month after new rows are inserted above it."""
    patched = 0
    for sheet_col in sheet_value_letters(n_registers):
        pattern = re.compile(
            rf'^=INDIRECT\("\'"&A{old_last_row}&"\'!{sheet_col}2"\)-'
            rf'INDEX\(INDIRECT\("\'"&A2&"\'!{sheet_col}:{sheet_col}"\),COUNTA\(INDIRECT\("\'"&A2&"\'!A:A"\)\)\)$'
        )
        for row in ws_consumption.iter_rows():
            for cell in row:
                if cell.value == PLAUSIBILITAETSTEST_LABEL and cell.column == 1:
                    for c in row:
                        if isinstance(c.value, str) and pattern.match(c.value):
                            c.value = (
                                f"""=INDIRECT("'"&A{new_last_row}&"'!{sheet_col}2")-"""
                                f"""INDEX(INDIRECT("'"&A2&"'!{sheet_col}:{sheet_col}"),COUNTA(INDIRECT("'"&A2&"'!A:A")))"""
                            )
                            patched += 1
    if logger:
        if patched:
            logger.info("Extended the Plausibilitaetstest row's reference to the new last month")
        else:
            logger.warning(
                "No Plausibilitaetstest row found to extend - if this workbook predates that "
                "feature, this is expected"
            )


def collect_all_times(wb):
    """All reading timestamps across every month sheet in the workbook.

    Used for a from-scratch Luecken rescan: new data can retroactively
    close (or reveal) a gap in a month this run's input didn't otherwise
    touch (e.g. a backfilled May reading discovered in July), so refreshing
    the block correctly means recomputing gaps over everything, not just
    what changed this run.
    """
    times = []
    for name in wb.sheetnames:
        if name == "Verbrauch":
            continue
        for row in wb[name].iter_rows(min_row=2, values_only=True):
            time_str = row[0]
            if time_str is not None:
                times.append(datetime.strptime(time_str, "%d.%m.%Y %H:%M:%S"))
    return times


def clear_gaps_block(ws_consumption, start_col='I'):
    """Remove a previously-written Luecken block (values, merge, styling)
    so add_gaps_block() can rewrite it from scratch - otherwise, if the
    gap count shrank (a backfill closed one), stale rows past the new,
    shorter list would be left behind."""
    start_idx = column_index_from_string(start_col)
    end_idx = start_idx + 2
    for merged_range in list(ws_consumption.merged_cells.ranges):
        if merged_range.min_row == 1 and merged_range.min_col == start_idx:
            ws_consumption.unmerge_cells(str(merged_range))
    for r in range(1, ws_consumption.max_row + 1):
        for c in range(start_idx, end_idx + 1):
            cell = ws_consumption.cell(row=r, column=c)
            cell.value = None
            cell.fill = PatternFill(fill_type=None)
            cell.border = Border()
            cell.font = Font()
            cell.alignment = Alignment()
            cell.number_format = 'General'


def append_to_workbook(df, xlsx_path, unit, timezone='Europe/Berlin', logger=None, add_gaps=False,
                       gap_threshold=GAP_THRESHOLD, gap_title=None, annual_reading_date=None,
                       stichtag_rows=None, today=None):
    """Merge readings into an already-generated workbook, in place.

    This is a real merge, not an append: readings can be older than, newer
    than, or interleaved with what a month's sheet already has (e.g.
    backfilling an archived day alongside topping up with today's live
    export in the same run) - existing months are merged and deduped by
    exact timestamp via merge_month_sheet(). Brand-new months get a fresh
    sheet plus a Verbrauch row inserted in chronological order (not blindly
    at the sheet's end - there may be hand-added rows, e.g. a "Summe" total,
    below the last month). Older months' formulas resolve the next month via
    INDIRECT, so they self-correct once a new month exists.

    Returns (added_rows, gaps): gaps is a list of
    (year_month, gap_start, gap_end, duration) for every >20min gap
    remaining in any month this call touched.
    """
    wb = load_workbook(xlsx_path)
    header_style = build_header_style()
    ws_consumption = wb["Verbrauch"]
    existing_months = {s for s in wb.sheetnames if s != "Verbrauch"}

    df = df.sort_values('_time', ascending=False, kind='stable').copy()
    df["_year_month"] = df["_time"].dt.strftime("%Y_%m")
    n_reg = len(value_columns(df))
    summe_cols = [column_index_from_string(v) for v, *_ in verbrauch_columns(n_reg)]
    gaps_col = default_gaps_start_col(n_reg)
    gap_kwargs = {} if gap_title is None else {"title": gap_title}

    if annual_reading_date:
        # The table sits below the Summe rows and would be shifted by inserted month rows
        # (openpyxl does not move merged cells): take it out now, write it again at the end.
        clear_stichtag_block(ws_consumption)
    last_month_row_before = find_last_month_row(ws_consumption)
    had_trailing_rows_before = last_month_row_before < ws_consumption.max_row
    new_month_count = 0

    added_rows = 0
    all_gaps = []
    for year_month, month_df in df.groupby("_year_month"):
        if year_month in existing_months:
            ws = wb[year_month]
            added, gaps = merge_month_sheet(ws, month_df, header_style, timezone=timezone,
                                            gap_threshold=gap_threshold)
            added_rows += added
            all_gaps.extend((year_month, *g) for g in gaps)
            if logger:
                if added:
                    logger.info(
                        f"Merged {added} new row(s) into existing sheet "
                        f"'{year_month}' (now {ws.max_row - 1} total)"
                    )
                else:
                    logger.info(f"No new rows for existing sheet '{year_month}' (all already present)")
        else:
            insert_row = find_insertion_row_for_month(ws_consumption, year_month)
            ws_consumption.insert_rows(insert_row, amount=1)
            build_month_sheet(wb, ws_consumption, year_month, month_df, unit, header_style, row_num=insert_row)
            existing_months.add(year_month)
            new_month_count += 1
            added_rows += len(month_df)
            all_gaps.extend(
                (year_month, *g) for g in find_gaps(
                    sorted(month_df['_time'], reverse=True), threshold=gap_threshold, timezone=timezone)
            )
            if logger:
                logger.info(f"Created new sheet '{year_month}' with {len(month_df)} row(s)")

    if new_month_count and had_trailing_rows_before:
        last_month_row_after = find_last_month_row(ws_consumption)
        extend_summe_formula(ws_consumption, last_month_row_before, last_month_row_after, logger,
                             columns=[v for v, *_ in verbrauch_columns(n_reg)])
        extend_plausibilitaetstest_formula(ws_consumption, last_month_row_before, last_month_row_after, logger,
                                           n_registers=n_reg)
        trailing = ws_consumption.max_row - last_month_row_after
        if trailing and logger:
            logger.warning(
                f"{trailing} row(s) below the last month (blank/Summe/other hand-added content) "
                "were shifted - please manually verify any custom formulas there besides the "
                "Summe total and Plausibilitaetstest row"
            )

    if added_rows:
        apply_zebra_formatting(ws_consumption, header_style)
        # apply_zebra_formatting() blanket-restripes every cell's fill in
        # the sheet's used range - including "Summe"'s header-style A/B
        # coloring - so it has to be reapplied every time this runs, not
        # just when a new month was just added.
        restyle_summe_row(ws_consumption, header_style, columns=[1] + summe_cols if n_reg > 1 else (1, 2))
        if add_gaps:
            all_times = collect_all_times(wb)
            full_gaps = find_gaps(sorted(all_times, reverse=True), threshold=gap_threshold, timezone=timezone)
            clear_gaps_block(ws_consumption, start_col=gaps_col)
            add_gaps_block(ws_consumption, full_gaps, start_col=gaps_col, logger=logger, **gap_kwargs)
        set_dynamic_column_widths(ws_consumption, df, is_consumption=True)
        if annual_reading_date:
            rows = stichtag_rows
            if rows is None:
                rows = []
                for name in sorted(wb.sheetnames):
                    if MONTH_TAG_RE.match(name):
                        for dt, _ts, vals, _m in read_month_rows(wb[name]):
                            v = list(vals) + [None, None]
                            rows.append((dt, v[0], v[1], v[2]))
                rows.sort(key=lambda r: r[0])
            write_stichtag_block(ws_consumption, stichtag_entries(rows, *annual_reading_date, today or date.today()),
                                 *annual_reading_date, n_reg, header_style)
        wb.save(xlsx_path)
    wb.close()
    return added_rows, all_gaps


def rename_with_new_end(xlsx_path, new_end):
    """Rename ..._to_<old-date>.xlsx to ..._to_<new_end>.xlsx, matching the
    naming convention generate_excel_output() uses for a fresh workbook."""
    dirname, base = os.path.split(xlsx_path)
    new_base = re.sub(
        r'_to_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.xlsx$',
        f'_to_{new_end.strftime("%Y-%m-%d_%H-%M-%S")}.xlsx',
        base,
    )
    if new_base == base:
        return xlsx_path
    new_path = os.path.join(dirname, new_base)
    os.rename(xlsx_path, new_path)
    return new_path


def run_from_database(args, parser, logger):
    """--from-database: build or update the workbook from the telegraf table."""
    missing = [name for name, val in (("--db-user", args.db_user), ("--db-password", args.db_password),
                                      ("--db-name", args.db_name), ("--device-id", args.device_id)) if not val]
    if missing:
        parser.error(f"--from-database needs {', '.join(missing)} (or the METER_DB_*/METER_DEVICE_ID variables)")
    if set(args.out_format) - {"excel", "none"}:
        parser.error("--from-database writes Excel only (csv/json/xml carry a single register)")
    try:
        resolution = parse_resolution(args.resolution)
    except ValueError as e:
        parser.error(str(e))
    gap_threshold = resolution * 4 / 3
    db_config = {"host": args.db_host, "port": args.db_port, "user": args.db_user, "password": args.db_password,
                 "database": args.db_name}
    if args.db_host in ("localhost", "127.0.0.1", "::1"):
        db_config["ssl_disabled"] = True  # loopback: nothing to protect, and no TLS handshake to fail
    tz = pytz.timezone(args.timezone)
    start_local = None
    if args.start_date:
        try:
            start_local = datetime.strptime(args.start_date, "%Y-%m-%d")
        except ValueError:
            parser.error(f"--start-date: expected YYYY-MM-DD, got {args.start_date!r}")
    start_utc = (tz.localize(start_local).astimezone(pytz.utc).replace(tzinfo=None) if start_local else None)

    try:
        since_utc = start_utc
        if args.append_to:
            cutoff_before, last_sheet = get_workbook_cutoff(args.append_to, logger)
            logger.info(f"Workbook's latest reading before this run is {cutoff_before} (sheet '{last_sheet}')")
            # Local wall clock -> UTC; three days of overlap, the merge skips known readings.
            since_utc = (tz.localize(cutoff_before).astimezone(pytz.utc).replace(tzinfo=None)
                         - pd.Timedelta(days=3))
            if start_utc is not None:
                since_utc = max(since_utc, start_utc)

        df = load_from_database(db_config, args.device_id, resolution, args.timezone,
                                since_utc=since_utc, meter=args.meter, logger=logger)
        if df.empty:
            logger.info("No readings found in the database - nothing to do.")
            return

        stichtag_rows = None
        if args.annual_reading_date:
            stichtag_rows = load_stichtag_rows(db_config, args.device_id, start_local)
        today = datetime.now(tz).date()

        if args.append_to:
            added_rows, gaps = append_to_workbook(
                df, args.append_to, args.unit, timezone=args.timezone, logger=logger,
                add_gaps=args.add_gaps, gap_threshold=gap_threshold, gap_title=DB_GAP_TITLE,
                annual_reading_date=args.annual_reading_date, stichtag_rows=stichtag_rows, today=today)
            if added_rows == 0:
                logger.info("All readings were already present - workbook left unchanged.")
            if gaps:
                logger.warning(f"{len(gaps)} gap(s) over {gap_threshold} remain in the merged month(s):")
                for year_month, start, end, duration in sorted(gaps, key=lambda g: g[1]):
                    logger.warning(f"  {year_month}: {start} -> {end} ({duration})")
            else:
                logger.info(f"No gaps over {gap_threshold} remain in the merged month(s).")
            if added_rows:
                cutoff_after, _ = get_workbook_cutoff(args.append_to, logger)
                new_path = rename_with_new_end(args.append_to, cutoff_after)
                logger.info(f"Merged {added_rows} new row(s); workbook is now {new_path}")
            return

        output_files = generate_output_files(
            df, args.output, logger, None, args.unit, args.out_format, args.timezone, args.add_gaps,
            gap_threshold=gap_threshold, gap_title=DB_GAP_TITLE,
            annual_reading_date=args.annual_reading_date, stichtag_rows=stichtag_rows, today=today)
        if not output_files and "none" not in args.out_format:
            logger.error("No output files were created")
            sys.exit(1)
    except Exception as e:
        logger.error(f"Database run failed: {str(e)}", exc_info=logger.level <= logging.DEBUG)
        sys.exit(1)


def main():
    examples = f"""\
Examples:
  
  # Default behavior (keep all rows)
  %(prog)s --file data.csv
  
  # Basic downsampling scenarios:
  %(prog)s --file data.csv --keep-every 10    # Keep every 10th row
  %(prog)s --file data.csv --keep-every 0     # Only first/last per month
  
  # Mixed output format examples:
  %(prog)s --file data.csv --keep-every 10 --out-format excel csv
  %(prog)s --file data.csv --keep-every 5 --stdout-format json
  
  # Pipeline usage:
  cat data.csv | %(prog)s --stdin --keep-every 20 > output.json
  find ./data -name "*.csv" | xargs %(prog)s --keep-every 30 --out-format excel
"""

    parser = argparse.ArgumentParser(
        description="Process meter data with configurable downsampling",
        epilog=examples,
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    
    # Input options
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--folder", help="Path to folder with CSV files (with --append-to: the raw export_*.csv folder)")
    input_group.add_argument("--file", help="Path to single CSV file")
    input_group.add_argument("--stdin", action="store_true", help="Read from stdin")
    input_group.add_argument("--from-database", action="store_true",
                             help="Read the readings (SML 1.8.0 Gesamt, 1.8.1 HT, 1.8.2 NT) from the "
                                  "telegraf MariaDB/MySQL table tasmota_<device-id>_SENSOR (see "
                                  "persistence/mysql). Writes one workbook with all three registers; "
                                  "with --append-to, updates an existing one.")

    # Database source (--from-database)
    parser.add_argument("--db-host", default=os.environ.get("METER_DB_HOST", "localhost"),
                       help="Database host (default: $METER_DB_HOST or localhost)")
    parser.add_argument("--db-port", type=int, default=int(os.environ.get("METER_DB_PORT", "3306")),
                       help="Database port (default: $METER_DB_PORT or 3306)")
    parser.add_argument("--db-user", default=os.environ.get("METER_DB_USER"),
                       help="Database user (default: $METER_DB_USER; needs SELECT only)")
    parser.add_argument("--db-password", default=os.environ.get("METER_DB_PASSWORD"),
                       help="Database password (default: $METER_DB_PASSWORD - prefer the "
                            "environment to keeping it on the command line)")
    parser.add_argument("--db-name", default=os.environ.get("METER_DB_NAME"),
                       help="Database name (default: $METER_DB_NAME)")
    parser.add_argument("--device-id", default=os.environ.get("METER_DEVICE_ID"),
                       help="Device id of the raw table tasmota_<device-id>_SENSOR "
                            "(default: $METER_DEVICE_ID)")
    parser.add_argument("--resolution", default="1h",
                       help="Reading interval of the workbook for --from-database: the first reading of "
                            "every interval is kept (default: 1h; examples: 15min, 30min, 2h). Must "
                            "divide a day. Gaps are reported above 4/3 of this interval.")

    # Append mode: update an existing workbook instead of generating a new one
    parser.add_argument("--append-to", metavar="XLSX",
                       help="Existing workbook to update in place with readings newer than its "
                            "latest sheet, instead of generating a new workbook. Requires --folder "
                            "pointing at a directory of raw export_*.csv/.json/.xml files.")
    parser.add_argument("--meter",
                       help="Meter id to inject for raw exports (with --append-to). "
                            "Default: auto-detected from the export files' .json/.xml siblings.")

    # Processing parameters
    parser.add_argument("--timezone", default="Europe/Berlin", help="Timezone for conversion")
    parser.add_argument("--delimiter", default=",", help="CSV delimiter character")
    parser.add_argument("--pattern", default=r".*\.csv$", help="File pattern regex")
    parser.add_argument("--output", default=".", help="Output directory")
    
    # Column mappings
    parser.add_argument("--time-col", default="_time", help="Time column name")
    parser.add_argument("--value-col", default="_value", help="Value column name")
    parser.add_argument("--measurement-col", default="_measurement", help="Measurement column name")
    
    # Processing options
    parser.add_argument("--divisor", type=float, default=1.0, help="Divide values by this number")
    parser.add_argument("--unit", default="kWh", help="Measurement unit for display")
    
    # Output options
    parser.add_argument("--out-format", nargs="+", default=["excel"],
                       choices=["none", "excel", "csv", "json", "xml"],
                       help="Output file formats")
    parser.add_argument("--add-gaps", action="store_true",
                       help="Add/refresh a 'Lücken (keine Daten vom SMGW)' block in the Verbrauch "
                            "sheet listing gaps over 20 minutes (excel output only). With "
                            "--append-to, rescans every month sheet from scratch on each run - not "
                            "just the ones this run touched - since new data can retroactively "
                            "close a gap in an older month.")
    parser.add_argument("--annual-reading-date", type=parse_annual_reading_date,
                       default=os.environ.get("REPORT_ANNUAL_READING_DATE") or None, metavar="MM-DD",
                       help="Add a table 'Zählerstand zum Stichtag' below the Plausibilitätstest row of the "
                            "Verbrauch sheet: the meter reading on this date of every year (e.g. 10-31, or "
                            "03-31) and the consumption since the year before (default: "
                            "$REPORT_ANNUAL_READING_DATE; none = no table). Excel output only.")
    parser.add_argument("--start-date", metavar="YYYY-MM-DD",
                       help="--from-database only: ignore readings before this local date (e.g. when the "
                            "data of the first months was not stable)")
    parser.add_argument("--stdout-format", default="none",
                       choices=["none", "json", "csv", "xml"],
                       help="Output format for stdout")
    
    # Logging
    parser.add_argument("--log-level", default="INFO",
                       choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
                       help="Logging level")

    # Downsampling parameter
    parser.add_argument(
        "--keep-every",
        type=int,
        default=1,
        metavar="N",
        help="""Downsample output by keeping:
1 = all rows (default),
0 = only first/last per month,
N = every Nth row between endpoints
Applies to all output formats""",
    )

    args = parser.parse_args()
    if isinstance(args.annual_reading_date, str):
        try:
            args.annual_reading_date = parse_annual_reading_date(args.annual_reading_date)
        except argparse.ArgumentTypeError as e:
            parser.error(f"REPORT_ANNUAL_READING_DATE: {e}")

    # Validate downsampling parameter
    if args.keep_every < 0:
        parser.error("--keep-every must be >= 0")
    
    logger = setup_logging(getattr(logging, args.log_level))

    if args.from_database:
        run_from_database(args, parser, logger)
        return

    if args.append_to:
        if not args.folder:
            parser.error("--append-to requires --folder (the raw export_*.csv directory)")
        try:
            cutoff_before, last_sheet = get_workbook_cutoff(args.append_to, logger)
            logger.info(f"Workbook's latest reading before this run is {cutoff_before} (sheet '{last_sheet}')")
            # Derived from the workbook's own latest-reading content, not
            # the xlsx file's filesystem mtime - the latter resets on any
            # copy/scp/touch unrelated to an actual merge, which would
            # otherwise make every export file in the folder look
            # "already incorporated" even on this workbook's very first
            # run against it.
            tz = pytz.timezone(args.timezone)
            cutoff_epoch = tz.localize(cutoff_before).timestamp()

            df = load_raw_export_folder(
                args.folder, args.meter, "0001-01-01T00:00:00Z", "9999-12-31T23:59:59Z",
                args.timezone, args.divisor, logger, newer_than_mtime=cutoff_epoch
            )
            if df.empty:
                logger.info("No data found in folder - workbook left unchanged.")
                return

            added_rows, gaps = append_to_workbook(
                df, args.append_to, args.unit, timezone=args.timezone, logger=logger, add_gaps=args.add_gaps,
                annual_reading_date=args.annual_reading_date
            )
            if added_rows == 0:
                logger.info("All readings in the folder were already present - workbook left unchanged.")

            if gaps:
                logger.warning(f"{len(gaps)} gap(s) over 20 minutes remain in the merged month(s):")
                for year_month, start, end, duration in sorted(gaps, key=lambda g: g[1]):
                    logger.warning(f"  {year_month}: {start} -> {end} ({duration})")
            else:
                logger.info("No gaps over 20 minutes remain in the merged month(s).")

            if added_rows:
                cutoff_after, _ = get_workbook_cutoff(args.append_to, logger)
                new_path = rename_with_new_end(args.append_to, cutoff_after)
                logger.info(f"Merged {added_rows} new row(s); workbook is now {new_path}")
        except Exception as e:
            logger.error(f"Append failed: {str(e)}", exc_info=logger.level <= logging.DEBUG)
            sys.exit(1)
        return

    try:
        # Load data
        if args.stdin:
            df = load_from_stdin(
                args.time_col, args.value_col, args.measurement_col,
                args.delimiter, args.keep_every, args.timezone, args.divisor, logger
            )
        else:
            column_mapping = {
                '_time': args.time_col,
                '_value': args.value_col,
                '_measurement': args.measurement_col
            }
            df = load_and_process_data(
                args.file or args.folder, args.pattern, args.timezone,
                column_mapping, args.keep_every, args.divisor, logger, args.delimiter
            )
        
        # Handle stdout output
        if args.stdout_format != "none":
            if args.stdout_format == "json":
                try:
                    json_output = generate_json_output(
                        df, None, args.unit, args.timezone, logger
                    )
                    print(json_output)
                except Exception as e:
                    logger.error(f"Failed to generate stdout JSON: {str(e)}")
                    sys.exit(1)
            elif args.stdout_format == "xml":
                try:
                    xml_output = generate_xml_output(
                        df, None, args.unit, args.timezone, logger
                    )
                    print(xml_output)
                except Exception as e:
                    logger.error(f"Failed to generate stdout XML: {str(e)}")
                    sys.exit(1)
            elif args.stdout_format == "csv":
                try:
                    csv_output = generate_csv_output(
                        df, None, args.unit, args.timezone, logger
                    )
                    print(csv_output)
                except Exception as e:
                    logger.error(f"Failed to generate stdout CSV: {str(e)}")
                    sys.exit(1)
        
        # Handle file outputs
        output_files = generate_output_files(
            df, args.output, logger, None, args.unit, args.out_format, args.timezone, args.add_gaps,
            annual_reading_date=args.annual_reading_date
        )
        
        if not output_files and "none" not in args.out_format:
            logger.error("No output files were created")
            sys.exit(1)
            
    except Exception as e:
        logger.error(f"Processing failed: {str(e)}", exc_info=logger.level <= logging.DEBUG)
        sys.exit(1)

if __name__ == "__main__":
    main()