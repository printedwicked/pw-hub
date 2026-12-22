#!/usr/bin/env python3
"""
PW Hub inventory (module inventory): a read-only snapshot of this machine for the infra ledger's drift view:
listeners, firewall rules, containers, services, and optionally reverse-proxy sites and DNS records.
Run as root from a timer; writes JSON under <data dir>/inventory that the hub reads.
"""
import ipaddress, json, os, re, socket, stat, subprocess, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hubconf  # noqa: E402

ON = hubconf.module('inventory')
OUT = os.environ.get('PWH_INVENTORY_DIR') or os.path.join(hubconf.DATA_DIR, 'inventory')
HOST = os.environ.get('PWH_INVENTORY_HOST') or hubconf.INFRA_HOST
HOST_RE = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}')


def _config_owned_by_root():
    try:
        return os.stat(hubconf.CONFIG_PATH).st_uid == 0
    except (OSError, AttributeError):
        return False


CONFIG_TRUSTED = _config_owned_by_root()
SKIPPED = []          # config paths not read because the config file is not root's (logged by main)


def _root_path(var, key):
    """A path inventory.py reads as root: from the environment, or from hub-config.json when root owns that file."""
    if os.environ.get(var):
        return os.environ[var]
    v = str(hubconf.get(key) or '')
    if v and not CONFIG_TRUSTED:
        SKIPPED.append(key)
        return ''
    return v


CADDY_SITES = _root_path('PWH_INVENTORY_CADDY_SITES', 'infra.caddy_sites_dir')
ENV_FILE = _root_path('PWH_INVENTORY_CF_TOKEN_FILE', 'infra.cloudflare_token_file')
RANK = {'public': 3, 'vpn': 2, 'docker': 1, 'local': 0}
# the VPN / the VPN's own address ranges (CGNAT 100.64.0.0/10 and its IPv6 ULA): the same for every tailnet
VPN_NETS = (ipaddress.ip_network('100.64.0.0/10'), ipaddress.ip_network('fd7a:115c:a1e0::/48'))


