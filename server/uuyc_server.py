import base64, hashlib, json, os, random, socket, ssl, struct, threading, time, urllib.parse
import hmac
import re
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

if __package__:
    from .private_io import EventLog
else:
    from private_io import EventLog

BASE = os.environ.get('UUYC_BASE', os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HAR = os.path.join(BASE, 'capture/latest2.har')
LOG_REQ = EventLog(os.path.join(BASE, 'server/requests.log'))
LOG_WS = EventLog(os.path.join(BASE, 'server/ws.log'))
CERT = os.path.join(BASE, 'server/server_cert.pem')
KEY = os.path.join(BASE, 'server/server_key.pem')

API_PORT = int(os.environ.get('UUYC_API_PORT', '8443'))
WS_PORT = int(os.environ.get('UUYC_WS_PORT', '8444'))
WSS_PORT = int(os.environ.get('UUYC_WSS_PORT', '8445'))
SIGNAL_URL = os.environ.get('UUYC_SIGNAL_URL', 'wss://signal.example.com/')
WSS_URL = os.environ.get('UUYC_WSS_URL', 'ws://127.0.0.1:8444/')
WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

# ---------- HAR replay ----------
resp_map = {}
if os.path.exists(HAR):
    with open(HAR, encoding='utf-8') as f:
        har = json.load(f)
    for e in har['log']['entries']:
        req = e['request']
        url = req['url']
        if 'nrd.nie.163.com' not in url:
            continue
        p = urllib.parse.urlparse(url)
        key = (req['method'], p.path)
        text = e['response'].get('content', {}).get('text')
        if text and key not in resp_map:
            resp_map[key] = (e['response'].get('status', 200), text)
print('loaded', len(resp_map), 'replay responses', flush=True)
if not resp_map:
    _rp = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'replay.json')
    if os.path.exists(_rp):
        _r = json.load(open(_rp, encoding='utf-8'))
        for _k, _v in _r.get('resp', {}).items():
            _m, _, _p = _k.partition(' ')
            resp_map[(_m, _p)] = (_v[0], _v[1])
        print('replay.json fallback loaded', len(resp_map), flush=True)


# ---------- preferences (unlimited quality / fps) ----------
def build_preferences():
    raw = None
    for (m, p), (st, t) in resp_map.items():
        if p == '/api/v1/device/preferences':
            raw = t
            break
    if not raw:
        return {'code': 0, 'msg': 'ok', 'data': {}}
    obj = json.loads(raw)
    feats = obj.get('data', {}).get('features', {})
    def set_limit(name, **kw):
        f = feats.get(name)
        if not f:
            return
        for per in f.get('periods', []):
            lim = per.get('limit', {})
            for k, v in kw.items():
                lim[k] = v
    set_limit('screen_quality', quality=['fast', 'general', 'hd', 'bluray', 'auto', 'custom'])
    set_limit('screen_refresh_rate', fps=[30, 60, 90, 144])
    set_limit('screen_true_color', enable=True)
    set_limit('screen_hdr', enable=True)
    set_limit('screen_custom_bitrate', max_bitrate=100000000)
    set_limit('relay_connection', enable=True)
    set_limit('international_connect', enable=True)
    set_limit('multi_window', enable=True)
    set_limit('screen_virtual', enable=True)
    set_limit('screen_super', enable=True)
    set_limit('screensaver', allow_custom=True)
    set_limit('privacy_enhanced', enable=True)
    set_limit('multi_channel', enable=True)
    set_limit('file_transport', max_total_speed=100000000)
    set_limit('port_mapping', max_total_speed=1000000000)
    obj['data']['expired_at'] = int(time.time()) + 86400 * 365
    return obj

PREFERENCES = build_preferences()
print('preferences built', flush=True)


def make_token():
    return 'mock_' + base64.b64encode(os.urandom(24)).decode().rstrip('=')


# take the real RoomConfig template from the raw HAR entries (resp_map keeps only the first
# per path, and the first room/create response was an empty data:{}).
CFG_TEMPLATE = {}
if os.path.exists(HAR):
    with open(HAR, encoding='utf-8') as f:
        _h = json.load(f)
    for e in _h['log']['entries']:
        u = e['request']['url']
        if '/api/v1/room/create' not in u and 'android_controllable' not in u:
            continue
        try:
            d = json.loads(e['response'].get('content', {}).get('text', '{}')).get('data') or {}
        except Exception:
            continue
        if isinstance(d, dict) and d.get('signaling_server'):
            CFG_TEMPLATE = d
            break
