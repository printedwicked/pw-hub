<?php
/*
  Module "console" only: where the API console agent writes its conversations (one JSON file per job), so the
  panel can total today's API spend. Set console_data_dir in panel.json to the same folder as console.data_dir
  in hub-config.json. The panel only reads these files.
*/

declare(strict_types=1);

require_once __DIR__ . '/../store/admin.php';

if (!defined('CL_DATA_DIR')) {
    define('CL_DATA_DIR', rtrim((string) (pw_panel_settings()['console_data_dir'] ?? (pw_panel_data_dir() . '/console')), '/'));
}
