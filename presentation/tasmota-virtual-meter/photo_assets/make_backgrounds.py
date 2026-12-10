#!/usr/bin/env python3
"""Wipe the seven-segment numbers out of the meter photos -> clean backgrounds for tasmota_photo.php.

usage: make_backgrounds.py <geometry.json> <photo-id>=<photo.png> [<photo-id>=<photo.png> ...] --out <dir> [--debug]

The photos stay outside git (they show real identifiers); so does the output (photo_bg/ is gitignored).
Per photo, geometry.json lists "wipe" boxes [x0, y0, x1, y1]. In each box the dark LCD strokes are found
(black-hat: a grey-level closing larger than the stroke width, minus the image), grown a little, and replaced
column by column by a linear interpolation between the nearest untouched pixels above and below (this follows
the brightness gradient of the LCD), plus noise of the measured strength so the patch does not look smooth.
"""
import argparse, json, os
import numpy as np
from PIL import Image, ImageFilter

def wipe(img, boxes, closing, thresh, grow, seed=1, iterations=6000):
    rgb = np.asarray(img.convert("RGB"), dtype=float)
    gray = np.asarray(img.convert("L"))
    big = Image.fromarray(gray).filter(ImageFilter.MaxFilter(closing)).filter(ImageFilter.GaussianBlur(2))
    blackhat = np.asarray(big, dtype=float) - gray
    mask = np.zeros(gray.shape, bool)
    for x0, y0, x1, y1 in boxes:
        mask[y0:y1, x0:x1] = blackhat[y0:y1, x0:x1] > thresh
    mask = np.asarray(Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(grow)) ) > 0
    box_mask = np.zeros_like(mask)
    for x0, y0, x1, y1 in boxes:
        box_mask[y0:y1, x0:x1] = True
    mask &= box_mask
    out = rgb.copy()
    rng = np.random.default_rng(seed)
    ref = ~mask & box_mask
    h, w = mask.shape
    # harmonic (Laplace) inpainting of the masked pixels: smooth, follows the LCD brightness gradient
    ys, xs = np.where(mask)
    y0, y1, x0, x1 = max(ys.min() - 3, 0), min(ys.max() + 4, h), max(xs.min() - 3, 0), min(xs.max() + 4, w)
    m = mask[y0:y1, x0:x1]
    for c in range(3):
        a = out[y0:y1, x0:x1, c].copy()
        a[m] = a[~m].mean()
        for _ in range(iterations):
            p = np.pad(a, 1, mode="edge")
            nb = (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:]) / 4
            a[m] = nb[m]
        out[y0:y1, x0:x1, c] = a
    # horizontal smoothing of the patch only, then grain
    patch = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.5))
    pa = np.asarray(patch, dtype=float)
    sigma = np.std((rgb - np.asarray(Image.fromarray(rgb.astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.5)), dtype=float))[ref])
    soft = np.asarray(Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2)), dtype=float)[..., None] / 255
    grain = rng.normal(0, sigma, rgb.shape[:2])[..., None]
    res = rgb * (1 - soft) + (pa + grain) * soft
    return Image.fromarray(np.clip(res, 0, 255).astype(np.uint8)), mask

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("geometry"); ap.add_argument("photos", nargs="+"); ap.add_argument("--out", required=True)
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    geo = json.load(open(a.geometry))
    os.makedirs(a.out, exist_ok=True)
    for spec in a.photos:
        pid, path = spec.split("=", 1)
        g = geo["photos"][pid]
        img = Image.open(path).convert("RGB")
        res, mask = wipe(img, g["wipe"]["boxes"], g["wipe"]["closing"], g["wipe"]["threshold"], g["wipe"]["grow"])
        res.save(os.path.join(a.out, pid + ".jpg"), quality=93)
        if a.debug:
            Image.fromarray((mask * 255).astype(np.uint8)).save(os.path.join(a.out, pid + "_mask.png"))
        print(pid, res.size, "wiped px:", int(mask.sum()))

if __name__ == "__main__":
    main()