print('room config template keys:', len(CFG_TEMPLATE), flush=True)


def build_room_config():
    cfg = json.loads(json.dumps(CFG_TEMPLATE or {}))
    cfg['signaling_server'] = SIGNAL_URL
    cfg['signaling_list'] = [SIGNAL_URL]
    cfg['sni_required_signaling_list'] = [SIGNAL_URL]
    cfg['streamer_config'] = '{}'
    # keep original token to avoid client-side validation issues
    return cfg


def b64url(b):
    return base64.urlsafe_b64encode(b).decode().rstrip('=')


def make_jwt(user_id):
    import hmac
    header = b64url(json.dumps({'alg': 'HS256', 'kid': 'v2', 'typ': 'JWT'}).encode())
    now = int(time.time())
    payload = b64url(json.dumps({
        'sub': user_id, 'iat': now, 'nbf': now, 'jti': 'mock-' + os.urandom(8).hex(),
        'type': 'access', 'fresh': False, 'csrf': os.urandom(8).hex(),
        'device_id': 'androidDevice001', 'client_id': 'clientId00000001', 'system_id': '',
        'ip': '127.0.0.1', 'nonce': 'mock', 'cpc_resource_id': None, 'key_ver': 'v2',
        'exp': now + 86400 * 365,
    }).encode())
    sig = b64url(hmac.new(b'mock-key', (header + '.' + payload).encode(), hashlib.sha256).digest())
    return header + '.' + payload + '.' + sig


USER_ID = 'userId0000000001'


def find_data(pred):
    for (m, p), (st, t) in resp_map.items():
        try:
            d = json.loads(t).get('data')
        except Exception:
            continue
        if isinstance(d, dict) and pred(d):
            return t
    return None


USER_INFO = None
try:
    _rp0 = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'replay.json')
    if os.path.exists(_rp0):
        USER_INFO = json.load(open(_rp0, encoding='utf-8')).get('user_info')
except Exception:
    pass
if os.path.exists(HAR):
    with open(HAR, encoding='utf-8') as f:
        _hh = json.load(f)
    for e in _hh['log']['entries']:
        try:
            t = e['response']['content'].get('text', '')
            if '"member_type"' in t and '"nickname"' in t:
                USER_INFO = t
                break
        except Exception:
            pass
print('user_info found:', bool(USER_INFO), flush=True)
CONFIGURES = None
try:
    _rp1 = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'replay.json')
    if os.path.exists(_rp1):
        CONFIGURES = json.load(open(_rp1, encoding='utf-8')).get('configures')
except Exception:
    pass
if os.path.exists(HAR):
    with open(HAR, encoding='utf-8') as f:
        _hc = json.load(f)
    for e in _hc['log']['entries']:
        try:
            t = e['response']['content'].get('text', '')
            if 'ctrl_update_delay' in t and 'custom_bitrate_limit' in t and '"code"' in t:
                CONFIGURES = t
                break
        except Exception:
            pass
print('configures found:', bool(CONFIGURES), flush=True)

WIN_RESP = {}
_win_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'win_responses.json')
if os.path.exists(_win_path):
    try:
        with open(_win_path, encoding='utf-8') as f:
            _wr = json.load(f)
        for k, v in _wr.items():
            kk = k
            parts = k.split(' ', 1)
            if len(parts) == 2 and parts[0] in ('GET', 'POST', 'PUT', 'DELETE'):
                kk = parts[1]
            WIN_RESP[kk.split('?')[0]] = v
    except Exception as e:
        print('win_responses load failed', type(e).__name__, flush=True)
print('win responses:', len(WIN_RESP), flush=True)

# config name -> config object (merge phone HAR body + captured windows configs)
CONFIG_MAP = {}
try:
    if CONFIGURES:
        for k, v in (json.loads(CONFIGURES).get('data') or {}).items():
            CONFIG_MAP[k] = v
except Exception:
    pass
