<?php
/**
 * Manual meter view: same display as tasmota_status.php, but for a chosen date/time.
 * - The meter readings (1.8.x ...) are looked up in the database (last reading at or before the chosen time),
 *   each can be overridden by hand. P is entered by hand.
 * - Download as SVG or JPEG, with or without the IR reading head.
 * Database access: manual_db.php (read-only user, see below). Without it, enter all values by hand.
 */

$config = include('config.php');

function decodeMeterNumber($hex) {
    if (empty($hex) || strlen($hex) < 20) return "";
    $sparte = hexdec(substr($hex, 2, 2));
    $hersteller = hex2bin(substr($hex, 4, 6));
    $block = str_pad(hexdec(substr($hex, 10, 2)), 2, "0", STR_PAD_LEFT);
    $fabNumPadded = str_pad((string)hexdec(substr($hex, 12)), 8, "0", STR_PAD_LEFT);
    return $sparte . " " . $hersteller . " " . $block . " " . substr($fabNumPadded, 0, 4) . " " . substr($fabNumPadded, 4, 4);
}

// ---- Lookup: ?lookup=1&dt=2026-12-09T14:30:00 (local time, Europe/Berlin)
if (isset($_GET['lookup'])) {
    header('Content-Type: application/json');
    $out = ['ok' => false, 'values' => new stdClass(), 'meter' => '', 'time' => null, 'error' => null];
    try {
        $dbcfg = @include('manual_db.php');
        if (!is_array($dbcfg)) throw new Exception('manual_db.php missing: enter the values by hand');
        $dt = DateTime::createFromFormat('Y-m-d\TH:i:s', $_GET['dt'] ?? '', new DateTimeZone('Europe/Berlin'))
           ?: DateTime::createFromFormat('Y-m-d\TH:i', $_GET['dt'] ?? '', new DateTimeZone('Europe/Berlin'));
        if (!$dt) throw new Exception('invalid date/time');
        $dt->setTimezone(new DateTimeZone('UTC'));
        $db = new mysqli($dbcfg['host'], $dbcfg['user'], $dbcfg['password'], $dbcfg['database']);
        $db->set_charset('utf8mb4');
        $table = 'tasmota_DB2090_SENSOR';
        $cols = [];
        foreach ($config['metrics'] as $m) {
            if (strpos($m['prefix'], '16_7_0') === 0) continue;               // P is manual
            if (preg_match('/^[A-Za-z0-9_]+$/', $m['prefix'])) $cols[$m['prefix']] = 'SML_' . $m['prefix'];
        }
        $have = [];
        $r = $db->query("SHOW COLUMNS FROM `$table`");
        while ($row = $r->fetch_assoc()) $have[$row['Field']] = true;
        $sel = [];
        foreach ($cols as $p => $c) if (isset($have[$c])) $sel[] = "`$c` AS `$p`";
        $sel[] = '`SML_96_1_0` AS meter_hex';
        $sel[] = '`time` AS t';
        $stmt = $db->prepare("SELECT " . implode(',', $sel) . " FROM `$table` WHERE `time` <= ? AND SML_1_8_0__Bezug_Gesamt IS NOT NULL ORDER BY `time` DESC LIMIT 1");
        $utc = $dt->format('Y-m-d H:i:s');
        $stmt->bind_param('s', $utc);
        $stmt->execute();
        $row = $stmt->get_result()->fetch_assoc();
        if (!$row) throw new Exception('no reading at or before this time');
        $t = new DateTime($row['t'], new DateTimeZone('UTC'));
        $out['time'] = $t->setTimezone(new DateTimeZone('Europe/Berlin'))->format('Y-m-d H:i:s');
        $out['meter'] = decodeMeterNumber($row['meter_hex'] ?? '');
        $vals = [];
        foreach ($cols as $p => $c) if (array_key_exists($p, $row) && $row[$p] !== null) $vals[$p] = (float)$row[$p];
        $out['values'] = $vals ?: new stdClass();
        $out['ok'] = true;
    } catch (Throwable $e) {
        $out['error'] = $e->getMessage();
    }
    echo json_encode($out);
    exit;
}

