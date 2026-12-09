<?php
// Copy to config.php (gitignored). settings.php rewrites this file when you save there.
return array (
  'protocol' => 'http',
  'host' => '<tasmota-ip>',                 // the Tasmota IR reader
  'endpoint' => '/cm?cmnd=Status%200',
  'shadow_opacity' => 0.0,
  'precision_kwh' => 3,
  'precision_watt' => 2,
  'metrics' => array (
    array ('prefix' => '1_8_0__Bezug_Gesamt', 'label' => '1.8.0', 'unit' => 'kWh', 'large' => true),
    array ('prefix' => '1_8_1__Bezug_HT',     'label' => '1.8.1', 'unit' => 'kWh', 'large' => false),
    array ('prefix' => '1_8_2__Bezug_NT',     'label' => '1.8.2', 'unit' => 'kWh', 'large' => false),
    array ('prefix' => '16_7_0',              'label' => 'P',     'unit' => 'W',   'large' => true),
  ),
  'show_config_time' => false,
  'refresh_rate' => 10,
  // The DataMatrix code of the meter's type plate: paste its text in settings.php, which generates the group.
  'datamatrix_raw' => '',
  'datamatrix_group' => '',
);