def merge_config_map(data):
    for _k, _v in (data or {}).items():
        _cur = CONFIG_MAP.get(_k)
        if _cur is None or (isinstance(_v, dict) and _v.get('data') is not None) \
                or not (isinstance(_cur, dict) and _cur.get('data') is not None):
            CONFIG_MAP[_k] = _v


for _r in WIN_RESP.get('/api/v1/tool/configures_with_version', []):
    merge_config_map(_r.get('data'))
print('config map keys:', len(CONFIG_MAP), flush=True)

PCUI = {}
_pui_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'pc_ui_responses.json')
if os.path.exists(_pui_path):
    try:
        with open(_pui_path, encoding='utf-8') as f:
            _pu = json.load(f)
        for k, v in _pu.items():
            kk = k
            parts = k.split(' ', 1)
            if len(parts) == 2 and parts[0] in ('GET', 'POST', 'PUT', 'DELETE', 'OPTIONS'):
                kk = parts[1]
            arr = []
            for s in v:
                try:
                    arr.append(json.loads(s))
                except Exception:
                    arr.append(s)
            PCUI[kk.split('?')[0]] = arr
        for _r in PCUI.get('/api/v1/tool/configures_with_version', []):
            try:
                merge_config_map(_r.get('data'))
            except Exception:
                pass
    except Exception as e:
        print('pc_ui_responses load failed', type(e).__name__, flush=True)
print('pc_ui responses:', len(PCUI), 'config keys now:', len(CONFIG_MAP), flush=True)

SIGNED = {}
_sig_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'signed_responses.json')
if os.path.exists(_sig_path):
    try:
        with open(_sig_path, encoding='utf-8') as f:
            _sg = json.load(f)
        for k, v in _sg.items():
            kk = k
            parts = k.split(' ', 1)
            if len(parts) == 2 and parts[0] in ('GET', 'POST', 'PUT', 'DELETE', 'OPTIONS'):
                kk = parts[1]
            kk = kk.split('?')[0]
            if v and v[0].get('ts') and v[0].get('sign'):
                SIGNED[kk] = v[0]
    except Exception as e:
        print('signed_responses load failed', type(e).__name__, flush=True)
print('signed responses:', len(SIGNED), flush=True)
MSG_SUMMARY = find_data(lambda d: 'no_read_num' in d)
_dev_list = resp_map.get(('GET', '/api/v1/device/list'), (200, '{}'))[1]
try:
    _devdata = json.loads(_dev_list).get('data', {})
    CURRENT_DEVICE = _devdata.get('current_device', {})
except Exception:
    _devdata = {}
    CURRENT_DEVICE = {}

WIN_DEVICE = None
for _x in (_devdata.get('my_binded_devices') or []):
    if _x.get('platform') == 1 and _x.get('device_id') == 'windowsDevice001':
        WIN_DEVICE = _x
        break
if WIN_DEVICE is None:
    for _x in (_devdata.get('my_binded_devices') or []):
        if _x.get('platform') == 1:
            WIN_DEVICE = _x
            break
if WIN_DEVICE is None:
    WIN_DEVICE = CURRENT_DEVICE


