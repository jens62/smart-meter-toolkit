<?php
/**
 * Shared database lookup for tasmota_manual.php and tasmota_photo.php.
 * meter_lookup($config, '2026-12-09T14:30:00') -> ['ok' => bool, 'values' => [prefix => float], 'meter' => string,
 *   'time' => 'Y-m-d H:i:s' (Europe/Berlin, time of the reading found) | null, 'error' => string | null]
 * The reading is the last one at or before the given local time (Europe/Berlin). All metrics of config.php
 * (including P, 16_7_0) are read from the columns SML_<prefix> of tasmota_DB2090_SENSOR that exist.
 * Database access: manual_db.php (read-only user, see create_meterview_user.sql and manual_db.example.php).
 */

function decodeMeterNumber($hex) {
    if (empty($hex) || strlen($hex) < 20) return "";
    $sparte = hexdec(substr($hex, 2, 2));
    $hersteller = hex2bin(substr($hex, 4, 6));
    $block = str_pad(hexdec(substr($hex, 10, 2)), 2, "0", STR_PAD_LEFT);
    $fabNumPadded = str_pad((string)hexdec(substr($hex, 12)), 8, "0", STR_PAD_LEFT);
    return $sparte . " " . $hersteller . " " . $block . " " . substr($fabNumPadded, 0, 4) . " " . substr($fabNumPadded, 4, 4);
}

function meter_lookup(array $config, $dtString) {
    $out = ['ok' => false, 'values' => [], 'meter' => '', 'time' => null, 'error' => null];
    try {
        $dbcfg = @include(__DIR__ . '/manual_db.php');
        if (!is_array($dbcfg)) throw new Exception('manual_db.php missing: enter the values by hand');
        $tz = new DateTimeZone('Europe/Berlin');
        $dt = DateTime::createFromFormat('Y-m-d\TH:i:s', $dtString, $tz)
           ?: DateTime::createFromFormat('Y-m-d\TH:i', $dtString, $tz);
        if (!$dt) throw new Exception('invalid date/time');
        $dt->setTimezone(new DateTimeZone('UTC'));
        $db = new mysqli($dbcfg['host'], $dbcfg['user'], $dbcfg['password'], $dbcfg['database']);
        $db->set_charset('utf8mb4');
        $table = 'tasmota_DB2090_SENSOR';
        $cols = [];
        foreach ($config['metrics'] as $m) {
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
        $out['time'] = $t->setTimezone($tz)->format('Y-m-d H:i:s');
        $out['meter'] = decodeMeterNumber($row['meter_hex'] ?? '');
        foreach ($cols as $p => $c) if (array_key_exists($p, $row) && $row[$p] !== null) $out['values'][$p] = (float)$row[$p];
        $out['ok'] = true;
    } catch (Throwable $e) {
        $out['error'] = $e->getMessage();
    }
    return $out;
}
