"""媒体文件管理器入口。"""

import sys
import os
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

def _existing_service(port):
    import json
    from urllib.request import urlopen
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=.7) as response:
            info = json.load(response)
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError):
        return {}


def _lock_library(handle):
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (PermissionError, BlockingIOError):
        return False


def main() -> int:
    import argparse
    from src import paths
    from src.web.server import BUILD_ID

    for stream in (sys.stdout, sys.stderr):
        if getattr(stream, "encoding", None) and hasattr(stream, "reconfigure"):
            try:
                "媒体库".encode(stream.encoding)
            except UnicodeEncodeError:
                stream.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="本地媒体管理器 · 网页与桌面窗口")
    parser.add_argument("--no-floating", action="store_true", help="不启动桌面浮球")
    parser.add_argument("--console", action="store_true", help="兼容网页启动器的终端参数")
    display = parser.add_mutually_exclusive_group()
    display.add_argument("--no-browser", action="store_true", help="仅启动服务")
    display.add_argument("--desktop", action="store_true", help="以独立桌面窗口打开媒体库")
    parser.add_argument("--port", type=int, default=8765, help="端口；默认8765，0为自动选择")
    parser.add_argument("--demo", action="store_true", help="使用临时合成媒体预览，不访问真实媒体库")
    args = parser.parse_args()
    if args.demo:
        return _serve(args, None)
    paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
    # The first byte is the process lock. The remainder publishes its active port.
    marker = paths.DATA_DIR / (".service-" + BUILD_ID)
    with marker.open("a+b", buffering=0) as handle:
        deadline = time.monotonic() + 20
        while not _lock_library(handle):
            handle.seek(1)
            raw = handle.read(12).strip()
            if raw.isdigit():
                port = int(raw)
                health = _existing_service(port)
                if (health.get("build") == BUILD_ID and health.get("library_id") == paths.library_id(paths.DB_PATH)
                        and health.get("demo") is False and health.get("bridge_protocol") == 2):
                    return _open_existing(args, port, health["library_id"])
            if time.monotonic() >= deadline:
                raise RuntimeError("媒体库的服务正在启动或退出，请稍后重试")
            time.sleep(.1)
        handle.truncate(1)
        return _serve(args, handle)


def _open_existing(args, port, library_id):
    from src.runtime import activate_desktop, open_browser
    url = f"http://127.0.0.1:{port}/"
    if args.desktop:
        if not activate_desktop(library_id, port):
            _run_windows(url, library_id, args, None, None)
    elif not args.no_browser:
        open_browser(url)
    return 0


def _watch_service(port, library_id, stop):
    """An attached window follows its service, including a server on a custom port."""
    import http.client
    import json
    while not stop.wait(1):
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            client.request("GET", "/api/health")
            response = client.getresponse()
            if response.status == 200 and json.loads(response.read()).get("library_id") != library_id:
                return
        except ConnectionRefusedError:
            return
        except (OSError, http.client.HTTPException, ValueError):
            continue
        finally:
            client.close()


def _run_windows(url, library_id, args, service, worker):
    import signal
    import threading
    from urllib.parse import urlsplit
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication
    from src.paths import APP_ICON
    from src.floating import FloatingBall
    if args.desktop:
        from src.desktop import DesktopWindow, style_desktop_scrollbars
        QApplication.setAttribute(Qt.AA_DontUseNativeDialogs)
        if os.name == "nt":
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MediaFilesManager.Desktop")
    app = QApplication.instance() or QApplication(sys.argv[:1])
    if args.desktop:
        style_desktop_scrollbars(app)
    app.setWindowIcon(QIcon(str(APP_ICON)))
    app.setQuitOnLastWindowClosed(False)
    window = ball = None
    timer = QTimer()
    stop = threading.Event()
    try:
        if args.desktop:
            def busy():
                with service.lock:
                    return any(task["status"] in ("queued", "running") for task in service.tasks.values())
            try:
                window = DesktopWindow(url, library_id, demo=args.demo, busy=busy if service else None)
            except RuntimeError:
                from src.runtime import activate_desktop
                if not service and activate_desktop(library_id, urlsplit(url).port):
                    return
                raise
            window.finished.connect(app.quit)
            window.show()
        if service and os.name == "nt" and not args.no_floating and not args.demo:
            ball = FloatingBall(service, url, show_window=window.present if window else None)
        if worker is None:
            worker = threading.Thread(target=_watch_service, args=(urlsplit(url).port, library_id, stop), daemon=True)
        worker.start()
        timer.timeout.connect(lambda: None if worker.is_alive() else app.exit(0))
        timer.start(250)
        previous = signal.signal(signal.SIGINT, lambda *_: app.exit(0))
        try:
            app.exec()
        finally:
            signal.signal(signal.SIGINT, previous)
    finally:
        stop.set()
        timer.stop()
        if window:
            window.dispose()
        if ball:
            ball.close()