def override(method, path, body_text, plat=''):
    if path == '/api/v1/security/mobile/code':
        return 200, {'code': 0, 'msg': 'ok', 'data': {}}
    if path == '/api/v1/login/by_mobile':
        return 200, {'code': 0, 'msg': 'ok', 'data': {
            'user_id': USER_ID, 'nickname': '138******00', 'token': make_jwt(USER_ID)}}
    if path == '/api/v1/guest/create':
        _gid = base64.b16encode(os.urandom(8)).decode()
        return 200, {'code': 0, 'msg': 'ok', 'data': {
            'token': make_jwt(USER_ID), 'userId': USER_ID, 'user_id': USER_ID,
            'guestToken': 'guesttok_' + _gid, 'guest_token': 'guesttok_' + _gid,
            'guestId': 'guest_' + _gid, 'guest_id': 'guest_' + _gid,
            'nickName': '138******00', 'nickname': '138******00',
            'clientId': 'clientId00000001', 'client_id': 'clientId00000001',
            'deviceId': 'windowsDevice001', 'device_id': 'windowsDevice001',
            'isDeviceInited': True}}
    if path == '/api/v1/device/android/init':
        return 200, {'code': 0, 'msg': 'ok', 'data': CURRENT_DEVICE}
    if path == '/api/v1/device/windows/init':
        r = WIN_RESP.get(path)
        if r:
            return 200, r[0]
        return 200, {'code': 0, 'msg': 'ok', 'data': WIN_DEVICE}
    if path == '/api/v1/device/controllable':
        r = WIN_RESP.get(path)
        if r:
            return 200, r[0]
        return 200, {'code': 0, 'msg': 'ok', 'data': {'controllable': True}}
    if path == '/api/v1/device/android_controllable':
        return 200, {'code': 0, 'msg': 'ok', 'data': build_room_config()}
    if path == '/api/v1/tool/configures_with_version':
        names = []
        try:
            req = json.loads(body_text)
            names = [c.get('name') for c in (req.get('configures') or []) if isinstance(c, dict)]
        except Exception:
            pass
        data = {}
        for n in names:
            if n in CONFIG_MAP:
                data[n] = CONFIG_MAP[n]
        if not names:
            data = dict(CONFIG_MAP)
        return 200, {'code': 0, 'msg': 'ok', 'data': data}
    for _p in ('/api/v1/app/global/whitelist_url', '/api/v1/device/wake_on_lan/info',
               '/api/v1/tool/fp/token', '/api/v1/device/share/info'):
        if path == _p and WIN_RESP.get(_p):
            return 200, WIN_RESP[_p][0]
    if path == '/api/v1/user/info' and USER_INFO:
        return 200, json.loads(USER_INFO)
    if path == '/api/v1/message/summary' and MSG_SUMMARY:
        return 200, json.loads(MSG_SUMMARY)
    if path in ('/api/v1/room/create', '/api/v1/guest/room/create'):
        return 200, {'code': 0, 'msg': 'ok', 'data': build_room_config()}
    if path.startswith('/api/v1/room/join'):
        return 200, {'code': 0, 'msg': 'ok', 'data': build_room_config()}
    if path == '/api/v1/device/preferences' or (path.startswith('/api/v1/device/') and path.endswith('/preferences')):
        return 200, PREFERENCES
    # Windows client (PLAT=1) gets the captured PC-side responses when available
    if str(plat) == '1' and PCUI.get(path):
        r = PCUI[path][0]
        if isinstance(r, dict):
            return 200, r
    return None


class ApiHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, fmt, *args):
        pass
    def _handle(self):
        length = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(length) if length else b''
        bt = body.decode('utf-8', 'ignore')
        path = urllib.parse.urlparse(self.path).path
        plat = self.headers.get('X-Param-PLAT', '')
        sig = SIGNED.get(path) if str(plat) == '1' else None
        if sig is not None:
            status, text = 200, sig['body']
        else:
            ov = override(self.command, path, bt, plat)
            if ov is not None:
                status, obj = ov
                text = json.dumps(obj, ensure_ascii=False)
            else:
                status, text = resp_map.get((self.command, path),
                                            (200, json.dumps({'code': 0, 'msg': 'ok', 'data': {}})))
        data = text.encode('utf-8')
        LOG_REQ.request(self.command, len(body), status)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        origin = self.headers.get('Origin')
        if origin:
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Access-Control-Allow-Credentials', 'true')
            self.send_header('Access-Control-Expose-Headers', 'X-Param-TS, X-Param-Nonce, X-Param-Sign')
        if sig is not None:
            self.send_header('x-param-ts', sig['ts'])
            self.send_header('x-param-nonce', sig['nonce'])
            self.send_header('x-param-sign', sig['sign'])
        if path == '/api/v1/web/login/by_ticket':
            self.send_header('Set-Cookie', 'nrd_access_token=%s; Domain=.163.com; HttpOnly; Path=/' % make_jwt(USER_ID))
            self.send_header('Set-Cookie', 'nrd_csrf_access_token=%s; Domain=.163.com; Path=/' % base64.b64encode(os.urandom(16)).decode().rstrip('='))
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        reqh = self.headers.get('Access-Control-Request-Headers', '')
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', self.headers.get('Origin') or '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS')
        if reqh:
            self.send_header('Access-Control-Allow-Headers', reqh)
        self.send_header('Access-Control-Allow-Credentials', 'true')
        self.send_header('Content-Length', '0')
        self.end_headers()

    do_GET = do_POST = do_PUT = do_DELETE = _handle


