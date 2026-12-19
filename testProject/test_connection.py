"""Connection discovery, fixed ball geometry and actual process cleanup; isolated data."""
import test_support
import base64
import http.client
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock
from src import settings
from test_web import WebTests as Helpers

ROOT=Path(__file__).resolve().parents[1]

class ConnectionTests(unittest.TestCase):
    setUp=Helpers.setUp;tearDown=Helpers.tearDown
    request=Helpers.request;post=Helpers.post

    def test_loopback_health_ignores_system_proxy(self):
        from main import _existing_service
        proxy = 'http://127.0.0.1:1'
        with unittest.mock.patch.dict(os.environ, http_proxy=proxy, HTTP_PROXY=proxy, no_proxy='', NO_PROXY=''):
            self.assertEqual(_existing_service(self.server.server_port)['application'], 'media-files-manager')
            self.assertEqual(os.environ['http_proxy'], proxy)

    def test_automatic_discovery_requires_project_extension_and_locator_only_returns_port(self):
        from src.web.server import CAPTURE_EXTENSION_ORIGIN
        manifest = json.loads((ROOT/'app/extension/manifest.json').read_text(encoding='utf-8'))
        digest = hashlib.sha256(base64.b64decode(manifest['key'])).hexdigest()[:32]
        origin = 'chrome-extension://' + ''.join(chr(97+int(c,16)) for c in digest)
        self.assertEqual(origin, CAPTURE_EXTENSION_ORIGIN)
        route = '/bridge/discover'
        for invalid in ({}, {'Origin':'https://example.org'}, {'Origin':'chrome-extension://'+'a'*32},
                        {'Origin':origin, 'Host':'example.org'}):
            self.assertEqual(self.request(route, b'', invalid)[0], 403)
        self.assertEqual(self.request(route, headers={'Origin':origin})[0], 403)
        status, info, headers = self.request(route, b'', {'Origin':origin})
        self.assertEqual((status, info['mode'], headers['Cache-Control']), (200, 'web', 'no-store'))
        self.assertEqual(info['key'], self.service.bridge_key)
        self.assertEqual(self.request('/bridge/status', headers={'Origin':origin})[0], 403)
        self.server.advertise_port((0, 0))
        locator = self.server.discovery_listener
        with unittest.mock.patch.object(self, 'server', locator):
            self.assertEqual(self.request(route, b'', {'Origin':origin})[:2], (200, {
                'application':'media-files-manager', 'mode':'web', 'port':locator.advertised_port}))
            for path in ('/', '/api/bootstrap', '/bridge/status'):
                self.assertEqual(self.request(path, headers={'Origin':origin})[0], 404)

    def test_tool_page_provides_automatic_credentials_only_to_its_origin(self):
        status,content,headers=self.request('/')
        self.assertEqual(status,200)
        class Parser(HTMLParser):
            connection=None
            def handle_starttag(self,tag,attrs):
                attrs=dict(attrs)
                if tag=='meta' and attrs.get('name')=='mfm-connection':self.connection=json.loads(attrs['content'])
        parser=Parser();parser.feed(content.decode())
        self.assertEqual(parser.connection['application'],'media-files-manager')
        self.assertEqual(parser.connection['protocol'],2)
        self.assertEqual(parser.connection['key'],self.service.bridge_key)
        self.assertGreaterEqual(len(parser.connection['key']),32)
        self.assertEqual(headers['Cache-Control'],'no-store')
        from src.web.server import BUILD_ID
        _,health,_=self.request('/api/health')
        self.assertEqual(health['bridge_protocol'],2)
        self.assertEqual(health['build'],BUILD_ID)
        for headers in ({'Origin':'https://evil.example'},{'Host':'evil.example'}):
            self.assertEqual(self.request('/',headers=headers)[0],403)
        self.assertEqual(self.request('/bridge/status',headers={'Origin':'chrome-extension://'+'a'*32})[0],403)
        self.assertEqual(self.request('/bridge/desktop-pair',{'challenge':'a'*32,'begin':True},
                                     {'Origin':'chrome-extension://'+'a'*32})[0],403)

    def test_connection_failure_is_visible_in_tool_diagnostics(self):
        self.post('/api/bridge/report',dict(phase='error',message='Fixture WebSocket failure',version='1.1.0'))
        status,body,_=self.request('/api/capture/status')
        self.assertEqual(status,200)
        self.assertEqual(body['connection']['phase'],'error')
        self.assertEqual(body['connection']['message'],'Fixture WebSocket failure')
        self.assertFalse(body['connected'])
        self.assertNotIn('key',body['connection'])

    @unittest.skipUnless(test_support.node_executable(),'Node is unavailable')
    def test_web_ready_while_desktop_and_tab_discovery_stall(self):
        result=subprocess.run([test_support.node_executable(),str(ROOT/'testProject/test_auto_discovery.mjs')],
                              capture_output=True,text=True,encoding='utf-8',timeout=6)
        self.assertEqual(result.returncode,0,result.stderr+result.stdout)

    @unittest.skipUnless(test_support.node_executable(),'Node is unavailable')
    def test_extension_automatically_connects_reconnects_and_reports_failure(self):
        result=subprocess.run([test_support.node_executable(),str(ROOT/'testProject/test_connection.mjs')],capture_output=True,text=True,timeout=12)
        self.assertEqual(result.returncode,0,result.stderr+result.stdout)

class BallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ['QT_QPA_PLATFORM']='offscreen'
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def test_click_keeps_edge_position_and_drag_only_moves(self):
        from PySide6.QtTest import QTest
        from PySide6.QtCore import Qt, QPoint
        from PySide6.QtGui import QGuiApplication
        from src.floating import FloatingBall
        old=settings.load().copy()
        settings.set('floating_enabled',True)
        ball=FloatingBall(Mock(), 'http://127.0.0.1:8765/')
        try:
            area=QGuiApplication.primaryScreen().availableGeometry()
            for point in [QPoint(area.left()+20,area.top()+20),QPoint(area.right()-ball.width(),area.bottom()-ball.height())]:
                ball.move(point);self.app.processEvents();before=ball.ball.mapToGlobal(QPoint())
                QTest.mouseClick(ball.ball,Qt.RightButton)
                self.assertEqual(ball.ball.mapToGlobal(QPoint()),before)
                self.assertLessEqual(ball.width(),36);self.assertLessEqual(ball.height(),36)
            event=Mock()
            event.button.return_value=event.buttons.return_value=Qt.LeftButton
            event.globalPosition.return_value.toPoint.return_value=ball.pos()+QPoint(12,12)
            ball.press(event)
            event.globalPosition.return_value.toPoint.return_value=area.center()
            ball.drag(event)
            ball.release(event)
            self.assertEqual(ball.pos(),area.center()-QPoint(12,12))
            self.assertEqual(settings.get("floating_position"),[ball.x(),ball.y()])
            self.assertEqual([c.args[0] for c in ball.service.send_bridge.call_args_list],["show","show"])
        finally:
            ball.close();ball.deleteLater();self.app.processEvents();settings.save(old)

