# Tasmota virtual meter (display)

A PHP page that draws a Drehstromzähler (eBZ DD3) face as SVG and fills the LCD with the readings of the
Tasmota IR reader. The files here are the sources; the live copy sits in the web server's document root.

| File | Purpose |
|---|---|
| `tasmota_status.php` | Live view: polls the Tasmota device (`config.php`: `host`, `endpoint`) every `refresh_rate` seconds, PWA-capable (`manifest.json`). |
| `tasmota_manual.php` | The same view for a **chosen date and time**. The readings (1.8.0/1.8.1/1.8.2) and the meter number come from the database (last reading at or before that time, `tasmota_DB2090_SENSOR`); P (16.7.0) comes from the database too; any of them can be overridden by hand. Downloads: SVG or JPEG, with or without the IR reading head (the standalone SVG embeds the LCD font; the JPEG is 3000×1920 on white). The status line shows `LIVE` plus the chosen date/time. |
| `tasmota_photo.php` | Static view for a chosen date/time (`?dt=2026-12-09T14:30:00`, default now): the two meter photos (1.8.1 and 1.8.2) as background, the LCD numbers redrawn as seven-segment digits from the database (kWh, P in W). Optional hand overrides `v181`, `v182`, `p`. Each photo has a Download JPEG / PNG button (a slider sets the resolution factor 0.5-3, default 1 = 1200 px wide). Needs `photo_bg/p181.jpg`, `photo_bg/p182.jpg` (not in git: they show real identifiers). Geometry (baseline, topline, pitch, slant, segment size) in `photo_geometry.json` (also per row: ink darkness and blur, fitted against the original photos by comparing the rendering with them). |
| `meter_db_lookup.php` | The database lookup shared by `tasmota_manual.php` and `tasmota_photo.php`. |
| `settings.php` | GUI for `config.php` (rows, refresh rate, DataMatrix code of the type plate). Needs `composer install` (tecnickcom/tc-lib-barcode). |
| `svg_template.xml` | The meter face. The type-plate identifiers and the matrix-code icon are blanked here; the real DataMatrix is injected from `config.php` (`datamatrix_group`) and the meter number is decoded from the reading (`96_1_0`). |
| `config.example.php` | Copy to `config.php` (gitignored). |
| `create_meterview_user.sql`, `manual_db.example.php` | Read-only DB user for `tasmota_manual.php` and the matching credentials file `manual_db.php` (gitignored). |

## Install

1. Copy the files into a web directory with PHP (mysqli). `composer install` for `settings.php`.
2. `cp config.example.php config.php`, set the Tasmota `host`; paste the plate's DataMatrix text in `settings.php`.
3. Put the font `digital-7 (mono).ttf` next to the page (not included: separate licence). Optional: `icon-192.png` / `icon-512.png` for the PWA.
4. For `tasmota_manual.php`: edit and run `create_meterview_user.sql` as DB root, then
   `cp manual_db.example.php manual_db.php`, fill in the password, `chgrp <web-group>` and `chmod 640` it.
   Without `manual_db.php` the page still works; all values are then entered by hand.

The standalone SVG/JPEG export sets `color: black` and a sans-serif font on the SVG root: on screen the SVG
inherits both from the page, and `currentColor` icons would otherwise be grey/serif outside the page.

## Photo backgrounds (`tasmota_photo.php`)

`photo_assets/make_backgrounds.py photo_geometry.json p181=<photo 1.8.1.png> p182=<photo 1.8.2.png> --out photo_bg` wipes the old
numbers out of the photos (dark strokes detected by a grey closing, then harmonic inpainting that follows the LCD's brightness
gradient, plus grain). Keep the photos in the gitignored `local-assets/`. If you use other photos, re-measure the `wipe` boxes
and the `rows` in `photo_geometry.json`.
