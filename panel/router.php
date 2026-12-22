<?php
/*
  Router for PHP's built-in server (`php -S 127.0.0.1:8790 -t panel panel/router.php`, and the Docker panel service).
  Serves the panel's own files and nothing else: includes/, dotfiles and config files are never served.
*/
$path = rawurldecode((string) parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH));
// The panel needs mbstring (api.php trims answers with mb_substr). Without it, say so on every page and in
// api.php's JSON, before anything half-works (an Approve that fails with "not JSON").
if (!extension_loaded('mbstring')) {
    $msg = 'The panel needs the PHP mbstring extension, which this PHP does not load. Install or enable it '
         . '(Debian/Ubuntu: sudo apt install php-mbstring; Windows: uncomment extension=mbstring in php.ini), '
         . 'then restart the panel (pwhub.py stop, pwhub.py start).';
    http_response_code(500);
    if ($path === '/api.php') {
        header('Content-Type: application/json; charset=utf-8');
        echo json_encode(['ok' => false, 'error' => $msg]);
    } else {
        header('Content-Type: text/plain; charset=utf-8');
        echo $msg, "\n";
    }
    return true;
}
if ($path === '' || $path === '/') {
    require __DIR__ . '/index.php';
    return true;
}
if (str_contains($path, '..') || preg_match('#(^|/)(\.|includes/|panel-config)#', $path)) {
    http_response_code(404);
    echo 'Not found';
    return true;
}
$allowed = ['/index.php', '/api.php', '/login.php', '/logout.php'];
if (in_array($path, $allowed, true)) {
    require __DIR__ . $path;
    return true;
}
if (preg_match('#^/(fonts/[a-z0-9\-]+\.woff2|(cp[a-z\-]*|map|net)\.(css|js))$#', $path) && is_file(__DIR__ . $path)) {
    return false;                      // a static asset: the built-in server sends it
}
http_response_code(404);
echo 'Not found';
return true;
