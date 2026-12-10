<?php
/**
 * Photo meter view, static per request: the two photos of the meter (register 1.8.1 and 1.8.2) as background, the
 * LCD numbers redrawn as seven-segment digits with the values from the database for the chosen date/time
 * (kWh of the register, P in W). Same lookup as tasmota_manual.php (meter_db_lookup.php).
 *
 *   tasmota_photo.php?dt=2026-12-09T14:30:00                    time (Europe/Berlin), default: now
 *   &v181=7896&v182=5393&p=524                                  optional: override a value by hand
 *
 * The backgrounds photo_bg/p181.jpg and p182.jpg (photos with the old numbers wiped out) are made by
 * photo_assets/make_backgrounds.py and are not in git (they show real identifiers). Segment geometry: photo_geometry.json.
 */
$config = include(__DIR__ . '/config.php');
require_once __DIR__ . '/meter_db_lookup.php';
$geo = json_decode(file_get_contents(__DIR__ . '/photo_geometry.json'), true);

$tz = new DateTimeZone('Europe/Berlin');
$dtIn = trim($_GET['dt'] ?? '');
if ($dtIn === '') $dtIn = (new DateTime('now', $tz))->format('Y-m-d\TH:i:s');

// ---- values: database, each overridable by hand
$res = meter_lookup($config, $dtIn);
$prefixOf = function ($start) use ($config) {
    foreach ($config['metrics'] as $m) if (strpos($m['prefix'], $start) === 0) return $m['prefix'];
    return $start;
};
$pref = ['p181' => $prefixOf('1_8_1'), 'p182' => $prefixOf('1_8_2'), 'p' => $prefixOf('16_7_0')];
$param = ['p181' => 'v181', 'p182' => 'v182', 'p' => 'p'];
$val = [];
foreach ($pref as $k => $prefix) {
    $hand = $_GET[$param[$k]] ?? '';
    $hand = str_replace(',', '.', trim($hand));
    $val[$k] = ($hand !== '' && is_numeric($hand)) ? (float)$hand : ($res['values'][$prefix] ?? null);
}

// ---- seven segments
const SEG_OF = ['0' => 'abcdef', '1' => 'bc', '2' => 'abdeg', '3' => 'abcdg', '4' => 'bcfg',
                '5' => 'acdfg', '6' => 'acdefg', '7' => 'abc', '8' => 'abcdefg', '9' => 'abcdfg'];

/**
 * Polygons (unsheared, u to the right, v down) of the 7 segments of one digit of width $w and height $h.
 * Shape measured on the real LCD (photo_geometry.json "shape", reference digit scaled to this one): the horizontal bars are
 * long and thin (nearly rectangles with small corner cuts), the vertical "posts" are thicker; each hexagon's end tip sits close
 * to the OUTER edge, so the inward bevel is longer than the outward one; the middle bar is cut symmetrically.
 */
function segment_polygons($w, $h, $sh) {
    $su = $w / $sh['ref_w']; $sv = $h / $sh['ref_h'];
    // bar along the first coordinate from a0 to a1, thickness t from cross position c; $outerLow: outer edge at the small cross value
    $bar = function ($a0, $a1, $c, $t, $outerLow, $bv, $mid = false) {
        $bo = ($mid ? $bv['mid_back'] : $bv['outer_back']) * $t;
        $bi = ($mid ? $bv['mid_back'] : $bv['inner_back']) * $t;
        $off = ($mid ? 0.5 : $bv['tip_offset']) * $t;
        if ($outerLow) { $co = $c; $ci = $c + $t; $ct = $c + $off; }
        else           { $co = $c + $t; $ci = $c; $ct = $c + $t - $off; }
        return [[$a0 + $bo, $co], [$a1 - $bo, $co], [$a1, $ct], [$a1 - $bi, $ci], [$a0 + $bi, $ci], [$a0, $ct]];
    };
    $swap = fn($pts) => array_map(fn($p) => [$p[1], $p[0]], $pts);
    $bb = $sh['bevel_bar']; $bp = $sh['bevel_post'];
    $ext = fn($k) => [$sh['bar_extent'][$k][0] * $su, $sh['bar_extent'][$k][1] * $su];
    $th = fn($k) => $sh['bar_thickness'][$k] * $sv;
    $top = fn($k) => $sh['bar_top'][$k] * $sv;
    $tp = $sh['post_thickness'] * $su;
    $up = [$sh['post_extent']['upper'][0] * $sv, $sh['post_extent']['upper'][1] * $sv];
    $lo = [$sh['post_extent']['lower'][0] * $sv, $sh['post_extent']['lower'][1] * $sv];
    return [
        'a' => $bar($ext('a')[0], $ext('a')[1], $top('a'), $th('a'), true, $bb),
        'd' => $bar($ext('d')[0], $ext('d')[1], $top('d'), $th('d'), false, $bb),
        'g' => $bar($ext('g')[0], $ext('g')[1], $top('g'), $th('g'), true, $bb, true),
        'f' => $swap($bar($up[0], $up[1], 0, $tp, true, $bp)),
        'b' => $swap($bar($up[0], $up[1], $w - $tp, $tp, false, $bp)),
        'e' => $swap($bar($lo[0], $lo[1], 0, $tp, true, $bp)),
        'c' => $swap($bar($lo[0], $lo[1], $w - $tp, $tp, false, $bp)),
    ];
}