$fontFile = 'digital-7 (mono).ttf';
$fontB64 = file_exists($fontFile) ? base64_encode(file_get_contents($fontFile)) : '';
$now = (new DateTime('now', new DateTimeZone('Europe/Berlin')))->format('Y-m-d\TH:i:s');
?>
<!DOCTYPE html>
<html lang="de">
<head>
    <meta charset="utf-8">
    <title>Smart Meter – manual view</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        @font-face { font-family: 'Digital7Mono'; src: url('digital-7 (mono).ttf') format('truetype'); }
        html, body { margin: 0; background: #1a1a1a; color: #ddd; font-family: -apple-system, sans-serif; }
        .panel { display: flex; flex-wrap: wrap; gap: 12px 20px; align-items: flex-end; padding: 14px 16px; background: #262626; border-bottom: 1px solid #333; }
        .panel label { display: flex; flex-direction: column; font-size: 12px; color: #aaa; gap: 3px; }
        .panel input[type=datetime-local], .panel input[type=number] { font-size: 15px; padding: 6px; background: #1a1a1a; color: #eee; border: 1px solid #555; border-radius: 4px; }
        .panel input[type=number] { width: 9em; }
        .panel .check { flex-direction: row; align-items: center; gap: 6px; font-size: 14px; color: #ddd; }
        .panel button { font-size: 14px; padding: 7px 12px; border-radius: 4px; border: 1px solid #666; background: #3a3a3a; color: #eee; cursor: pointer; }
        .panel button:hover { background: #4a4a4a; }
        #note { width: 100%; font-size: 12px; color: #9a9; min-height: 1.2em; }
        #note.warn { color: #e0a050; }
        .readings { display: flex; gap: 12px; flex-wrap: wrap; width: 100%; }
        .meter-wrapper { display: flex; justify-content: center; padding: 16px; color: black; }  /* same as tasmota_status.php: currentColor in the SVG must be black */
        svg#meter-svg { max-width: 98vw; width: 1000px; height: auto; filter: drop-shadow(0 10px 20px rgba(0,0,0,.4)); }
        .lcd-text { font-family: 'Digital7Mono', monospace; fill: #1a1a1a; }
        .lcd-shadow { font-family: 'Digital7Mono', monospace; fill: rgba(0,0,0, <?php echo (float)$config['shadow_opacity']; ?>); }
        .lcd-label { font-family: sans-serif; font-weight: bold; fill: #2a3a2a; }
    </style>
</head>
<body>
<form class="panel" id="panel" onsubmit="return false">
    <label>Date and time (Europe/Berlin)
        <input type="datetime-local" id="dt" step="1" value="<?php echo $now; ?>">
    </label>
    <label>P (W), by hand
        <input type="number" id="p" step="any" placeholder="e.g. 138,84" inputmode="decimal">
    </label>
    <div class="readings" id="readings"></div>
    <label class="check"><input type="checkbox" id="withHead" checked> with IR reading head</label>
    <button id="dlSvg">Download SVG</button>
    <button id="dlJpg">Download JPEG</button>
    <div id="note"></div>
</form>

<div class="meter-wrapper">
    <?php echo file_exists('svg_template.xml') ? file_get_contents('svg_template.xml') : 'Error: svg_template.xml not found.'; ?>
</div>

<script src="https://cdn.jsdelivr.net/npm/jsbarcode@3.11.5/dist/JsBarcode.all.min.js"></script>
<script>
const configMetrics = <?php echo json_encode($config['metrics']); ?>;
const precKwh = <?php echo (int)$config['precision_kwh']; ?>;
const precWatt = <?php echo (int)$config['precision_watt']; ?>;
const staticBarcodeGroup = `<?php echo $config['datamatrix_group']; ?>`;
const fontB64 = "<?php echo $fontB64; ?>";
const SVG_NS = "http://www.w3.org/2000/svg";
const svgEl = document.querySelector('.meter-wrapper svg');
svgEl.id = 'meter-svg';

const isP = m => m.prefix.startsWith('16_7_0');
const readingMetrics = configMetrics.filter(m => !isP(m));
let lookup = { values: {}, meter: '' };

// ---- input fields for the readings (empty = from database)
const readingsBox = document.getElementById('readings');
readingMetrics.forEach(m => {
    const l = document.createElement('label');
    const name = m.label || m.prefix;
    l.innerHTML = `${name} (${m.unit})<input type="number" step="any" data-prefix="${m.prefix}" placeholder="from database">`;
    readingsBox.appendChild(l);
});

// ---- static parts
const mt = document.getElementById('matrixcode-target');
if (mt && staticBarcodeGroup) mt.innerHTML = staticBarcodeGroup;

function initDisplay() {
    const rowContainer = document.getElementById('dynamic-rows');
    const lcdBg = document.getElementById('rect12');
    if (!rowContainer || !lcdBg) return;
    rowContainer.innerHTML = '';
    const box = lcdBg.getBBox();
    const slotHeight = box.height / configMetrics.length;
    const paddingLeft = 10, paddingRight = 35;
    configMetrics.forEach((m, index) => {
        let fontSize = m.large ? (slotHeight * 0.82) : (slotHeight * 0.55);
        fontSize = Math.min(fontSize, m.large ? 42 : 24);
        const y = box.y + (slotHeight * index) + (slotHeight * 0.5) + (fontSize * 0.3);
        const labelSize = fontSize * 0.35, unitSize = fontSize * 0.45;
        const label = m.label || m.prefix.split('__')[0].replace(/_/g, '.');
        const g = document.createElementNS(SVG_NS, 'g');
        g.innerHTML = `
            <text x="${box.x + paddingLeft}" y="${y}" class="lcd-label" font-size="${labelSize}" fill="#2a3a2a">${label}</text>
            <text id="shd-${index}" x="${box.x + box.width - paddingRight}" y="${y}" class="lcd-shadow" font-size="${fontSize}" text-anchor="end"></text>
            <text id="val-${index}" x="${box.x + box.width - paddingRight}" y="${y}" class="lcd-text" font-size="${fontSize}" text-anchor="end">--</text>
            <text x="${box.x + box.width - (paddingRight - 5)}" y="${y}" font-family="Arial" font-size="${unitSize}" fill="#1a1a1a">${m.unit}</text>`;
        rowContainer.appendChild(g);
    });
}

const fmt = (v, unit) => {
    const prec = unit.toLowerCase() === 'kwh' ? precKwh : precWatt;
    return Number(v).toLocaleString('de-DE', { minimumFractionDigits: prec, maximumFractionDigits: prec });
};

function setMeterId(id) {
    const idEl = document.getElementById('svg-meter-id');
    if (idEl) idEl.textContent = id || '-';
    const group = document.getElementById('barcode-target');
    if (!group || !id) return;
    const tmp = document.createElementNS(SVG_NS, 'svg');
    JsBarcode(tmp, id.replace(/\s/g, ''), { format: 'CODE128', width: 1, height: 20, displayValue: false, background: 'transparent', margin: 0, flat: true });
    group.innerHTML = '';
    while (tmp.firstChild) group.appendChild(tmp.firstChild);
    const w = group.getBBox().width;
    group.setAttribute('transform', `translate(${120 - w / 2}, 0)`);
}

function render() {
    const pVal = document.getElementById('p').value;
    configMetrics.forEach((m, index) => {
        let v = null;
        if (isP(m)) {
            v = pVal === '' ? null : Number(pVal);
        } else {
            const inp = readingsBox.querySelector(`[data-prefix="${m.prefix}"]`);
            v = inp && inp.value !== '' ? Number(inp.value) : (lookup.values[m.prefix] ?? null);
        }
        const text = v === null || isNaN(v) ? '--' : fmt(v, m.unit);
        document.getElementById('val-' + index).textContent = text;
        document.getElementById('shd-' + index).textContent = text.replace(/[0-9]/g, '8');
    });
    setMeterId(lookup.meter);
    const dtv = document.getElementById('dt').value;
    const st = document.getElementById('status-text');
    st.textContent = 'LIVE';
    st.style.fill = '#2a7a2a';
    document.getElementById('last-update').textContent = dtv ? new Date(dtv).toLocaleString('de-DE') : '';
}

async function doLookup() {
    const note = document.getElementById('note');
    const dtv = document.getElementById('dt').value;
    note.className = ''; note.textContent = '';
    if (!dtv) { lookup = { values: {}, meter: '' }; render(); return; }
    try {
        const res = await fetch(location.pathname + '?lookup=1&dt=' + encodeURIComponent(dtv));
        const d = await res.json();
        if (d.ok) {
            lookup = { values: d.values, meter: d.meter };
            const ageMin = (new Date(dtv) - new Date(d.time.replace(' ', 'T'))) / 60000;
            note.textContent = 'Readings from the database: ' + d.time + (ageMin > 60 ? '' : '');
            if (ageMin > 60) { note.className = 'warn'; note.textContent += ' (older than 1 h before the chosen time)'; }
        } else {
            lookup = { values: {}, meter: '' };
            note.className = 'warn'; note.textContent = 'No database values: ' + d.error;
        }
    } catch (e) {
        lookup = { values: {}, meter: '' };
        note.className = 'warn'; note.textContent = 'Lookup failed: ' + e;
    }
    render();
}

// ---- export
function exportSvgString(withHead) {
    const clone = svgEl.cloneNode(true);
    clone.removeAttribute('id');
    clone.style.color = 'black';
    // text without its own font-family inherits the page font on screen; a standalone SVG would fall back to serif
    clone.style.fontFamily = "-apple-system, 'Helvetica Neue', Helvetica, Arial, sans-serif";
    clone.setAttribute('xmlns', SVG_NS);
    clone.setAttribute('xmlns:xlink', 'http://www.w3.org/1999/xlink');
    clone.setAttribute('width', 1000); clone.setAttribute('height', 640);
    // static picture: no animation; the Hichi label would cover the head, so it is dropped
    clone.querySelectorAll('animate').forEach(a => a.remove());
    const hichi = clone.querySelector('#animation-wrapper-hichi'); if (hichi) hichi.remove();
    if (!withHead) { const g = clone.querySelector('#ir-interface-group'); if (g) g.remove(); }
    const style = document.createElementNS(SVG_NS, 'style');
    style.textContent =
        (fontB64 ? `@font-face{font-family:'Digital7Mono';src:url(data:font/ttf;base64,${fontB64}) format('truetype');}` : '') +
        `.lcd-text{font-family:'Digital7Mono',monospace;fill:#1a1a1a}` +
        `.lcd-shadow{font-family:'Digital7Mono',monospace;fill:rgba(0,0,0,<?php echo (float)$config['shadow_opacity']; ?>)}` +
        `.lcd-label{font-family:sans-serif;font-weight:bold;fill:#2a3a2a}`;
    clone.insertBefore(style, clone.firstChild);
    return '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n' + new XMLSerializer().serializeToString(clone);
}

function stamp() {
    return (document.getElementById('dt').value || 'meter').replace(/[:T]/g, (c) => c === 'T' ? '_' : '-');
}
function download(blob, name) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}
const headSuffix = () => document.getElementById('withHead').checked ? 'with-head' : 'no-head';

document.getElementById('dlSvg').onclick = () => {
    const s = exportSvgString(document.getElementById('withHead').checked);
    download(new Blob([s], { type: 'image/svg+xml' }), `meter_${stamp()}_${headSuffix()}.svg`);
};
document.getElementById('dlJpg').onclick = () => {
    const s = exportSvgString(document.getElementById('withHead').checked);
    const img = new Image();
    img.onload = () => {
        const scale = 3, W = 1000 * scale, H = 640 * scale;
        const c = document.createElement('canvas'); c.width = W; c.height = H;
        const ctx = c.getContext('2d');
        ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, W, H);   // JPEG has no transparency
        ctx.drawImage(img, 0, 0, W, H);
        c.toBlob(b => download(b, `meter_${stamp()}_${headSuffix()}.jpg`), 'image/jpeg', 0.95);
    };
    img.onerror = () => alert('JPEG export failed (the SVG could not be rendered as an image).');
    img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(s);
};

document.getElementById('dt').addEventListener('change', doLookup);
document.getElementById('p').addEventListener('input', render);
readingsBox.addEventListener('input', render);

(document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve()).then(() => {
    initDisplay();
    doLookup();
});
</script>
</body>
</html>
