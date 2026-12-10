"""Native window around the existing local media interface."""
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QLockFile, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QKeySequence, QPalette
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMainWindow, QMessageBox

from . import paths, runtime, settings


def style_desktop_scrollbars(app):
    # Qt's file pickers share the application's widget style, including their tree views.
    dark = app.palette().color(QPalette.Base).lightness() < 128
    colors = ("#607b6b", "#85a38f", "#9ac9ae") if dark else ("#80968b", "#537566", "#296d58")
    app.setStyleSheet("""
        QScrollBar { background: transparent; border: none; }
        QScrollBar:vertical { width: 10px; }
        QScrollBar:horizontal { height: 10px; }
        QScrollBar::handle { background: %s; border-radius: 3px; }
        QScrollBar::handle:vertical { min-height: 28px; margin: 0 2px; }
        QScrollBar::handle:horizontal { min-width: 28px; margin: 2px 0; }
        QScrollBar::handle:hover { background: %s; }
        QScrollBar::handle:pressed { background: %s; }
        QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
        QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
    """ % colors)


class LibraryPage(QWebEnginePage):
    def __init__(self, window, view):
        super().__init__(window.profile, view)
        self.window = window
        self.setBackgroundColor(QColor("#17211e" if settings.get("theme") == "dark" else "#f7f9f8"))
        self.settings().setAttribute(QWebEngineSettings.FullScreenSupportEnabled, True)
        self.settings().setAttribute(QWebEngineSettings.JavascriptCanAccessClipboard, True)
        self.newWindowRequested.connect(self.open_link)

    def local(self, url):
        return (url.scheme(), url.host(), url.port()) == ("http", "127.0.0.1", self.window.origin.port())

    def open_link(self, request):
        url = request.requestedUrl()
        if not request.isUserInitiated():
            return
        if self.local(url):
            if url.path() == "/connect-chrome":
                self.window.connect_chrome()
            elif url.fragment() == "desktop-player" and url.path().startswith(("/media/", "/staged/")):
                url.setFragment("")
                self.window.play_media(url)
            else:
                self.window.open_reference(url)
        elif url.scheme() in ("https", "http"):
            runtime.open_browser(url.toString(QUrl.FullyEncoded))

    def acceptNavigationRequest(self, url, kind, main_frame):
        if self.local(url):
            return True
        if main_frame and kind == self.NavigationType.NavigationTypeLinkClicked and url.scheme() in ("http", "https"):
            runtime.open_browser(url.toString(QUrl.FullyEncoded))
        return False