def sh(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ''


def sh_ok(*cmd):
    """(stdout, True) when the command ran and exited 0; ('', False) otherwise."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return (r.stdout, True) if r.returncode == 0 else ('', False)
    except (OSError, subprocess.TimeoutExpired):
        return '', False


def exposure(addr, iface=''):
    if iface.startswith('tailscale'):
        return 'vpn'
    a = addr.strip('[]').split('%')[0]
    if a in ('*', '0.0.0.0', '::', ''):
        return 'public'
    try:
        ip = ipaddress.ip_address(a)
    except ValueError:
        return 'public'
    if ip.is_loopback:
        return 'local'
    if any(ip in n for n in VPN_NETS):
        return 'vpn'
    if ip.is_private:
        return 'docker' if ip in ipaddress.ip_network('172.16.0.0/12') else 'local'
    return 'public'


def listeners():
    ports = {}
    for line in sh('ss', '-H', '-tulpn').splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        proto = 'udp' if f[0].startswith('udp') else 'tcp'
        if proto == 'tcp' and f[1] != 'LISTEN':
            continue
        local = f[4]
        addr, _, port = local.rpartition(':')
        if not port.isdigit() or (proto == 'udp' and port in ('68', '546')):   # DHCP client noise
            continue
        iface = addr.split('%', 1)[1] if '%' in addr else ''
        procs = sorted(set(re.findall(r'\("([^"]+)"', line)))
        p = ports.setdefault(f'{proto}/{port}', {'addrs': set(), 'procs': set(), 'exp': 'local'})
        p['addrs'].add(addr)
        p['procs'].update(procs)
        e = exposure(addr, iface)
        if RANK[e] > RANK[p['exp']]:
            p['exp'] = e
    return [{'kind': 'port', 'name': k, 'exposure': v['exp'],
             'detail': {'addrs': sorted(v['addrs']), 'procs': sorted(v['procs'])}} for k, v in sorted(ports.items())]


def ufw_rules():
    out = {}
    for line in sh('ufw', 'status').splitlines():
        m = re.match(r'^(\S+?)(?:\s+\(v6\))?(?:\s+on\s+(\S+))?\s+(ALLOW|DENY|REJECT|LIMIT)(?:\s+IN)?\s+(.+?)\s*(?:#\s*(.*))?$', line)
        if not m:
            continue
        to, iface, action, frm, comment = m.groups()
        frm = re.sub(r'\s*\(v6\)', '', frm).strip()
        pm = re.fullmatch(r'(\d+(?::\d+)?)(?:/(tcp|udp))?', to)
        if not pm:
            continue
        port = pm.group(1).replace(':', '-')
        names = [f'{pm.group(2)}/{port}'] if pm.group(2) else [f'any/{port}']
        for n in names:
            key = (n, iface or '', frm)
            if key in out:
                continue
            exp = 'vpn' if (iface or '').startswith('tailscale') else ('public' if frm == 'Anywhere' else exposure(frm.split('/')[0]))
            out[key] = {'kind': 'ufw', 'name': n, 'exposure': exp,
                        'detail': {'action': action, 'from': frm, 'iface': iface or '', 'comment': comment or ''}}
    merged = {}
    for v in out.values():          # one entry per port name; several sources become a list
        m = merged.setdefault(v['name'], {**v, 'detail': {**v['detail'], 'sources': []}})
        m['detail']['sources'].append({k: v['detail'][k] for k in ('action', 'from', 'iface', 'comment')})
        if RANK[v['exposure']] > RANK[m['exposure']]:
            m['exposure'] = v['exposure']
        if v['detail']['comment'] and not m['detail']['comment']:
            m['detail']['comment'] = v['detail']['comment']
    return list(merged.values())


def containers():
    items = []
    for line in sh('docker', 'ps', '--format', '{{json .}}').splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        ports = d.get('Ports', '')
        exp = 'public' if re.search(r'(0\.0\.0\.0|\[::\]):\d+->', ports) else ('vpn' if '100.64.' in ports else
                                                                                ('local' if '127.0.0.1' in ports else ''))
        items.append({'kind': 'container', 'name': d.get('Names', '?'), 'exposure': exp,
                      'detail': {'image': d.get('Image', ''), 'status': d.get('Status', ''), 'ports': ports[:600]}})
    return items


def services():
    items = []
    for line in sh('systemctl', 'list-units', '--type=service', '--state=running', '--no-legend', '--plain').splitlines():
        unit = line.split(None, 1)[0] if line.strip() else ''
        if not unit.endswith('.service') or not os.path.exists('/etc/systemd/system/' + unit):
            continue
        desc = line.split(None, 4)[4] if len(line.split(None, 4)) > 4 else ''
        items.append({'kind': 'service', 'name': unit[:-8], 'exposure': '', 'detail': {'description': desc[:200]}})
    return items


def health():
    """Up or down for the control panel's Status LEDs every systemd service and timer
    systemd knows (running or not, ours or Ubuntu's) and every docker container, stopped ones too.
    The hub joins it with the ledger's service:/container: keys; a unit missing here is 'not found'."""
    units = {}
    names = []
    listed, units_ok = sh_ok('systemctl', 'list-units', '--all', '--type=service,timer,socket', '--no-legend', '--plain')
    for line in listed.splitlines():
        u = line.split(None, 1)[0] if line.strip() else ''
        if u.endswith(('.service', '.timer')):
            names.append(u)
    for f in os.listdir('/etc/systemd/system') if os.path.isdir('/etc/systemd/system') else []:
        if f.endswith(('.service', '.timer', '.socket')) and '@' not in f and f not in names:
            names.append(f)                    # installed but not loaded (disabled, never started)
    for i in range(0, len(names), 200):
        block = {}
        for line in sh('systemctl', 'show', '-p', 'Id,Names,LoadState,ActiveState,SubState,Type,Result,StateChangeTimestamp',
                       *names[i:i + 200]).splitlines() + ['']:
            if not line.strip():
                # an alias (Names) answers for the real unit, so a ledger key may use either name
                for nm in ([block['Id']] + block.get('Names', '').split()) if block.get('Id') else []:
                    units[nm] = {'load': block.get('LoadState', ''), 'active': block.get('ActiveState', ''),
                                 'sub': block.get('SubState', ''), 'type': block.get('Type', ''),
                                 'result': block.get('Result', ''), 'since': block.get('StateChangeTimestamp', '')}
                block = {}
                continue
            k, _, v = line.partition('=')
            block[k] = v.strip()
    ctrs = {}
    listed, ctrs_ok = sh_ok('docker', 'ps', '-a', '--format', '{{json .}}')
    for line in listed.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        st = d.get('Status', '')
        # the compose project lets the hub tell a compose stack recorded as service:<name> from a real unit
        proj = re.search(r'(?:^|,)com\.docker\.compose\.project=([^,]+)', d.get('Labels', '') or '')
        ctrs[d.get('Names', '?')] = {'state': d.get('State', ''), 'status': st[:120],
                                     'project': proj.group(1)[:120] if proj else '',
                                     'health': next((h for h in ('unhealthy', 'healthy', 'starting') if f'({h})' in st
                                                     or f'(health: {h})' in st), '')}
    # *_ok False = that collector could not run: the hub shows grey (unknown), never red
    return {'collected': time.time(), 'units_ok': units_ok and bool(units), 'units': units,
            'containers_ok': ctrs_ok, 'containers': ctrs}


def vhosts():
    items = {}
    if not CADDY_SITES or not os.path.isdir(CADDY_SITES):
        return []
    for f in sorted(os.listdir(CADDY_SITES)):
        if not f.endswith('.caddy'):          # skips .pre-*, .staged, .tmpl backups
            continue
        depth, current = 0, []
        for raw in open(os.path.join(CADDY_SITES, f), encoding='utf-8', errors='replace'):
            line = raw.split('#', 1)[0].strip()
            if not line:
                continue
            if depth == 0 and line.endswith('{') and not line.startswith('('):
                addrs = [a.strip().rstrip(',') for a in line[:-1].replace(',', ' ').split() if a.strip()]
                current = []
                for a in addrs:
                    host = re.sub(r'^https?://', '', a).split('/')[0].lower()
                    if not host or host.startswith(':'):
                        continue
                    # single-label names (home) and .vpn / 100.64.x addresses only resolve on the VPN
                    exp = 'vpn' if (host.endswith('.vpn') or host.startswith('100.') or '.' not in host) else 'public'
                    it = items.setdefault(host, {'kind': 'vhost', 'name': host, 'exposure': exp,
                                                 'detail': {'file': f, 'upstreams': []}})
                    current.append(it)
            elif current and 'reverse_proxy' in line:
                ups = [u for u in line.split()[1:] if re.search(r'[:.]\d|localhost|host\.docker', u) and not u.startswith('{')]
                for it in current:
                    for u in ups:
                        if u not in it['detail']['upstreams']:
                            it['detail']['upstreams'].append(u)
            depth += line.count('{') - line.count('}')
            if depth <= 0:
                depth, current = 0, []
    return list(items.values())


def cloudflare_dns():
    """Only with infra.cloudflare_token_file: an env file with a CF_API_TOKEN= line, or a file holding the token alone."""
    tok = ''
    if ENV_FILE and os.path.isfile(ENV_FILE):
        lines = open(ENV_FILE, encoding='utf-8').read().splitlines()
        for line in lines:
            if line.startswith('CF_API_TOKEN='):
                tok = line.split('=', 1)[1].strip()
        if not tok and len([x for x in lines if x.strip()]) == 1 and '=' not in lines[0]:
            tok = lines[0].strip()
    if not tok:
        return None

    def get(path):
        req = urllib.request.Request('https://api.cloudflare.com/client/v4' + path,
                                     headers={'Authorization': 'Bearer ' + tok})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())

    items = []
    for z in get('/zones?per_page=50').get('result', []):
        page = 1
        while page < 20:
            d = get(f"/zones/{z['id']}/dns_records?per_page=100&page={page}")
            for rec in d.get('result', []):
                items.append({'kind': 'dns', 'host': z['name'], 'name': f"{rec['name']}/{rec['type']}".lower(),
                              'exposure': 'public',
                              'detail': {'content': str(rec.get('content', ''))[:300], 'proxied': rec.get('proxied'),
                                         'comment': rec.get('comment') or ''}})
            info = d.get('result_info') or {}
            if page >= (info.get('total_pages') or 1):
                break
            page += 1
    return items


def write_output(out_dir, host, data):
    """<out_dir>/<host>.json, atomically and without following a symlink on the way (this runs as root): the
    directory is opened with O_NOFOLLOW and every step after that is relative to that descriptor, so swapping the
    directory for a symlink afterwards changes nothing."""
    if not HOST_RE.fullmatch(host or ''):
        raise ValueError(f'host name {host!r} is not [a-z0-9][a-z0-9._-]{{0,63}}')
    os.makedirs(out_dir, exist_ok=True)
    st = os.lstat(out_dir)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ValueError(f'{out_dir} is a symlink or not a directory')
    tmp_name, target_name = f'.{host}.json.tmp', f'{host}.json'
    nofollow = getattr(os, 'O_NOFOLLOW', 0)
    use_fd = os.open in os.supports_dir_fd and hasattr(os, 'O_DIRECTORY')
    dfd = os.open(out_dir, os.O_RDONLY | os.O_DIRECTORY | nofollow) if use_fd else None
    at = (lambda name: name) if use_fd else (lambda name: os.path.join(out_dir, name))
    try:
        for name in (tmp_name, target_name):
            try:
                st = os.lstat(at(name), dir_fd=dfd) if use_fd else os.lstat(at(name))
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(st.st_mode):        # a symlink (or anything but a plain file): refuse
                raise ValueError(f'{os.path.join(out_dir, name)} is a symlink or not a regular file')
            if name == tmp_name:                    # a stale temp file from a run that died
                os.unlink(at(name), dir_fd=dfd) if use_fd else os.unlink(at(name))
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | nofollow
        fd = os.open(at(tmp_name), flags, 0o600, dir_fd=dfd) if use_fd else os.open(at(tmp_name), flags, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=1)
                f.flush()
                if hasattr(os, 'fchmod'):
                    os.fchmod(f.fileno(), 0o644)
            if use_fd:
                os.replace(tmp_name, target_name, src_dir_fd=dfd, dst_dir_fd=dfd)
            else:
                os.replace(at(tmp_name), at(target_name))
        except BaseException:
            try:
                os.unlink(at(tmp_name), dir_fd=dfd) if use_fd else os.unlink(at(tmp_name))
            except OSError:
                pass
            raise
    finally:
        if dfd is not None:
            os.close(dfd)
    return os.path.join(out_dir, target_name)


def main():
    if not ON:
        print('[inventory] module inventory is off (modules.inventory in hub-config.json): nothing collected')
        return
    if not HOST_RE.fullmatch(HOST or ''):
        sys.exit(f'[inventory] host name {HOST!r} (infra.host / PWH_INVENTORY_HOST) is not [a-z0-9][a-z0-9._-]{{0,63}}: '
                 'refusing to run')
    for key in SKIPPED:
        print(f'[inventory] {key} skipped: {hubconf.CONFIG_PATH} is not owned by root (set it in the unit environment, '
              'or make root own the config file)')
    items, kinds = [], ['port', 'ufw', 'container', 'service'] + (['vhost'] if CADDY_SITES else [])
    for fn in (listeners, ufw_rules, containers, services) + ((vhosts,) if CADDY_SITES else ()):
        try:
            items += fn()
        except Exception as e:                       # one broken collector must not blank the rest
            print(f'[inventory] {fn.__name__}: {e}')
            kinds.remove({'listeners': 'port', 'ufw_rules': 'ufw', 'containers': 'container',
                          'services': 'service', 'vhosts': 'vhost'}[fn.__name__])
    try:
        dns = cloudflare_dns()
        if dns is not None:
            items += dns
            kinds.append('dns')
    except Exception as e:
        print(f'[inventory] cloudflare: {e}')
    try:
        hl = health()
    except Exception as e:
        print(f'[inventory] health: {e}')
        hl = None
    try:
        write_output(OUT, HOST, {'host': HOST, 'collected': time.time(), 'kinds': kinds, 'items': items,
                                 'hostname': socket.gethostname(), 'health': hl})
    except (OSError, ValueError) as e:
        sys.exit(f'[inventory] not written: {e}')
    print(f'[inventory] {len(items)} items ({", ".join(kinds)})')


if __name__ == '__main__':
    main()
