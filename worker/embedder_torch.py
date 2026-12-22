#!/usr/bin/env python3
"""
PW Hub embedder, PyTorch version: the same API as embedder.py, with bge-m3 loaded through sentence-transformers
on a GPU (needs torch + sentence-transformers; keeps the model resident, ~3 GB of VRAM). Use it where Ollama
isn't available: install-worker.ps1 -Embedder -EmbedTorch installs it as embedder.py, or run it directly:
python embedder_torch.py [--bind HOST:PORT] [--allow CIDR[,CIDR...]].
"""
import ipaddress, json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _arg(flag, env, default):
    """--flag VALUE on the command line, else the environment variable, else the default."""
    if flag in sys.argv[1:-1]:
        return sys.argv[sys.argv.index(flag) + 1]
    return os.environ.get(env, default)


BIND = _arg('--bind', 'PWH_EMBED_BIND', '127.0.0.1:8798')
MODEL_ID = os.environ.get('PWH_EMBED_MODEL', 'BAAI/bge-m3')
NAME = MODEL_ID.split('/')[-1].lower()
ALLOW = [ipaddress.ip_network(x.strip(), strict=False)
         for x in _arg('--allow', 'PWH_EMBED_ALLOW', '').split(',') if x.strip()]    # peers besides loopback
LOCAL = {ipaddress.ip_address('127.0.0.1'), ipaddress.ip_address('::1')}
MAX_TEXTS, MAX_CHARS = 256, 8000

_model, _lock = None, threading.Lock()


def model():
    global _model
    with _lock:
        if _model is None:
            from sentence_transformers import SentenceTransformer
            import torch
            dev = 'cuda' if torch.cuda.is_available() else 'cpu'
            _model = SentenceTransformer(MODEL_ID, device=dev)
            if dev == 'cuda':
                _model.half()
        return _model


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
            m = model()
            return self._send(200, {'ok': True, 'model': NAME, 'device': str(m.device)})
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
            texts = json.loads(self.rfile.read(n)).get('texts') or []
            if not isinstance(texts, list) or not texts or len(texts) > MAX_TEXTS:
                return self._send(400, {'ok': False, 'error': f'texts: 1..{MAX_TEXTS} strings'})
            texts = [str(t)[:MAX_CHARS] for t in texts]
            vecs = model().encode(texts, batch_size=16, normalize_embeddings=True, convert_to_numpy=True)
            self._send(200, {'ok': True, 'model': NAME, 'dim': int(vecs.shape[1]),
                             'vectors': [[round(float(x), 6) for x in v] for v in vecs]})
        except Exception as e:
            self._send(500, {'ok': False, 'error': f'{e.__class__.__name__}: {e}'})

    def log_message(self, *a):
        pass


if __name__ == '__main__':
    host, port = BIND.rsplit(':', 1)
    srv = ThreadingHTTPServer((host.strip('[]'), int(port)), H)
    print(f'pw-hub embedder on {BIND} ({MODEL_ID}); peers: loopback'
          + ''.join(', ' + str(n) for n in ALLOW), file=sys.stderr)
    threading.Thread(target=model, daemon=True).start()   # warm the model
    srv.serve_forever()
