<?php
/*
  PW Hub panel: login, CSRF and the network gate for a standalone install.

  Same functions the panel calls (pw_require_own_network, pw_admin_require, pw_admin_logged_in, pw_csrf_token,
  pw_admin_log), backed by one settings file the setup wizard writes:

    <PWHUB_PANEL_DATA>/panel.json   (0600; default: ../data/panel next to the document root)
      admin_hash      pbkdf2_sha256$<iterations>$<salt b64>$<hash b64>, or a PHP password_hash() value
      hub_url         http://127.0.0.1:8789 (docker: http://hub:8789)
      hub_token       the panel's hub client token (scopes read,dispatch,resolve,ingest)
      allow_networks  CIDRs that may reach the panel at all (default: loopback and private ranges)

  Login lockout: 5 wrong passwords within 15 minutes lock that address (an IPv6 /64) out for 15 minutes.
  The session cookie is HttpOnly, SameSite=Strict, and Secure when the request came over HTTPS.
*/

declare(strict_types=1);

const PWH_LOCK_TRIES = 5;
const PWH_LOCK_WINDOW = 900;
const PWH_LOCK_FOR = 900;

function pw_panel_data_dir(): string
{
    $d = getenv('PWHUB_PANEL_DATA');
    if (!$d) {
        $d = dirname((string) ($_SERVER['DOCUMENT_ROOT'] ?? __DIR__ . '/../..')) . '/data/panel';
    }
    return rtrim($d, '/');
}

function pw_panel_settings(): array
{
    static $s = null;
    if ($s === null) {
        $f = pw_panel_data_dir() . '/panel.json';
        $j = is_file($f) ? json_decode((string) file_get_contents($f), true) : null;
        $s = is_array($j) ? $j : [];
    }
    return $s;
}

/**
 * The browser's address: REMOTE_ADDR, or, when the request came through a reverse proxy listed in panel.json
 * trusted_proxies (default: none), the last X-Forwarded-For hop that proxy added. Used by the network gate and as
 * the lockout key, so a proxy in front never puts every visitor in one lockout bucket.
 */
function pw_admin_client_ip(): string
{
    static $ip = null;
    if ($ip !== null) {
        return $ip;
    }
    $ip = (string) ($_SERVER['REMOTE_ADDR'] ?? '');
    $xff = (string) ($_SERVER['HTTP_X_FORWARDED_FOR'] ?? '');
    if ($ip !== '' && $xff !== '') {
        foreach ((array) (pw_panel_settings()['trusted_proxies'] ?? []) as $n) {
            if (pw_ip_in_cidr($ip, (string) $n)) {
                $hops = array_values(array_filter(array_map('trim', explode(',', $xff))));
                $last = (string) end($hops);
                if (filter_var($last, FILTER_VALIDATE_IP)) {
                    $ip = $last;
                }
                break;
            }
        }
    }
    return $ip;
}

function sec_client_ip(): string
{
    return pw_admin_client_ip();
}

function pw_ip_in_cidr(string $ip, string $cidr): bool
{
    if (!str_contains($cidr, '/')) {
        $cidr .= str_contains($cidr, ':') ? '/128' : '/32';
    }
    [$net, $bits] = explode('/', $cidr, 2);
    $a = @inet_pton($ip);
    $b = @inet_pton($net);
    if ($a === false || $b === false || strlen($a) !== strlen($b)) {
        return false;
    }
    $bits = (int) $bits;
    $bytes = intdiv($bits, 8);
    if (substr($a, 0, $bytes) !== substr($b, 0, $bytes)) {
        return false;
    }
    $rem = $bits % 8;
    if ($rem === 0) {
        return true;
    }
    $mask = chr((0xff << (8 - $rem)) & 0xff);
    return (($a[$bytes] & $mask) === ($b[$bytes] & $mask));
}

function pw_require_own_network(bool $json = false): void
{
    // DNS rebinding: a page that resolves its own name to 127.0.0.1 still sends its own Host header
    $hosts = pw_panel_settings()['allowed_hosts'] ?? null;
    if (is_array($hosts) && !in_array(strtolower((string) ($_SERVER['HTTP_HOST'] ?? '')), array_map('strtolower', $hosts), true)) {
        http_response_code(404);
        echo $json ? '{"ok":false,"error":"not found"}' : 'Not found';
        exit;
    }
    $nets = pw_panel_settings()['allow_networks'] ?? ['127.0.0.0/8', '::1/128'];    // loopback unless panel.json says more
    $ip = pw_admin_client_ip();
    foreach ((array) $nets as $n) {
        if ($ip !== '' && pw_ip_in_cidr($ip, (string) $n)) {
            return;
        }
    }
    http_response_code(404);
    if ($json) {
        header('Content-Type: application/json');
        echo '{"ok":false,"error":"not found"}';
    } else {
        echo 'Not found';
    }
    exit;
}

function pw_admin_session(): void
{
    if (session_status() === PHP_SESSION_ACTIVE) {
        return;
    }
    $https = ($_SERVER['HTTPS'] ?? '') !== '' && $_SERVER['HTTPS'] !== 'off';
    if (!$https && ($_SERVER['HTTP_X_FORWARDED_PROTO'] ?? '') === 'https') {
        // only a reverse proxy listed in panel.json trusted_proxies may say the browser used HTTPS
        foreach ((array) (pw_panel_settings()['trusted_proxies'] ?? []) as $n) {
            $https = $https || pw_ip_in_cidr(pw_admin_client_ip(), (string) $n);
        }
    }
    session_name('pwhub');
    session_set_cookie_params(['lifetime' => 0, 'path' => '/', 'secure' => $https, 'httponly' => true,
                               'samesite' => 'Strict']);
    session_start();
}