class DesktopWindow(QMainWindow):
    finished = Signal()

    def __init__(self, url, library_id, *, demo=False, busy=None):
        super().__init__()
        self.origin = QUrl(url)
        self.busy = busy
        self.closing = False
        self.downloads = set()
        self.references = set()
        self.player_window = None
        self.windowed_state = Qt.WindowNoState
        # Windows named pipes may have multiple listeners. Only one process may
        # open a library's persistent WebEngine profile at a time.
        self.profile_lock = QLockFile(str(paths.DATA_DIR / ".desktop-window.lock"))
        self.profile_lock.setStaleLockTime(0)
        if not self.profile_lock.tryLock(0):
            raise RuntimeError("此媒体库的桌面窗口正在启动或退出，请稍后重试。")
        self.channel = QLocalServer(self)
        self.channel.setSocketOptions(QLocalServer.UserAccessOption)
        if not self.channel.listen(runtime.desktop_channel(library_id, self.origin.port())):
            self.profile_lock.unlock()
            raise RuntimeError("无法注册桌面窗口：" + self.channel.errorString())
        self.channel.newConnection.connect(self.activate_pending)
        self.profile = QWebEngineProfile(self) if demo else QWebEngineProfile("mfm-" + library_id, self)
        if not demo:
            self.profile.setPersistentStoragePath(str(paths.DATA_DIR / ".desktop-profile"))
            self.profile.setHttpCacheType(QWebEngineProfile.MemoryHttpCache)
        self.profile.setHttpUserAgent(self.profile.httpUserAgent() + " MediaFilesManagerDesktop")
        self.profile.downloadRequested.connect(self.save_download)

        self.setWindowTitle("媒体管理器")
        self.resize(1240, 820)
        self.view = self.create_view(self)
        self.setCentralWidget(self.view)
        self.view.page().windowCloseRequested.connect(self.close_approved)
        window_menu = self.menuBar().addMenu("窗口")
        for label, shortcut, callback in (
            ("后退", "Alt+Left", self.view.back), ("前进", "Alt+Right", self.view.forward),
            ("刷新", "F5", self.view.reload), ("全屏", "F11", self.toggle_fullscreen),
        ):
            action = window_menu.addAction(label, QKeySequence(shortcut), callback)
            if shortcut == "F11":
                action.setAutoRepeat(False)
        window_menu.addSeparator()
        window_menu.addAction("在浏览器中打开", lambda: runtime.open_browser(self.view.url().toString()))
        self.menuBar().addAction("连接 Chrome 采集扩展", self.connect_chrome)
        if QApplication.platformName() == "windows":
            runtime.disable_window_transitions(int(self.winId()))
        self.view.load(self.origin)

    def create_view(self, parent):
        view = QWebEngineView(parent)
        page = LibraryPage(self, view)
        view.setPage(page)
        # Media fullscreen is nested inside the current window state (including F11).
        restore_state = None
        def fullscreen(request):
            nonlocal restore_state
            request.accept()
            host = view.window()
            view.setProperty("mediaFullscreen", request.toggleOn())
            if request.toggleOn():
                if restore_state is None:
                    restore_state = host.windowState()
                    if not host.isFullScreen():
                        host.setWindowState(restore_state | Qt.WindowFullScreen)
            elif restore_state is not None:
                if host.windowState() != restore_state:
                    host.setWindowState(restore_state)
                restore_state = None
        page.fullScreenRequested.connect(fullscreen)
        return view

    def toggle_fullscreen(self):
        page = self.view.page()
        if self.view.property("mediaFullscreen"):
            page.triggerAction(QWebEnginePage.ExitFullScreen)
        elif self.isFullScreen():
            self.setWindowState(self.windowed_state)
        else:
            self.windowed_state = self.windowState()
            self.setWindowState(self.windowed_state | Qt.WindowFullScreen)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange and hasattr(self, "view") and not self.closing:
            self.view.page().runJavaScript("document.body && getComputedStyle(document.body).getPropertyValue('--bg').trim()",
                                           0, self.update_background)

    def update_background(self, color):
        if not self.closing and isinstance(color, str) and QColor.isValidColorName(color):
            shade = QColor(color)
            if self.view.page().backgroundColor() != shade:
                self.view.page().setBackgroundColor(shade)
            palette = self.view.palette()
            if palette.color(QPalette.Window) != shade:
                palette.setColor(QPalette.Window, shade)
                self.view.setPalette(palette)

    def activate_pending(self):
        while self.channel.hasPendingConnections():
            self.channel.nextPendingConnection().deleteLater()
        self.present()

    def present(self):
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def connect_chrome(self):
        url = self.origin.resolved(QUrl("/connect-chrome")).toString()
        if not runtime.open_chrome_pairing(url):
            QInputDialog.getText(self, "连接 Chrome 采集扩展", "请复制地址，在已安装采集扩展的 Chrome 中打开：", text=url)

    def open_reference(self, url):
        view = self.create_view(self)
        view.setWindowFlag(Qt.Window)
        view.setAttribute(Qt.WA_DeleteOnClose)
        view.resize(960, 720)
        view.titleChanged.connect(view.setWindowTitle)
        view.destroyed.connect(lambda: self.references.discard(view))
        self.references.add(view)
        if QApplication.platformName() == "windows":
            runtime.disable_window_transitions(int(view.winId()))
        view.load(url)
        view.show()

    def play_media(self, url):
        if self.player_window is None:
            from .desktop_player import DesktopPlayer
            self.player_window = DesktopPlayer(self)
        self.player_window.play(url)

    def save_download(self, request):
        filename, _ = QFileDialog.getSaveFileName(self, "保存下载文件",
            str(Path(request.downloadDirectory()) / Path(request.suggestedFileName()).name))
        if not filename:
            request.cancel()
            return
        path = Path(filename)
        request.setDownloadDirectory(str(path.parent))
        request.setDownloadFileName(path.name)
        self.downloads.add(request)
        def done():
            if not request.isFinished():
                return
            self.downloads.discard(request)
            if request.state() == request.DownloadState.DownloadInterrupted:
                QMessageBox.warning(self, "下载未完成", request.interruptReasonString())
            elif request.state() == request.DownloadState.DownloadCompleted:
                self.statusBar().showMessage("已保存到 " + str(path), 5000)
        request.isFinishedChanged.connect(done)
        request.accept()

    def closeEvent(self, event):
        if self.closing:
            event.accept()
            return
        event.ignore()
        service_busy = self.busy and self.busy()
        if self.downloads or service_busy:
            message = "关闭窗口将退出本地服务，运行中的后台任务会请求取消。" if service_busy else ""
            if self.downloads:
                message += "本窗口仍在下载的文件将中断。"
            if QMessageBox.question(self, "任务正在进行", message + "确定关闭？",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        # Chromium runs the editor's beforeunload handler before emitting windowCloseRequested.
        self.view.page().triggerAction(QWebEnginePage.RequestClose)

    def close_approved(self):
        self.closing = True
        self.close()
        self.finished.emit()

    def dispose(self):
        self.closing = True
        self.channel.close()
        if self.player_window:
            self.player_window.close()
        for view in list(self.references):
            view.deleteLater()
        self.view.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.profile.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.profile_lock.unlock()
        self.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
