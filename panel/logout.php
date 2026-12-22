<?php
declare(strict_types=1);

require_once __DIR__ . '/includes/store/admin.php';

pw_require_own_network();
if (($_SERVER['REQUEST_METHOD'] ?? '') === 'POST') {
    pw_csrf_check();
    pw_admin_logout();
}
header('Location: login.php');