function pw_admin_logged_in(): bool
{
    pw_admin_session();
    return !empty($_SESSION['pw_admin']);
}

function pw_admin_require(): void
{
    if (!pw_admin_logged_in()) {
        header('Location: login.php?next=' . rawurlencode((string) ($_SERVER['REQUEST_URI'] ?? '/')));
        exit;
    }
}

function pw_csrf_token(): string
{
    pw_admin_session();
    $_SESSION['pw_csrf'] ??= bin2hex(random_bytes(32));
    return $_SESSION['pw_csrf'];
}

function pw_csrf_check(): void
{
    pw_admin_session();
    $sent = (string) ($_POST['csrf'] ?? '');
    if ($sent === '' || !hash_equals((string) ($_SESSION['pw_csrf'] ?? ''), $sent)) {
        http_response_code(400);
        exit('Bad or missing form token. Go back, reload the page, and try again.');
    }
}

/* ------------------------------------------------------------------ lockout */

function pw_lock_key(string $ip): string
{
    $bin = @inet_pton($ip);
    if ($bin !== false && strlen($bin) === 16) {
        $bin = substr($bin, 0, 8);                 // an IPv6 /64 is one address here
    }
    return hash('sha256', $bin === false ? $ip : $bin);
}

/** @return array{0: resource, 1: array} */
function pw_lock_open(string $ip): array
{
    $dir = pw_panel_data_dir() . '/lockout';
    if (!is_dir($dir)) {
        @mkdir($dir, 0700, true);
    }
    $fh = fopen($dir . '/' . pw_lock_key($ip) . '.json', 'c+');
    if ($fh === false) {
        throw new RuntimeException('lockout state is not writable');
    }
    flock($fh, LOCK_EX);
    $j = json_decode((string) stream_get_contents($fh), true);
    $st = is_array($j) ? $j : [];
    $now = time();
    $st['fails'] = array_values(array_filter((array) ($st['fails'] ?? []), static fn($t) => $t > $now - PWH_LOCK_WINDOW));
    return [$fh, $st];
}

function pw_lock_save($fh, array $st): void
{
    ftruncate($fh, 0);
    rewind($fh);
    fwrite($fh, json_encode($st));
    fflush($fh);
    flock($fh, LOCK_UN);
    fclose($fh);
}

/** Seconds this address is still locked out for, 0 if it may try. */
function pw_admin_locked_for(): int
{
    [$fh, $st] = pw_lock_open(pw_admin_client_ip());
    $left = max(0, (int) ($st['until'] ?? 0) - time());
    flock($fh, LOCK_UN);
    fclose($fh);
    return $left;
}

function pw_password_ok(string $password, string $stored): bool
{
    if (str_starts_with($stored, 'pbkdf2_sha256$')) {
        $p = explode('$', $stored);
        if (count($p) !== 4 || (int) $p[1] < 100000) {
            return false;
        }
        $calc = hash_pbkdf2('sha256', $password, (string) base64_decode($p[2], true), (int) $p[1], 32, true);
        return hash_equals((string) base64_decode($p[3], true), $calc);
    }
    return $stored !== '' && password_verify($password, $stored);
}

function pw_admin_login(string $password): bool
{
    pw_admin_session();
    $stored = (string) (pw_panel_settings()['admin_hash'] ?? '');
    if ($stored === '') {
        error_log('[pw-hub panel] no admin_hash in panel.json: run pwhub.py setup; login refused');
        return false;
    }
    [$fh, $st] = pw_lock_open(pw_admin_client_ip());
    if ((int) ($st['until'] ?? 0) > time()) {
        pw_lock_save($fh, $st);
        return false;
    }
    $ok = pw_password_ok($password, $stored);
    if ($ok) {
        $st = ['fails' => []];
    } else {
        $st['fails'][] = time();
        if (count($st['fails']) >= PWH_LOCK_TRIES) {
            $st['until'] = time() + PWH_LOCK_FOR;
            $st['fails'] = [];
        }
    }
    pw_lock_save($fh, $st);
    if (!$ok) {
        usleep(400000);
        pw_admin_log(null, 'login.failed', []);
        return false;
    }
    session_regenerate_id(true);
    $_SESSION['pw_admin'] = 1;
    pw_admin_log(null, 'login', []);
    return true;
}

function pw_admin_logout(): void
{
    pw_admin_session();
    $_SESSION = [];
    session_destroy();
}

/** One line in <data>/admin.log (JSON). Never throws. */
function pw_admin_log(?int $id, string $action, array $detail = []): void
{
    $line = json_encode(['at' => gmdate('c'), 'action' => $action, 'ref' => $id, 'detail' => $detail,
                         'ip' => pw_admin_client_ip()], JSON_UNESCAPED_SLASHES);
    @file_put_contents(pw_panel_data_dir() . '/admin.log', $line . "\n", FILE_APPEND | LOCK_EX);
}