/** SVG polygons for a string of digits / blanks, right-aligned in the slots of the row. */
function row_svg($text, $r, $pad, $shape) {
    $inkOf = fn($i) => 'rgb(' . implode(',', array_map(fn($f) => (int)round(255 * $f), ($r['ink_slots'][$i] ?? $r['ink']))) . ')';
    $text = $pad ? str_pad($text, $r['slots'], '0', STR_PAD_LEFT) : str_pad($text, $r['slots'], ' ', STR_PAD_LEFT);
    $text = substr($text, -$r['slots']);
    $polys = segment_polygons($r['width'], $r['height'], $shape);
    $svg = '';
    for ($i = 0; $i < $r['slots']; $i++) {
        $ch = $text[$i];
        if (!isset(SEG_OF[$ch])) continue;
        $x0 = $r['x0'] + $i * $r['pitch'];
        $svg .= '<g fill="' . $inkOf($i) . '">';
        foreach (str_split(SEG_OF[$ch]) as $s) {
            $pts = [];
            foreach ($polys[$s] as [$u, $v]) {
                $pts[] = round($x0 + $u + $r['slant'] * ($r['height'] - $v), 2) . ',' . round($r['top'] + $v, 2);
            }
            $svg .= '<polygon points="' . implode(' ', $pts) . '"/>';
        }
        $svg .= '</g>';
    }
    return $svg;
}

function photo_svg($id, $geo, $kwh, $watt) {
    $g = $geo['photos'][$id];
    $file = __DIR__ . '/photo_bg/' . $id . '.jpg';
    if (!file_exists($file)) return '<p class="warn">photo_bg/' . $id . '.jpg missing: run photo_assets/make_backgrounds.py</p>';
    [$W, $H] = getimagesize($file);
    $kwhTxt = $kwh === null ? '' : (string)(int)floor($kwh + 1e-9);
    $wTxt = $watt === null ? '' : (string)(int)round(abs($watt));
    $defs = ''; $groups = '';
    foreach ([['kwh', $kwhTxt, true], ['watt', $wTxt, false]] as [$key, $txt, $pad]) {
        $r = $g['rows'][$key];
        $fid = 'soft-' . $id . '-' . $key;
        $rgb = implode(',', array_map(fn($f) => (int)round(255 * $f), $r['ink']));
        $defs .= '<filter id="' . $fid . '" x="-5%" y="-5%" width="110%" height="110%"><feGaussianBlur stdDeviation="' . (float)$r['blur'] . '"/></filter>';
        // multiply: the digit darkens the photo by a fixed factor, so it follows the brightness of the LCD
        $groups .= '<g fill="rgb(' . $rgb . ')" style="mix-blend-mode:multiply" filter="url(#' . $fid . ')">' . row_svg($txt, $r, $pad, $geo['shape']) . '</g>';
    }
    $href = 'photo_bg/' . $id . '.jpg?v=' . filemtime($file);
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' . $W . ' ' . $H . '" class="meter">'
        . '<defs>' . $defs . '</defs><image href="' . $href . '" width="' . $W . '" height="' . $H . '"/>' . $groups . '</svg>';
}