# ---------- WebSocket / Socket.IO ----------
def recv_exact(conn, n):
    buf = b''
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def ws_recv(conn):
    h = recv_exact(conn, 2)
    if h is None:
        return None, None
    fin = h[0] >> 7
    opcode = h[0] & 0x0f
    masked = h[1] >> 7
    ln = h[1] & 0x7f
    if ln == 126:
        ln = struct.unpack('>H', recv_exact(conn, 2))[0]
    elif ln == 127:
        ln = struct.unpack('>Q', recv_exact(conn, 8))[0]
    mask = recv_exact(conn, 4) if masked else None
    payload = recv_exact(conn, ln) if ln else b''
    if payload is None:
        return None, None
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    LOG_WS.frame('in', opcode, len(payload))
    return opcode, payload


def ws_send(conn, payload, opcode=1):
    if isinstance(payload, str):
        payload = payload.encode('utf-8')
    hdr = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        hdr += bytes([n])
    elif n < 65536:
        hdr += bytes([126]) + struct.pack('>H', n)
    else:
        hdr += bytes([127]) + struct.pack('>Q', n)
    conn.sendall(hdr + payload)
    LOG_WS.frame('out', opcode, n)


_STREAMER_CAP = json.dumps({
    'control_id': '',
    'device_capability': {
        'display_info': [{'id': 0, 'fps': 165, 'type': 0, 'hdr': 2}],
        'video_codec_capability': [
            {'video_codec': 1, 'width': 3840, 'height': 2160, 'chroma_sampling': 3, 'bit_depth': 10, 'codec_impl': 35},
            {'video_codec': 1, 'width': 2560, 'height': 1440, 'chroma_sampling': 3, 'bit_depth': 10, 'codec_impl': 35},
            {'video_codec': 1, 'width': 1920, 'height': 1080, 'chroma_sampling': 3, 'bit_depth': 10, 'codec_impl': 35},
        ],
        'ice_id': 'ice-1',
    },
})


def make_room_info():
    return {
        'ec': 0,
        'publisher': {
            'client_id': 'ca86ce1d-ae81-4797-889e-d734ff1c6c6e',
            'streamer_data': '{}',
            'app_control_id': '',
        },
        'subscribers': [
            {'client_id': 'clientId00000001', 'app_control_id': '', 'controller_platform': 0},
        ],
        'iceServers': [{'urls': ['stun:stun.l.google.com:19302']}],
        'reconnect_buffer': 0,
        'force_relay': False,
        'force_auto_switch_pkt_loss': False,
        'force_auto_switch_latency': False,
        'possible_auto_switch_pkt_loss': False,
        'possible_auto_switch_latency': False,
        'possible_auto_switch_min_latency': False,
        'auto_switch_network': False,
        'relay_ins_type': 0,
        'publisher_country': '', 'publisher_province': '', 'publisher_city': '',
        'publisher_isp': '', 'publisher_relay_isp': '',
        'subscriber_country': '', 'subscriber_province': '', 'subscriber_city': '',
        'subscriber_isp': '', 'subscriber_relay_isp': '',
    }


CONNS = {}
HOST_BUF = []
LAST_CTL = {'ts': 0.0}


