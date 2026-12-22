<?php
/*
  PW Hub client for the panel. The hub URL and the panel's token come from panel.json (written by pwhub.py setup,
  0600, outside the document root); the token never reaches the browser.
*/

declare(strict_types=1);

require_once __DIR__ . '/../store/admin.php';

function hub_url(): string
{
    return rtrim((string) (getenv('PWHUB_HUB_URL') ?: (pw_panel_settings()['hub_url'] ?? 'http://127.0.0.1:8789')), '/');
}

function hub_token(): string
{
    return trim((string) (pw_panel_settings()['hub_token'] ?? ''));
}

function hub_ready(): bool
{
    return hub_token() !== '';
}

/**
 * One call to the hub API. Always returns an array with an 'ok' key; a network failure comes back as
 * ['ok' => false, 'error' => ...] so the panel shows "hub unreachable" instead of dying.
 */
function hub_call(string $method, string $path, ?array $body = null, float $timeout = 8.0): array
{
    if (!hub_ready()) {
        return ['ok' => false, 'error' => 'no hub token in panel.json: run pwhub.py setup'];
    }
    if (!function_exists('curl_init')) {
        return hub_call_stream($method, $path, $body, $timeout);
    }
    $ch = curl_init(hub_url() . '/api/' . ltrim($path, '/'));
    $headers = ['Authorization: Bearer ' . hub_token(), 'Accept: application/json'];
    $opts = [
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_TIMEOUT_MS     => (int) ($timeout * 1000),
        CURLOPT_CONNECTTIMEOUT => 4,
        CURLOPT_CUSTOMREQUEST  => $method,
    ];
    if ($body !== null) {
        $opts[CURLOPT_POSTFIELDS] = json_encode($body, JSON_UNESCAPED_SLASHES);
        $headers[] = 'Content-Type: application/json';
    }
    $opts[CURLOPT_HTTPHEADER] = $headers;
    curl_setopt_array($ch, $opts);
    $raw  = curl_exec($ch);
    $code = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
    $err  = curl_error($ch);
    curl_close($ch);
    if ($raw === false) {
        return ['ok' => false, 'error' => 'hub unreachable: ' . $err];
    }
    $j = json_decode((string) $raw, true);
    if (!is_array($j)) {
        return ['ok' => false, 'error' => "hub answered HTTP $code with something that is not JSON"];
    }
    return $j + ['ok' => $code < 400];
}

/** The same call without the curl extension (PHP's own HTTP stream). */
function hub_call_stream(string $method, string $path, ?array $body, float $timeout): array
{
    $headers = "Authorization: Bearer " . hub_token() . "\r\nAccept: application/json\r\n";
    $opts = ['method' => $method, 'timeout' => $timeout, 'ignore_errors' => true, 'header' => $headers];
    if ($body !== null) {
        $opts['header'] .= "Content-Type: application/json\r\n";
        $opts['content'] = json_encode($body, JSON_UNESCAPED_SLASHES);
    }
    $raw = @file_get_contents(hub_url() . '/api/' . ltrim($path, '/'), false, stream_context_create(['http' => $opts]));
    if ($raw === false) {
        return ['ok' => false, 'error' => 'hub unreachable'];
    }
    $code = 0;
    foreach ($http_response_header ?? [] as $h) {
        if (preg_match('#^HTTP/\S+\s+(\d{3})#', $h, $m)) {
            $code = (int) $m[1];
        }
    }
    $j = json_decode((string) $raw, true);
    if (!is_array($j)) {
        return ['ok' => false, 'error' => "hub answered HTTP $code with something that is not JSON"];
    }
    return $j + ['ok' => $code > 0 && $code < 400];
}

/** Put a panel event on the hub's bus (kind becomes note.site.<kind>). Fire-and-forget, short timeout. */
function hub_emit(string $kind, string $text, ?string $ref = null): void
{
    if (!hub_ready() || !preg_match('/^[a-z0-9_.\-]{1,40}$/', $kind)) {
        return;
    }
    hub_call('POST', 'emit', ['kind' => 'site.' . $kind, 'text' => mb_substr($text, 0, 4000), 'ref' => $ref], 1.5);
}