def _serve(args, marker):
    from src.runtime import open_browser
    from src import paths
    from src.db import Database
    from src.web.server import LibraryService, LocalServer, BUILD_ID
    # A second launch should bring the existing web tool forward, not fail on its port.
    if args.port and not args.demo:
        existing = _existing_service(args.port)
        if existing.get("application") == "media-files-manager":
            same_build = existing.get("bridge_protocol") == 2 and existing.get("build") == BUILD_ID
            same_library = existing.get("library_id") == paths.library_id(paths.DB_PATH)
            if same_build and same_library and existing.get("demo") is False:
                return _open_existing(args, args.port, existing["library_id"])
            reason = "检测到其他媒体库或演示服务" if same_build else "检测到旧版本服务"
            if sys.stdout:
                print(f"{reason}，原页面会保留，本次将在新地址打开当前媒体库。", flush=True)
            args.port = 0
    sandbox = None
    if args.demo:
        from src.web.demo import prepare_demo
        sandbox = prepare_demo()
    from src.runtime import install_child_job
    child_job=None
    try:child_job=install_child_job()
    except OSError as exc:
        print(f"无法启用子进程联动退出：{exc}。请使用Ctrl+C或设置中的退出服务。",file=sys.stderr,flush=True)
    paths.ensure_dirs()
    from src.diagnostics import DiagnosticLog
    diagnostics = DiagnosticLog()
    diagnostics.event("application.start",version=BUILD_ID)
    try:
        database = Database()
        service = LibraryService(database, diagnostics)
    except Exception as exc:
        import traceback
        diagnostics.event("application.failed", "ERROR",error_type=type(exc).__name__,trace=traceback.format_exc())
        diagnostics.close()
        raise
    service.demo = args.demo
    server = None
    worker = None
    try:
        server = LocalServer(("127.0.0.1", args.port), service)
        if marker is not None:
            marker.seek(1)
            marker.write(str(server.server_port).encode("ascii"))
        url = f"http://127.0.0.1:{server.server_port}/"
        if sys.stdout:
            print(f"Media library: {url}", flush=True)
            print("关闭桌面窗口将退出本次服务，也可在此按 Ctrl+C。" if args.desktop else
                  "工具正在运行。关闭网页只关闭页面；在此按Ctrl+C或在网页设置中退出服务，可结束服务与浮球。",flush=True)
        if not args.no_browser and not args.desktop:
            if not open_browser(url):print("请在浏览器手动打开："+url,flush=True)
        if not args.demo:
            service.submit("启动路径检索", lambda cancel, progress, tid: database.scan_media_files(cancel_event=cancel, progress_cb=progress))
        if args.desktop or (os.name=="nt" and not args.no_floating and not args.demo):
            import threading
            worker=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.2},daemon=True)
            _run_windows(url, service.library_id, args, service, worker)

        else:
            server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        import traceback
        diagnostics.event("application.failed", "ERROR",error_type=type(exc).__name__,trace=traceback.format_exc())
        raise
    finally:
        if sys.stdout:print("正在退出，等待当前文件处理结束并关闭服务…",flush=True)
        if worker is not None and worker.is_alive():
            server.shutdown();worker.join()
        # Signal long-lived requests, then join them before removing staged files.
        service.close(wait_for_requests=server.server_close if server else None)
        database.close()
        if sandbox:
            sandbox.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