def handle_ws(conn, addr, tls=False):
    try:
        data = b''
        while b'\r\n\r\n' not in data:
            chunk = conn.recv(4096)
            if not chunk:
                return
            data += chunk
        head = data.split(b'\r\n\r\n', 1)[0].decode('latin1')
        headers = {}
        for line in head.split('\r\n')[1:]:
            if ':' in line:
                k, v = line.split(':', 1)
                headers[k.strip().lower()] = v.strip()
        key = headers.get('sec-websocket-key')
        if not key:
            LOG_WS.event('no_ws_key', tls=tls)
            return
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        conn.sendall(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n'
                      'Connection: Upgrade\r\nSec-WebSocket-Accept: ' + accept + '\r\n\r\n').encode())
        sid = 'sid_' + base64.b16encode(os.urandom(8)).decode()
        LOG_WS.event('open', tls=tls)
        send_lock = threading.Lock()

        def wsend(_data, _opcode=1):
            with send_lock:
                ws_send(conn, _data, _opcode)

        _ver = headers.get('streamer_version', '')
        conn_meta = {'sid': sid, 'wsend': wsend, 'is_host': _ver.startswith('V5'),
                     'version': _ver, 'room_done': False, 'opened': time.time(),
                     'conn': conn}
        CONNS[sid] = conn_meta
        if conn_meta['is_host'] and LAST_CTL['ts'] and time.time() - LAST_CTL['ts'] < 600:
            for _m in list(CONNS.values()):
                if not _m.get('is_host'):
                    try:
                        _c = _m.get('conn')
                        if _c is not None:
                            _c.shutdown(socket.SHUT_RDWR)
                    except Exception:
                        pass
            LOG_WS.event('host_reconnect_nudge')

        ws_send(conn, '0' + json.dumps({'sid': sid, 'upgrades': [], 'pingInterval': 25000,
                                        'pingTimeout': 20000, 'maxPayload': 1000000}))
        stop_evt = threading.Event()

        def ping_loop():
            while not stop_evt.wait(25.0):
                try:
                    wsend('2')
                except Exception:
                    break

        threading.Thread(target=ping_loop, daemon=True).start()
        guard_seen = False
        pending_targets = []
        pending_bc = None
        buf_bin_left = 0
        while True:
            opcode, payload = ws_recv(conn)
            if opcode is None or opcode == 8:
                break
            if opcode == 9:  # ping
                wsend(payload, 10)
                continue
            if opcode == 10:
                continue
            if opcode == 2:
                if buf_bin_left > 0:
                    HOST_BUF.append(('bin', payload))
                    buf_bin_left -= 1
                    continue
                if pending_bc is not None:
                    for _m in pending_bc['targets']:
                        try:
                            _m['wsend'](pending_bc['text'])
                            _m['wsend'](payload, 2)
                        except Exception:
                            pass
                    if pending_bc.get('buffer'):
                        HOST_BUF.append(('text', pending_bc['text']))
                        HOST_BUF.append(('bin', payload))
                    pending_bc = None
                for _m in pending_targets:
                    try:
                        _m['wsend'](payload, 2)
                    except Exception:
                        pass
                continue
            text = payload.decode('utf-8', 'ignore')
            if text.startswith('2'):
                wsend('3')
                continue
            if text.startswith('40'):
                wsend('40' + json.dumps({'sid': sid}))
                continue
            if text == '41':
                break
            if not (text.startswith('42') or text.startswith('45')):
                continue
            is_bin = text.startswith('45')
            rest = text[2:]
            nattach = 0
            if is_bin:
                _num, _, rest = rest.partition('-')
                nattach = int(_num) if _num.isdigit() else 0
            ack_id = ''
            while rest[:1].isdigit():
                ack_id += rest[0]
                rest = rest[1:]
            try:
                arr = json.loads(rest)
            except Exception:
                arr = []
            ev = arr[0] if arr else ''
            pending_targets = []
            if ev == 'room_info':
                if ack_id:
                    reply = '43' + ack_id + json.dumps([make_room_info()])
                    wsend(reply)
                conn_meta['room_done'] = True; conn_meta['room_done_ts'] = time.time()
                if conn_meta.get('is_host') and HOST_BUF:
                    for _kind, _data in list(HOST_BUF):
                        try:
                            if _kind == 'text':
                                wsend(_data)
                            else:
                                wsend(_data, 2)
                        except Exception:
                            pass
                    del HOST_BUF[:]
                if not conn_meta['is_host']:
                    _bc = '42["be-controlled",' + json.dumps(
                        {'capture_type': 4, 'ice_id': 'ice-1',
                         'client_id': 'clientId00000001'}) + ']'
                    for _m in list(CONNS.values()):
                        if _m.get('is_host') and _m['sid'] != sid:
                            try:
                                _m['wsend'](_bc)
                            except Exception:
                                pass
                continue
            if ev == 'refresh_reconnect_key':
                if ack_id:
                    reply = '43' + ack_id + json.dumps(
                        ['success', {'reconnect_key': 'mockkey_' + base64.b16encode(os.urandom(8)).decode()}])
                    wsend(reply)
                continue
            if ev == 'update_geo_ip':
                continue
            if ev == 'control' and not conn_meta['is_host']:
                LAST_CTL['ts'] = time.time()
                _ac = arr[1] if len(arr) > 1 and isinstance(arr[1], dict) else {}
                _res = {'client_id': 'clientId00000001', 'ice_id': 'ice-1',
                        'app_control_id': _ac.get('app_control_id', ''),
                        'code': 0, 'msg': 'ok', 'iceServers': [],
                        'controller_platform': 2, 'streamer_data': '{}',
                        'force_relay': False, 'auto_switch_network': False, 'relay_ins_type': 0,
                        'force_auto_switch_pkt_loss': 0, 'force_auto_switch_latency': 0,
                        'possible_auto_switch_pkt_loss': 0, 'possible_auto_switch_latency': 0}
                if ack_id:
                    reply = '43' + ack_id + json.dumps(['success', _res])
                    wsend(reply)
                _hs = [m for m in CONNS.values() if m.get('is_host') and m['sid'] != sid]
                _hs.sort(key=lambda m: m.get('opened', 0), reverse=True)
                _hosts = _hs[:1]
                _bc = {'capture_type': 4, 'ice_id': 'ice-1',
                       'client_id': 'clientId00000001',
                       'app_control_id': _ac.get('app_control_id', ''),
                       'streamer_data': _ac.get('streamer_data', ''),
                       'app_data': {'_placeholder': True, 'num': 0},
                       'controller_platform': 2}
                for _k in ('geo_exit_ip', 'geo_timezone'):
                    if _k in _ac:
                        _bc[_k] = _ac[_k]
                if not _hosts:
                    del HOST_BUF[:]
                pending_bc = {'targets': _hosts,
                              'buffer': not _hosts,
                              'text': '451-["be-controlled",' + json.dumps(_bc) + ']'}
                continue
            # relay other events to the opposite role
            if ev == 'soac' and isinstance(arr[1], dict) and \
                    isinstance(arr[1].get('data'), dict) and arr[1]['data'].get('type') == 'guard':
                continue
            if ev == 'leave' and not conn_meta.get('is_host'):
                continue
            _cands = [m for m in list(CONNS.values())
                      if m['sid'] != sid and (m.get('is_host') != conn_meta.get('is_host'))]
            _cands.sort(key=lambda m: m.get('opened', 0), reverse=True)
            _targets = _cands[:1]
            if not _targets and not conn_meta.get('is_host'):
                HOST_BUF.append(('text', text))
                if nattach > 0:
                    buf_bin_left = nattach
            for _m in _targets:
                try:
                    _m['wsend'](text)
                except Exception:
                    pass
            if nattach > 0:
                pending_targets = _targets
            if ack_id:
                reply = '43' + ack_id + json.dumps(['success'])
                wsend(reply)
        stop_evt.set()
        LOG_WS.event('close')
    except Exception:
        LOG_WS.event('error')
    finally:
        try:
            CONNS.pop(sid, None)
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def serve_ws(port, ctx=None):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('0.0.0.0', port))
    s.listen(16)
    print('ws listening on', port, 'tls', bool(ctx), flush=True)
    while True:
        c, addr = s.accept()
        LOG_WS.event('accept', tls=bool(ctx))
        if ctx:
            try:
                c = ctx.wrap_socket(c, server_side=True)
            except Exception:
                LOG_WS.event('tls_error')
                c.close()
                continue
        threading.Thread(target=handle_ws, args=(c, addr, ctx is not None), daemon=True).start()


