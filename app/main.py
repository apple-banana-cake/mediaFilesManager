"""媒体文件管理器入口。"""

import sys
import os
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

def _existing_service(port):
    import json
    from http.client import HTTPConnection, HTTPException
    # Do not send a loopback probe through environment proxies or follow redirects.
    connection = HTTPConnection("127.0.0.1", port, timeout=.7)
    try:
        connection.request("GET", "/api/health")
        with connection.getresponse() as response:
            if response.status != 200:
                return {}
            info = json.load(response)
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError, HTTPException):
        return {}
    finally:
        connection.close()


def main() -> int:
    import argparse
    from src import paths
    from src.library_lock import try_lock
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
    parser.add_argument("--port", type=int, help="网页版默认8765，桌面版默认8766，0为自动选择")
    parser.add_argument("--demo", action="store_true", help="使用临时合成媒体预览，不访问真实媒体库")
    args = parser.parse_args()
    args.mode = "desktop" if args.desktop else "web"
    if args.port is None:
        args.port = 8766 if args.desktop else 8765
    if args.demo:
        return _serve(args, None)
    paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
    # The first byte is the process lock. The remainder publishes its active port.
    marker = paths.DATA_DIR / (".service-" + args.mode)
    with marker.open("a+b", buffering=0) as handle:
        deadline = time.monotonic() + 20
        while not try_lock(handle):
            handle.seek(1)
            raw = handle.read(12).strip()
            if raw.isdigit():
                port = int(raw)
                health = _existing_service(port)
                if (health.get("build") == BUILD_ID and health.get("library_id") == paths.library_id(paths.DB_PATH)
                        and health.get("runtime_mode") == args.mode and health.get("demo") is False and health.get("bridge_protocol") == 2):
                    return _open_existing(args, port, health["library_id"])
                if (health.get("runtime_mode") == args.mode and health.get("build") != BUILD_ID
                        and health.get("library_id") == paths.library_id(paths.DB_PATH)):
                    raise RuntimeError("请先退出现有的同类型旧版服务，再打开更新后的工具")
            if time.monotonic() >= deadline:
                raise RuntimeError("媒体库的服务正在启动或退出，请稍后重试")
            time.sleep(.1)
        handle.truncate(1)
        return _serve(args, handle)


def _open_existing(args, port, library_id):
    from src.runtime import activate_desktop, open_browser
    url = f"http://127.0.0.1:{port}/"
    if args.desktop:
        deadline = time.monotonic() + 12
        while not activate_desktop(library_id, port):
            if time.monotonic() >= deadline:
                raise RuntimeError("桌面窗口尚未就绪，请稍后重试")
            time.sleep(.1)
    elif not args.no_browser:
        open_browser(url)
    return 0


def _run_windows(url, library_id, args, service, worker):
    import signal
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
    try:
        if args.desktop:
            def busy():
                with service.lock:
                    return any(task["status"] in ("queued", "running") for task in service.tasks.values())
            window = DesktopWindow(url, library_id, demo=args.demo, busy=busy, service=service)
            window.finished.connect(app.quit)
            window.show()
        if service and os.name == "nt" and not args.no_floating and not args.demo:
            ball = FloatingBall(service, url, show_window=window.present if window else None)
        worker.start()
        timer.timeout.connect(lambda: None if worker.is_alive() else app.exit(0))
        timer.start(250)
        previous = signal.signal(signal.SIGINT, lambda *_: app.exit(0))
        try:
            app.exec()
        finally:
            signal.signal(signal.SIGINT, previous)
    finally:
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
            if same_build and same_library and existing.get("demo") is False and existing.get("runtime_mode") == args.mode:
                return _open_existing(args, args.port, existing["library_id"])
            reason = "所选端口已由另一个媒体管理器服务使用" if same_build else "检测到旧版本服务"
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
    from src.library_lock import LibraryLock
    mutations = LibraryLock(paths.DATA_DIR / ".library-write.lock")
    diagnostics = DiagnosticLog(paths.DATA_DIR / "logs" / "desktop" if args.desktop else None)
    diagnostics.event("application.start",version=BUILD_ID)
    try:
        with mutations:
            peer_mode = "web" if args.desktop else "desktop"
            peer = LibraryLock(paths.DATA_DIR / (".service-" + peer_mode))
            database = Database(recovery_guard=peer)
        service = LibraryService(database, diagnostics, runtime_mode=args.mode, mutations=mutations)
    except Exception as exc:
        import traceback
        diagnostics.event("application.failed", "ERROR",error_type=type(exc).__name__,trace=traceback.format_exc())
        diagnostics.close()
        raise
    service.demo = args.demo
    server = None
    worker = None
    try:
        try:
            server = LocalServer(("127.0.0.1", args.port), service)
        except OSError as exc:
            import errno
            occupied = exc.errno in (errno.EADDRINUSE, 10048) or getattr(exc, "winerror", None) == 10013
            if not args.port or not occupied:
                raise
            server = LocalServer(("127.0.0.1", 0), service)
        server.advertise_port()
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