$fmt = fn($v, $d = 0) => $v === null ? '-' : number_format($v, $d, ',', '.');
?>
<!DOCTYPE html>
<html lang="de">
<head>
    <meta charset="utf-8">
    <title>Smart Meter – photo view</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        html, body { margin: 0; background: #1a1a1a; color: #ddd; font-family: -apple-system, sans-serif; }
        form { display: flex; flex-wrap: wrap; gap: 12px 20px; align-items: flex-end; padding: 14px 16px; background: #262626; border-bottom: 1px solid #333; }
        label { display: flex; flex-direction: column; font-size: 12px; color: #aaa; gap: 3px; }
        input { font-size: 15px; padding: 6px; background: #1a1a1a; color: #eee; border: 1px solid #555; border-radius: 4px; width: 9em; }
        input[type=datetime-local] { width: auto; }
        input[type=range] { border: 0; }
        button { font-size: 14px; padding: 7px 12px; border-radius: 4px; border: 1px solid #666; background: #3a3a3a; color: #eee; cursor: pointer; }
        .note { width: 100%; font-size: 12px; color: #9a9; }
        .note.warn, .warn { color: #e0a050; }
        .photos { display: flex; flex-wrap: wrap; gap: 16px; justify-content: center; padding: 16px; }
        .photos figure { margin: 0; flex: 1 1 520px; max-width: 900px; }
        svg.meter { width: 100%; height: auto; display: block; border-radius: 6px; }
        figcaption { text-align: center; font-size: 13px; color: #aaa; padding-top: 6px; }
        .dl { display: flex; gap: 8px; justify-content: center; padding-top: 6px; }
    </style>
</head>
<body>
<form method="get">
    <label>Date and time (Europe/Berlin)
        <input type="datetime-local" name="dt" step="1" value="<?php echo htmlspecialchars($dtIn); ?>">
    </label>
    <label>1.8.1 (kWh), empty = database
        <input type="number" name="v181" step="any" value="<?php echo htmlspecialchars($_GET['v181'] ?? ''); ?>">
    </label>
    <label>1.8.2 (kWh), empty = database
        <input type="number" name="v182" step="any" value="<?php echo htmlspecialchars($_GET['v182'] ?? ''); ?>">
    </label>
    <label>P (W), empty = database
        <input type="number" name="p" step="any" value="<?php echo htmlspecialchars($_GET['p'] ?? ''); ?>">
    </label>
    <label>Download resolution: <span id="scaleTxt"></span>
        <input type="range" id="scale" min="0.5" max="3" step="0.1" value="1" style="width: 14em; padding: 0">
    </label>
    <button type="submit">Show</button>
    <div class="note<?php echo $res['ok'] ? '' : ' warn'; ?>">
        <?php echo $res['ok'] ? 'Readings from the database: ' . htmlspecialchars($res['time']) : 'No database values: ' . htmlspecialchars($res['error']); ?>
    </div>
</form>
<div class="photos">
    <figure data-name="1-8-1" data-id="p181"><?php echo photo_svg('p181', $geo, $val['p181'], $val['p']); ?>
        <figcaption>1.8.1 &ndash; <?php echo $fmt($val['p181']); ?> kWh, P <?php echo $fmt($val['p']); ?> W</figcaption>
        <div class="dl"><button type="button" data-fmt="jpg">Download JPEG</button><button type="button" data-fmt="png">Download PNG</button></div></figure>
    <figure data-name="1-8-2" data-id="p182"><?php echo photo_svg('p182', $geo, $val['p182'], $val['p']); ?>
        <figcaption>1.8.2 &ndash; <?php echo $fmt($val['p182']); ?> kWh, P <?php echo $fmt($val['p']); ?> W</figcaption>
        <div class="dl"><button type="button" data-fmt="jpg">Download JPEG</button><button type="button" data-fmt="png">Download PNG</button></div></figure>
</div>
<script>
const GEO = <?php echo json_encode(array_map(fn($ph) => ['boxes' => $ph['wipe']['boxes'], 'unsharp' => [$ph['rows']['kwh']['unsharp'], $ph['rows']['watt']['unsharp']]], $geo['photos'])); ?>;
// Download: the photo and the digits are drawn onto a canvas, by default at the photo's own resolution (factor 1);
// the digits are vectors (blur included, it scales with the factor), the photo is scaled smoothly.
const loadImg = src => new Promise((ok, err) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => err(new Error('image load failed')); i.src = src; });
function blurChannel(src, w, h, sigma) {   // separable Gaussian on a Float32Array (w x h)
    const r = Math.max(1, Math.ceil(sigma * 3)), k = new Float32Array(2 * r + 1); let sum = 0;
    for (let i = -r; i <= r; i++) sum += k[i + r] = Math.exp(-i * i / (2 * sigma * sigma));
    for (let i = 0; i < k.length; i++) k[i] /= sum;
    const tmp = new Float32Array(w * h), out = new Float32Array(w * h);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { let v = 0; for (let i = -r; i <= r; i++) v += k[i + r] * src[y * w + Math.min(w - 1, Math.max(0, x + i))]; tmp[y * w + x] = v; }
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { let v = 0; for (let i = -r; i <= r; i++) v += k[i + r] * tmp[Math.min(h - 1, Math.max(0, y + i)) * w + x]; out[y * w + x] = v; }
    return out;
}
// Unsharp mask on a region of the finished picture: the original photos have crisper digit edges than a plain render.
function unsharp(ctx, x0, y0, x1, y1, sigma, amount) {
    const w = x1 - x0, h = y1 - y0, img = ctx.getImageData(x0, y0, w, h), d = img.data;
    for (let c = 0; c < 3; c++) {
        const ch = new Float32Array(w * h); for (let i = 0; i < w * h; i++) ch[i] = d[i * 4 + c];
        const bl = blurChannel(ch, w, h, sigma);
        for (let i = 0; i < w * h; i++) d[i * 4 + c] = Math.max(0, Math.min(255, ch[i] + amount * (ch[i] - bl[i])));
    }
    ctx.putImageData(img, x0, y0);
}
// Factors above 1: photo stretched, digits are vectors. Factors below 1: everything is composed at full size first and then
// shrunk in one step, so the digits get the same resampling as the photo.
async function renderPhoto(svg, scale = 1, id = null) {
    const vb = svg.viewBox.baseVal, f = Math.max(scale, 1), W = Math.round(vb.width * f), H = Math.round(vb.height * f);
    const c = document.createElement('canvas'); c.width = W; c.height = H;
    const ctx = c.getContext('2d');
    ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(await loadImg(svg.querySelector('image').getAttribute('href')), 0, 0, W, H);
    const clone = svg.cloneNode(true);
    clone.querySelector('image').remove();
    clone.setAttribute('width', W); clone.setAttribute('height', H);
    const overlay = await loadImg('data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(clone)));
    ctx.globalCompositeOperation = 'multiply';   // same as mix-blend-mode in the page
    ctx.drawImage(overlay, 0, 0, W, H);
    ctx.globalCompositeOperation = 'source-over';
    const g = id && GEO[id];
    if (g) g.boxes.slice(0, 2).forEach((b, i) => {
        const pad = 8, u = g.unsharp[i];
        unsharp(ctx, Math.max(0, Math.round((b[0] - pad) * f)), Math.max(0, Math.round((b[1] - pad) * f)),
                     Math.min(W, Math.round((b[2] + pad) * f)), Math.min(H, Math.round((b[3] + pad) * f)), u.radius * f, u.amount * (1 + 0.6 * (1 - Math.min(scale, 1))));   // a bit more before shrinking: the shrinking itself softens
    });
    if (scale >= 1) return c;
    const s = document.createElement('canvas'); s.width = Math.round(vb.width * scale); s.height = Math.round(vb.height * scale);
    const sx = s.getContext('2d'); sx.imageSmoothingEnabled = true; sx.imageSmoothingQuality = 'high';
    sx.drawImage(c, 0, 0, s.width, s.height);
    return s;
}
const scaleEl = document.getElementById('scale');
function showScale() {
    const f = +scaleEl.value, sizes = [...document.querySelectorAll('svg.meter')].map(v => Math.round(v.viewBox.baseVal.width * f) + ' \u00d7 ' + Math.round(v.viewBox.baseVal.height * f));
    document.getElementById('scaleTxt').textContent = f.toFixed(1) + '\u00d7 (' + sizes.join(' / ') + ' px)';
}
scaleEl.addEventListener('input', showScale); showScale();
document.querySelectorAll('.dl button').forEach(btn => btn.addEventListener('click', async () => {
    const fig = btn.closest('figure'), svg = fig.querySelector('svg');
    if (!svg) return;
    try {
        const scale = +document.getElementById('scale').value, c = await renderPhoto(svg, scale, fig.dataset.id), fmt = btn.dataset.fmt;
        const dt = (document.querySelector('input[name=dt]').value || 'now').replace(/[:T]/g, m => m === 'T' ? '_' : '-');
        c.toBlob(b => {
            const a = document.createElement('a');
            a.href = URL.createObjectURL(b); a.download = `meter_${dt}_${fig.dataset.name}${scale === 1 ? '' : '_x' + scale.toFixed(1)}.${fmt}`;
            document.body.appendChild(a); a.click(); a.remove();
            setTimeout(() => URL.revokeObjectURL(a.href), 5000);
        }, fmt === 'png' ? 'image/png' : 'image/jpeg', 0.95);
    } catch (e) { alert('Download failed: ' + e.message); }
}));
</script>
</body>
</html>
