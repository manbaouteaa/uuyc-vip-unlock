"""Offline privacy regressions. No listeners, real credentials or capture files."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

SERVER = Path(__file__).resolve().parents[1]
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

from private_io import EventLog, write_private_file


class PrivateIOTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / 'events.log'
        settings = mock.patch.dict(os.environ, {'UUYC_LOG': '1', 'UUYC_CONFIG_TOKEN': ''})
        settings.start()
        self.addCleanup(settings.stop)

    def logger(self, path=None, **options):
        log = EventLog(path or self.path, **options)
        self.addCleanup(log.close)
        return log

    def records(self, path):
        rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        for row in rows:
            self.assertIsInstance(row.pop('ts'), (float, int))
        return rows

    def test_only_known_metadata_is_serialized(self):
        log = self.logger()
        log.event('open', tls=True)
        log.event('error', tls='secret')
        log.event('a private exception message')
        log.request('POST', 10, 200)
        log.request('secret', 1, 200)
        log.request('GET', 'secret', 200)
        log.request('GET', 0, 'secret')
        log.frame('in', 2, 12)
        log.frame('out', 'secret', 12)
        log.frame('secret', 1, 10)
        log.frame('out', 1, 'secret')
        self.assertEqual(self.records(self.path), [
            {'event': 'open', 'tls': True}, {'event': 'error'},
            {'method': 'POST', 'body_bytes': 10, 'status': 200},
            {'dir': 'in', 'opcode': 2, 'len': 12},
        ])

    def test_disabled_logging_never_creates_a_file(self):
        for value in ('0', ' OFF ', 'false', 'No'):
            with self.subTest(value=value), mock.patch.dict(os.environ, {'UUYC_LOG': value}):
                log = self.logger()
                log.event('accept')
                log.request('GET', 0, 200)
                log.frame('out', 2, 20)
                self.assertFalse(self.path.exists())

    def test_io_failure_warns_once_without_path_and_recovers(self):
        path = self.root / 'private-directory' / 'events.log'
        log = self.logger(path)
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            log.event('open')
            log.event('close')
        self.assertEqual(len(stderr.getvalue().splitlines()), 1)
        self.assertNotIn('private-directory', stderr.getvalue())
        path.parent.mkdir()
        log.event('accept')
        self.assertEqual(self.records(path), [{'event': 'accept'}])

    def test_rotation_keeps_two_backups_and_whole_records(self):
        log = self.logger(max_bytes=256)
        for i in range(80):
            log.frame('out', 1, i)
        files = sorted(self.root.iterdir(), reverse=True)
        self.assertEqual([p.name for p in files], ['events.log.2', 'events.log.1', 'events.log'])
        sizes = []
        for path in files:
            self.assertLessEqual(path.stat().st_size, 256)
            sizes.extend(r['len'] for r in self.records(path))
        self.assertEqual(sizes, list(range(sizes[0], 80)))

    def test_concurrent_writes_keep_json_lines_intact(self):
        log = self.logger()
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda n: log.request('POST', n, 200), range(180)))
        self.assertEqual(sorted(r['body_bytes'] for r in self.records(self.path)), list(range(180)))

    def test_private_write_replaces_an_existing_file(self):
        key = self.root / 'server_key.pem'
        key.write_bytes(b'old')
        write_private_file(key, b'new')
        self.assertEqual(key.read_bytes(), b'new')
        self.assertEqual(list(self.root.iterdir()), [key])

    def test_failed_replace_preserves_original_and_cleans_up(self):
        key = self.root / 'server_key.pem'
        key.write_bytes(b'old')
        with mock.patch('os.replace', side_effect=PermissionError), self.assertRaises(PermissionError):
            write_private_file(key, b'new')
        self.assertEqual(key.read_bytes(), b'old')
        self.assertEqual(list(self.root.iterdir()), [key])

    @unittest.skipUnless(os.name == 'posix', 'POSIX mode bits only')
    def test_new_log_and_replaced_private_file_are_owner_only(self):
        key = self.root / 'server_key.pem'
        key.write_bytes(b'old')
        key.chmod(0o644)
        write_private_file(key, b'new')
        self.logger().event('open')
        for path in (key, self.path):
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def isolated_server(self):
        # Run the real logging call sites in an empty directory, not next to
        # the user's data. All network I/O in the tests is in memory.
        local = self.root / 'server'
        local.mkdir()
        script = local / 'uuyc_server.py'
        shutil.copyfile(SERVER / script.name, script)
        spec = importlib.util.spec_from_file_location('offline_server', script)
        srv = importlib.util.module_from_spec(spec)
        env = {'UUYC_BASE': str(self.root)}
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()):
            spec.loader.exec_module(srv)
        self.addCleanup(srv.LOG_REQ.close)
        self.addCleanup(srv.LOG_WS.close)
        return srv

    def test_http_handler_excludes_credentials_and_path(self):
        srv = self.isolated_server()
        body = b'{"private":"fixture-only"}'
        headers = {'Content-Length': str(len(body)), 'Cookie': 'private-cookie',
                   'Authorization': 'Bearer private-token', 'X-Unknown': 'private-header'}
        handler = mock.Mock(command='POST', path='/private-path?token=private-query',
                            headers=headers, rfile=io.BytesIO(body), wfile=io.BytesIO())
        with mock.patch.object(srv, 'override', return_value=(200, {})):
            srv.ApiHandler._handle(handler)
        self.assertEqual(self.records(self.root / 'server' / 'requests.log'), [
            {'method': 'POST', 'body_bytes': len(body), 'status': 200}])

    def test_ws_logs_exclude_handshake_address_and_frame_content(self):
        srv = self.isolated_server()
        conn = mock.Mock()
        conn.recv.return_value = b'GET /?token=private HTTP/1.1\r\nCookie: private\r\n\r\n'
        srv.handle_ws(conn, ('192.0.2.1', 443))
        text = 'private-测试'
        srv.ws_send(conn, text)
        conn.recv.side_effect = io.BytesIO(conn.sendall.call_args.args[0]).read
        srv.ws_recv(conn)
        size = len(text.encode('utf-8'))
        self.assertEqual(self.records(self.root / 'server' / 'ws.log'), [
            {'event': 'no_ws_key', 'tls': False},
            {'dir': 'out', 'opcode': 1, 'len': size},
            {'dir': 'in', 'opcode': 1, 'len': size},
        ])

    def config_request(self, srv, headers=b'', path=b'/clash-home.yaml', method=b'GET'):
        conn = mock.Mock()
        line = method + b' ' + path + b' HTTP/1.1\r\n'
        # The initial peek doesn't necessarily contain any headers.
        conn.recv.return_value = line
        conn.makefile.return_value = io.BytesIO(line + b'Host: localhost\r\n' + headers + b'\r\n')
        with mock.patch.object(srv.socket, 'create_connection') as outbound:
            srv._mux_handle(conn, ('192.0.2.1', 1234), 0, 0)
        outbound.assert_not_called()
        conn.close.assert_called_once()
        response = b''.join(call.args[0] for call in conn.sendall.call_args_list)
        head, body = response.split(b'\r\n\r\n', 1)
        return int(head.split()[1]), head, body

    def test_private_config_is_closed_by_default_and_never_read_on_denial(self):
        srv = self.isolated_server()
        token = 'a' * 32
        auth = b'Authorization: Bearer ' + token.encode() + b'\r\n'
        cases = [
            ('', auth, b'/clash-home.yaml'),
            ('short', b'Authorization: Bearer short\r\n', b'/clash-home.yaml'),
            (token, b'', b'/clash-home.yaml'),
            (token, b'Authorization: Bearer incorrect\r\n', b'/clash-home.yaml'),
            (token, auth + auth, b'/clash-home.yaml'),
            (token, b'', b'/clash-home.yaml?token=' + token.encode()),
            (token, auth, b'/clash-home.yaml.bak'),
        ]
        with mock.patch.object(srv, 'open', create=True) as read_file:
            for setting, headers, path in cases:
                with self.subTest(setting=setting, path=path, headers=headers):
                    os.environ['UUYC_CONFIG_TOKEN'] = setting
                    status, _, data = self.config_request(srv, headers, path)
                    self.assertEqual((status, data), (404, b''))
            read_file.assert_not_called()

    def test_config_requires_exact_authenticated_get_and_disables_caching(self):
        srv = self.isolated_server()
        os.environ['UUYC_CONFIG_TOKEN'] = 'b' * 32
        auth = b'authorization: Bearer ' + b'b' * 32 + b'\r\n'
        self.assertEqual(self.config_request(srv, auth)[0], 404)  # no file
        fixture = b'test: private-value\n'
        (self.root / 'server' / 'clash-home.yaml').write_bytes(fixture)
        status, head, body = self.config_request(srv, auth)
        self.assertEqual((status, body), (200, fixture))
        self.assertIn(b'Cache-Control: private, no-store', head)
        self.assertIn(b'Content-Length: %d' % len(fixture), head)
        status, _, body = self.config_request(srv, auth, method=b'POST')
        self.assertNotEqual(status, 200)
        self.assertNotIn(fixture, body)
        self.assertFalse(list(self.root.rglob('*.log')))


if __name__ == '__main__':
    unittest.main()
