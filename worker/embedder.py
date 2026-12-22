#!/usr/bin/env python3
"""
PW Hub embedder (optional): bge-m3 embeddings over HTTP for the hub's router, served by Ollama
(`ollama pull bge-m3`; standard library only). POST /embed {"texts": [...]} -> {"model": "bge-m3", "vectors": [...]}.
Listens on loopback only unless given --bind and --allow. Env: PWH_OLLAMA (http://127.0.0.1:11434),
PWH_EMBED_OLLAMA_MODEL (bge-m3), PWH_EMBED_KEEP (30m). When Ollama is down it answers 503 and the hub uses its
built-in hashed vectors, as it does without an embedder. embedder_torch.py is the PyTorch version.
"""
import ipaddress, json, math, os, socket, sys, threading, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _arg(flag, env, default):
    """--flag VALUE on the command line, else the environment variable, else the default."""
    if flag in sys.argv[1:-1]:
        return sys.argv[sys.argv.index(flag) + 1]
    return os.environ.get(env, default)


BIND = _arg('--bind', 'PWH_EMBED_BIND', '127.0.0.1:8798')
OLLAMA = os.environ.get('PWH_OLLAMA', 'http://127.0.0.1:11434').rstrip('/')
MODEL = os.environ.get('PWH_EMBED_OLLAMA_MODEL', 'bge-m3')
KEEP = os.environ.get('PWH_EMBED_KEEP', '30m')
NAME = MODEL.split(':', 1)[0]      # the hub files vectors under this name, so it must follow the model
ALLOW = [ipaddress.ip_network(x.strip(), strict=False)
         for x in _arg('--allow', 'PWH_EMBED_ALLOW', '').split(',') if x.strip()]    # peers besides loopback
LOCAL = {ipaddress.ip_address('127.0.0.1'), ipaddress.ip_address('::1')}
MAX_TEXTS, MAX_CHARS, CHUNK = 256, 8000, 32
UNREACHABLE = (urllib.error.URLError, ConnectionError, TimeoutError, socket.timeout)  # URLError covers HTTPError


def _ollama(path, body=None, timeout=120):
    req = urllib.request.Request(OLLAMA + path,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b'{}')


def embed(texts):
    """L2-normalised bge-m3 vectors, CHUNK texts per Ollama call."""
    out = []
    for i in range(0, len(texts), CHUNK):
        res = _ollama('/api/embed', {'model': MODEL, 'input': texts[i:i + CHUNK],
                                     'keep_alive': KEEP, 'truncate': True})
        for v in res['embeddings']:
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([round(x / n, 6) for x in v])
    return out


def _warm():
    """Load the model once at start, so the first router call after a boot isn't the one that waits for it."""
    try:
        embed(['warm-up'])
    except Exception as e:
        print(f'warm-up failed (Ollama not up yet?): {e}', file=sys.stderr)


class H(BaseHTTPRequestHandler):
    def _ok_peer(self):
        ip = ipaddress.ip_address(self.client_address[0].split('%')[0])
        if getattr(ip, 'ipv4_mapped', None):
            ip = ip.ipv4_mapped
        return ip in LOCAL or any(ip in n for n in ALLOW if n.version == ip.version)

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if not self._ok_peer():
            return self._send(403, {'ok': False})
        if self.path == '/health':
            try:
                _ollama('/api/version', timeout=5)
                return self._send(200, {'ok': True, 'model': NAME, 'device': 'ollama'})
            except Exception as e:
                return self._send(503, {'ok': False, 'model': NAME, 'error': f'ollama: {e}'})
        self._send(404, {'ok': False})

    def do_POST(self):
        if not self._ok_peer():
            return self._send(403, {'ok': False})
        if self.path != '/embed':
            return self._send(404, {'ok': False})
        try:
            n = int(self.headers.get('Content-Length', '0'))
            if n > 4_000_000:
                return self._send(413, {'ok': False, 'error': 'too large'})
            body = json.loads(self.rfile.read(n))
            texts = (body.get('texts') if isinstance(body, dict) else None) or []
            if not isinstance(texts, list) or not texts or len(texts) > MAX_TEXTS:
                return self._send(400, {'ok': False, 'error': f'texts: 1..{MAX_TEXTS} strings'})
        except ValueError:
            return self._send(400, {'ok': False, 'error': 'body: JSON {"texts": [...]}'})
        try:
            vecs = embed([str(t)[:MAX_CHARS] for t in texts])
            if len(vecs) != len(texts):
                return self._send(503, {'ok': False, 'error': f'ollama returned {len(vecs)} of {len(texts)} vectors'})
            self._send(200, {'ok': True, 'model': NAME, 'dim': len(vecs[0]), 'vectors': vecs})
        except UNREACHABLE as e:
            self._send(503, {'ok': False, 'error': f'ollama unavailable: {e}'})
        except Exception as e:
            self._send(500, {'ok': False, 'error': f'{e.__class__.__name__}: {e}'})

    def log_message(self, *a):
        pass


if __name__ == '__main__':
    host, port = BIND.rsplit(':', 1)
    srv = ThreadingHTTPServer((host.strip('[]'), int(port)), H)
    print(f'pw-hub embedder on {BIND} (ollama {MODEL} at {OLLAMA}, keep {KEEP}); peers: loopback'
          + ''.join(', ' + str(n) for n in ALLOW), file=sys.stderr)
    threading.Thread(target=_warm, daemon=True).start()
    srv.serve_forever()