def _pipe_sockets(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d:
                break
            b.sendall(d)
    except Exception:
        pass
    finally:
        try:
            b.shutdown(socket.SHUT_WR)
        except Exception:
            pass


class _PrivateConfigHandler(BaseHTTPRequestHandler):
    """Local settings may contain credentials. Do not publish them by default."""

    route = '/clash-home.yaml'
    config_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'clash-home.yaml')

    def log_message(self, fmt, *args):
        # In particular, don't log URLs or malformed headers on rejected requests.
        pass

    def _authorized(self):
        expected = os.environ.get('UUYC_CONFIG_TOKEN', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,}', expected):
            return False
        values = self.headers.get_all('Authorization', [])
        if len(values) != 1:
            return False
        scheme, _, token = str(values[0]).partition(' ')
        return (scheme.lower() == 'bearer' and token.isascii()
                and hmac.compare_digest(token, expected))

    def do_GET(self):
        data = b''
        if self.path == self.route and self._authorized():
            try:
                with open(self.config_file, 'rb') as f:
                    data = f.read()
            except OSError:
                pass

        # Don't reveal whether the file exists to an unauthenticated caller.
        self.send_response_only(200 if data else 404)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        self.end_headers()
        if data:
            self.wfile.write(data)


def _mux_handle(c, addr, api_port, ws_port):
    try:
        peek = c.recv(4096, socket.MSG_PEEK)
    except Exception:
        try:
            c.close()
        except Exception:
            pass
        return
    if not peek:
        try:
            c.close()
        except Exception:
            pass
        return
    try:
        _first = peek.split(b"\r\n", 1)[0].decode("latin1", "ignore")
        _parts = _first.split(' ')
        _path = _parts[1] if len(_parts) > 1 else '/'
    except Exception:
        _path = '/'
    if _path.startswith(_PrivateConfigHandler.route):
        try:
            # MSG_PEEK may only contain part of the header. Parse the full
            # request once, with a read timeout, before touching the file.
            c.settimeout(5)
            _PrivateConfigHandler(c, addr, None)
        except OSError:
            pass
        finally:
            c.close()
        return
    _xp = int(os.environ.get('UUYC_XRAY_PORT', '10001'))
    if _path.startswith('/vless-ws'):
        try:
            _raw = socket.create_connection(('127.0.0.1', _xp), timeout=10)
            _tctx = ssl.create_default_context()
            _tctx.check_hostname = False
            _tctx.verify_mode = ssl.CERT_NONE
            _u = _tctx.wrap_socket(_raw, server_hostname='signal.example.com')
        except Exception:
            try:
                c.close()
            except Exception:
                pass
            return
        threading.Thread(target=_pipe_sockets, args=(c, _u), daemon=True).start()
        _pipe_sockets(_u, c)
        return
    if b'sec-websocket-key' in peek.lower():
        handle_ws(c, addr, False)
        return
    try:
        u = socket.create_connection(('127.0.0.1', api_port), timeout=10)
    except Exception:
        try:
            c.close()
        except Exception:
            pass
        return
    threading.Thread(target=_pipe_sockets, args=(c, u), daemon=True).start()
    _pipe_sockets(u, c)


