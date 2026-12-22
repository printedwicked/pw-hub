<?php
/* PW Hub panel sign-in. One admin password (pwhub.py setup prints it once); 5 wrong tries in 15 minutes lock the address out. */

declare(strict_types=1);

require_once __DIR__ . '/includes/store/admin.php';

pw_require_own_network();
header('Cache-Control: no-store');
header('X-Frame-Options: DENY');
header("Content-Security-Policy: default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'");

$h = static fn($s) => htmlspecialchars((string) $s, ENT_QUOTES, 'UTF-8');
$next = (string) ($_GET['next'] ?? $_POST['next'] ?? './');
if (!preg_match('#^/(?!/)[^\s\\\\]*$#', $next) && $next !== './') {
    $next = './';                                   // same-site paths only: never an open redirect
}
$msg = '';
if (($_SERVER['REQUEST_METHOD'] ?? '') === 'POST') {
    pw_csrf_check();
    $wait = pw_admin_locked_for();
    if ($wait > 0) {
        $msg = 'Too many wrong passwords. Try again in ' . (int) ceil($wait / 60) . ' minute(s).';
    } elseif (pw_admin_login((string) ($_POST['password'] ?? ''))) {
        header('Location: ' . $next);
        exit;
    } else {
        $wait = pw_admin_locked_for();
        $msg = $wait > 0 ? 'Too many wrong passwords. Try again in ' . (int) ceil($wait / 60) . ' minute(s).'
                         : 'Wrong password.';
    }
}
$csrf = pw_csrf_token();
?><!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Sign in · PW Hub</title>
<style>
  body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #0a0a0b; color: #e8e6e3;
         font: 16px/1.4 system-ui, sans-serif; }
  form { width: min(92vw, 340px); padding: 28px; border: 1px solid #2a2a2e; border-radius: 10px; background: #121214; }
  h1 { font-size: 20px; margin: 0 0 18px; letter-spacing: .02em; }
  input { width: 100%; box-sizing: border-box; padding: 10px 12px; margin: 6px 0 14px; border-radius: 6px;
          border: 1px solid #3a3a40; background: #0a0a0b; color: inherit; font-size: 16px; }
  button { width: 100%; padding: 10px; border: 0; border-radius: 6px; background: #d9ff3f; color: #0a0a0b;
           font-weight: 600; font-size: 16px; cursor: pointer; }
  .msg { color: #ff8a7a; margin: 0 0 12px; }
</style>
</head>
<body>
<form method="post" action="login.php">
  <h1>PW Hub</h1>
  <?php if ($msg !== ''): ?><p class="msg" role="alert"><?= $h($msg) ?></p><?php endif; ?>
  <label for="pw">Admin password</label>
  <input id="pw" name="password" type="password" autocomplete="current-password" required autofocus>
  <input type="hidden" name="csrf" value="<?= $h($csrf) ?>">
  <input type="hidden" name="next" value="<?= $h($next) ?>">
  <button type="submit">Sign in</button>
</form>
</body>
</html>