class RuntimeTests(unittest.TestCase):
    def test_open_web_version_uses_frozen_executable_or_source(self):
        from unittest.mock import patch
        from src import paths, runtime
        with patch("subprocess.Popen") as launch:
            with patch.object(sys, "frozen", True, create=True):
                runtime.open_web_version()
                self.assertEqual(launch.call_args.args[0], [sys.executable, "--console"])
            runtime.open_web_version(demo=True)
            command = launch.call_args.args[0]
            self.assertEqual(command[1:], [str(paths.APP_DIR / "main.py"), "--console", "--demo", "--port", "0"])
            self.assertEqual(launch.call_args.kwargs["cwd"], paths.BASE_DIR)

    def test_port_reuse_requires_same_library_and_normal_mode(self):
        # Exercise the actual entry point from two disposable portable copies.
        with tempfile.TemporaryDirectory() as temp, ExitStack() as processes:
            copies = [Path(temp) / name for name in ("First library", "另一份媒体库")]
            for copy in copies:
                shutil.copytree(ROOT / 'app', copy / 'app',
                                ignore=shutil.ignore_patterns('__pycache__', 'bin'))

            def command(copy, port, *args):
                return [sys.executable, str(copy / 'app/main.py'), '--no-floating',
                        '--no-browser', '--port', str(port), *args]

            def start(copy, port, *args):
                child = subprocess.Popen(command(copy, port, *args), stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                                         env={**os.environ, 'PYTHONIOENCODING':'utf-8'})
                def cleanup():
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=8)
                    child.stdout.close()
                processes.callback(cleanup)
                for line in child.stdout:
                    match = re.search(r'Media library: http://127\.0\.0\.1:(\d+)/', line)
                    if match:
                        return child, int(match[1])
                self.fail('Expected a new service for this library')

            def stop(child, port):
                client = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                try:
                    client.request('GET', '/api/bootstrap')
                    token = json.loads(client.getresponse().read())['token']
                    client.request('POST', '/api/shutdown', '{}', {'X-Library-Token': token})
                    self.assertEqual(client.getresponse().status, 200)
                finally:
                    client.close()
                self.assertEqual(child.wait(timeout=10), 0)

            demo, demo_port = start(copies[0], 0, '--demo')
            primary, primary_port = start(copies[0], demo_port)
            self.assertNotEqual(primary_port, demo_port)
            other, other_port = start(copies[1], primary_port)
            self.assertNotEqual(other_port, primary_port)
            for copy in copies:
                self.assertTrue((copy / 'data/library.db').is_file())
            reused = subprocess.run(command(copies[1], other_port), capture_output=True, timeout=8)
            self.assertEqual(reused.returncode, 0)
            self.assertNotIn(b'Media library:', reused.stdout)
            again = subprocess.run(command(copies[1], primary_port), capture_output=True, timeout=8)
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertNotIn(b'Media library:', again.stdout)
            for child, port in ((other, other_port), (primary, primary_port), (demo, demo_port)):
                stop(child, port)

    def test_help_with_legacy_pipe_encoding(self):
        result = subprocess.run([sys.executable, str(ROOT / 'app/main.py'), '--help'],
                                env={**os.environ, 'PYTHONIOENCODING':'cp1252'},
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('本地媒体管理器', result.stdout.decode('utf-8'))

    def test_shutdown_exits_with_an_open_extension_websocket(self):
        # The demo entry isolates paths before importing/using any real catalog.
        process=subprocess.Popen([sys.executable,str(ROOT/'app/main.py'),'--demo','--console','--no-browser','--no-floating','--port','0'],cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',env={**os.environ,'PYTHONIOENCODING':'cp1252'})
        client=None;ws=None
        try:
            line=process.stdout.readline()
            match=re.search(r'http://127.0.0.1:(\d+)/',line)
            self.assertIsNotNone(match,line)
            port=int(match[1]);client=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
            client.request('GET','/api/bootstrap');meta=json.loads(client.getresponse().read());client.close()
            key=meta['settings']['bridge_key']
            ws=socket.create_connection(('127.0.0.1',port),timeout=5)
            request=f'GET /bridge/socket?key={key} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: chrome-extension://'+('a'*32)+'\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: '+base64.b64encode(b'0123456789abcdef').decode()+'\r\nSec-WebSocket-Version: 13\r\n\r\n'
            ws.sendall(request.encode());header=b''
            while b'\r\n\r\n' not in header:header+=ws.recv(1)
            self.assertIn(b'101',header)
            client=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
            client.request('POST','/api/shutdown','{}',{'Content-Type':'application/json','X-Library-Token':meta['token']})
            self.assertEqual(client.getresponse().status,200);client.close()
            code=process.wait(timeout=10)
            self.assertEqual(code,0,process.stderr.read())
        finally:
            if client:client.close()
            if ws:ws.close()
            if process.poll() is None:process.kill();process.wait(timeout=5)
            process.stdout.close();process.stderr.close()

    def test_starting_updated_tool_does_not_silently_reuse_legacy_service(self):
        from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
        import threading
        class Legacy(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                body=json.dumps(dict(application='media-files-manager',version=1)).encode()
                self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        legacy=ThreadingHTTPServer(('127.0.0.1',0),Legacy)
        thread=threading.Thread(target=legacy.serve_forever);thread.start()
        code="import sys;sys.path.insert(0,sys.argv[1]);import test_support;sys.path.insert(0,sys.argv[2]);import main;sys.argv=['main.py','--no-browser','--no-floating','--console','--port',sys.argv[3]];raise SystemExit(main.main())"
        process=subprocess.Popen([sys.executable,'-c',code,str(ROOT/'testProject'),str(ROOT/'app'),str(legacy.server_port)],cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',env={**os.environ,'PYTHONIOENCODING':'utf-8'})
        client=None
        try:
            notice=process.stdout.readline();self.assertIn('旧版本服务',notice)
            match=re.search(r'http://127.0.0.1:(\d+)/',process.stdout.readline());self.assertIsNotNone(match)
            port=int(match[1]);self.assertNotEqual(port,legacy.server_port)
            client=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
            client.request('GET','/api/bootstrap');meta=json.loads(client.getresponse().read());client.close()
            client=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
            client.request('POST','/api/shutdown','{}',{'X-Library-Token':meta['token']});self.assertEqual(client.getresponse().status,200);client.close()
            self.assertEqual(process.wait(timeout=10),0,process.stderr.read())
            self.assertTrue(thread.is_alive(),'Legacy service was stopped without authorization')
        finally:
            if client:client.close()
            if process.poll() is None:process.kill();process.wait(timeout=5)
            process.stdout.close();process.stderr.close();legacy.shutdown();legacy.server_close();thread.join()

    @unittest.skipUnless(os.name=='nt','Windows detached browser launcher')
    def test_browser_launcher_is_detached_from_media_job(self):
        from unittest.mock import patch
        from src import runtime
        with patch.object(runtime,'_child_job',123),patch('subprocess.Popen') as launch:
            self.assertTrue(runtime.open_browser('http://127.0.0.1:8765/'))
            self.assertEqual(launch.call_args.kwargs['creationflags']&0x01000000,0x01000000)
            self.assertEqual(launch.call_args.args[0][-1],'http://127.0.0.1:8765/')
        with patch.object(runtime,'_child_job',123),patch('subprocess.Popen',side_effect=OSError('fixture')):
            self.assertFalse(runtime.open_browser('http://127.0.0.1:8765/'))

    @unittest.skipUnless(os.name=='nt','Windows job lifetime test')
    def test_killing_the_tool_also_ends_its_own_child_process(self):
        import ctypes
        from ctypes import wintypes
        code="import sys,subprocess,time;sys.path.insert(0,sys.argv[1]);from src.runtime import install_child_job;job=install_child_job();child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);print(child.pid,flush=True);time.sleep(60)"
        process=subprocess.Popen([sys.executable,'-c',code,str(ROOT/'app')],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        handle=None
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.OpenProcess.argtypes=(wintypes.DWORD,wintypes.BOOL,wintypes.DWORD);kernel.OpenProcess.restype=wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes=(wintypes.HANDLE,wintypes.DWORD)
        kernel.TerminateProcess.argtypes=(wintypes.HANDLE,wintypes.UINT);kernel.CloseHandle.argtypes=(wintypes.HANDLE,)
        try:
            value=process.stdout.readline().strip()
            self.assertTrue(value.isdecimal(),process.stderr.read() if not value else value)
            handle=kernel.OpenProcess(0x100001,False,int(value))
            self.assertTrue(handle)
            process.terminate();process.wait(timeout=5)
            self.assertEqual(kernel.WaitForSingleObject(handle,5000),0,'Child survived parent termination')
        finally:
            if process.poll() is None:process.kill();process.wait(timeout=5)
            if handle:
                if kernel.WaitForSingleObject(handle,0)!=0:kernel.TerminateProcess(handle,1)
                kernel.CloseHandle(handle)
            process.stdout.close();process.stderr.close()

del Helpers
if __name__=='__main__':unittest.main()