def serve_mux(port, api_port, ws_port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('0.0.0.0', port))
    s.listen(64)
    print('mux listening', port, 'api', api_port, 'ws', ws_port, flush=True)
    while True:
        c, addr = s.accept()
        threading.Thread(target=_mux_handle, args=(c, addr, api_port, ws_port), daemon=True).start()


def main():
    api_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    api_ctx.load_cert_chain(CERT, KEY)
    httpd = ThreadingHTTPServer(('0.0.0.0', API_PORT), ApiHandler)
    httpd.socket = api_ctx.wrap_socket(httpd.socket, server_side=True)
    _orig_get = httpd.get_request

    def _logged_get():
        try:
            req, addr = _orig_get()
            LOG_REQ.event('accept', tls=True)
            return req, addr
        except Exception:
            LOG_REQ.event('tls_error')
            raise

    httpd.get_request = _logged_get
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print('api listening', API_PORT, flush=True)
    _plain = ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('UUYC_PLAIN_API_PORT', '8451'))), ApiHandler)
    threading.Thread(target=_plain.serve_forever, daemon=True).start()
    print('plain api listening', _plain.server_address, flush=True)
    threading.Thread(target=serve_mux, args=(int(os.environ.get('UUYC_MUX_PORT', '8450')),
                                            _plain.server_address[1], WS_PORT), daemon=True).start()
    threading.Thread(target=serve_ws, args=(WS_PORT, None), daemon=True).start()
    threading.Thread(target=serve_ws, args=(WSS_PORT, api_ctx), daemon=True).start()
    while True:
        time.sleep(3600)


if __name__ == '__main__':
    main()
