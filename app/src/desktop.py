"""Native window around the existing local media interface."""
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QLockFile, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QKeySequence, QPalette
from PySide6.QtNetwork import QLocalServer, QNetworkAccessManager, QNetworkRequest
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QInputDialog,
                               QLabel, QMainWindow, QMessageBox, QPushButton, QScrollBar, QWidget)

from . import paths, runtime, settings
from .web.bridge import CAPTURE_EXTENSION_ORIGIN


class ScrollbarActivity(QObject):
    """Watch Qt's own scrollbars, including those created lazily by file dialogs."""

    def eventFilter(self, widget, event):
        if event.type() == QEvent.Show and isinstance(widget, QScrollBar) and not widget.property("mfmTracked"):
            widget.setProperty("mfmTracked", True)
            timer = QTimer(widget)
            timer.setSingleShot(True)

            def show_thumb(*_):
                if not widget.property("mfmMoving"):
                    widget.setProperty("mfmMoving", True)
                    widget.style().polish(widget)
                    widget.update()
                timer.start(400)

            def hide_thumb():
                widget.setProperty("mfmMoving", False)
                widget.style().polish(widget)
                widget.update()

            widget.valueChanged.connect(show_thumb)
            timer.timeout.connect(hide_thumb)
        return False


def style_desktop_scrollbars(app):
    # Qt's file pickers share the application's widget style, including their tree views.
    dark = app.palette().color(QPalette.Base).lightness() < 128
    color = "#8ba99b" if dark else "#80968b"
    if not app.findChild(ScrollbarActivity):
        app.installEventFilter(ScrollbarActivity(app))
    app.setStyleSheet("""
        QScrollBar { background: transparent; border: none; }
        QScrollBar:vertical { width: 4px; }
        QScrollBar:horizontal { height: 4px; }
        QScrollBar::handle { background: transparent; border-radius: 2px; }
        QScrollBar[mfmMoving="true"]::handle { background: %s; }
        QScrollBar::handle:vertical { min-height: 28px; }
        QScrollBar::handle:horizontal { min-width: 28px; }
        QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
        QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
    """ % color)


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
                if url.fragment() == "retry":
                    self.window.retry_chrome()
                else:
                    self.window.connect_chrome()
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
    pair_requested = Signal(str)

    def __init__(self, url, library_id, *, demo=False, busy=None, service=None):
        super().__init__()
        self.origin = QUrl(url)
        self.demo = demo
        self.busy = busy
        self.service = service
        self.pair_bar = None
        self.pair_help = None
        self.closing = False
        self.downloads = set()
        self.references = set()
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
        self.close_network = QNetworkAccessManager(self)
        self.checking_close = False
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
        window_menu.addAction("打开网页版", self.open_web_version)
        connect_action = self.menuBar().addAction("连接 Chrome 采集扩展", self.connect_chrome)
        connect_action.setStatusTip("查看 Chrome 采集扩展的自动连接状态")
        if self.origin.port() != 8766:
            self.statusBar().showMessage(f"Chrome 扩展连接此桌面版的端口为 {self.origin.port()}")
        if QApplication.platformName() == "windows":
            runtime.disable_window_transitions(int(self.winId()))
        if service is not None:
            self.pair_requested.connect(self.show_pair_request)
            service.desktop_pair_prompt = self.pair_requested.emit
        self.view.load(self.origin)

    def show_pair_request(self, challenge):
        # Leave the Chrome popup and the current media editor in place.
        if self.pair_help is not None:
            self.pair_help.hide()
        if self.pair_bar is None:
            self.pair_bar = QWidget(self)
            layout = QHBoxLayout(self.pair_bar)
            layout.setContentsMargins(4, 0, 4, 0)
            self.pair_label = QLabel()
            layout.addWidget(self.pair_label)
            for text, decision in (("允许连接", True), ("拒绝", False)):
                button = QPushButton(text)
                button.clicked.connect(lambda checked=False, allowed=decision: self.answer_pair(allowed))
                layout.addWidget(button)
            self.statusBar().addPermanentWidget(self.pair_bar)
            self.pair_timer = QTimer(self.pair_bar)
            self.pair_timer.setSingleShot(True)
            self.pair_timer.timeout.connect(lambda: self.answer_pair(False))
        self.pair_challenge = challenge
        self.pair_label.setText(f"Chrome 采集扩展请求连接。请核对扩展中的编号 {challenge[-6:].upper()}")
        self.pair_bar.show()
        self.pair_timer.start(60000)

    def answer_pair(self, allowed):
        self.service.decide_pair(self.pair_challenge, allowed)
        self.pair_timer.stop()
        self.pair_bar.hide()

    def open_web_version(self):
        try:
            runtime.open_web_version(self.demo)
        except OSError as error:
            QMessageBox.warning(self, "未能打开网页版", str(error))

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
        if self.pair_help is None:
            box = QMessageBox(self)
            box.setWindowModality(Qt.NonModal)
            box.setWindowTitle("连接 Chrome 采集扩展")
            box.setInformativeText(f"启用新版扩展后会自动检测网页版和桌面版。打开作品面板可立即检测，在「采集到」选择接收端。此桌面窗口的端口为 {self.origin.port()}。")
            box.addButton("关闭", QMessageBox.RejectRole)
            box.addButton("重新检测两端", QMessageBox.ActionRole).clicked.connect(self.retry_chrome)
            box.addButton("使用浏览器连接页", QMessageBox.ActionRole).clicked.connect(self.open_pairing_page)
            self.pair_help = box
        connected = self.service is not None and self.service.bridge_queue is not None
        self.pair_help.setText("Chrome 采集扩展已连接桌面版。" if connected else "正在等待 Chrome 采集扩展自动连接。")
        self.pair_help.show()
        self.pair_help.raise_()

    def open_pairing_page(self):
        url = self.origin.resolved(QUrl("/connect-chrome")).toString()
        if not runtime.open_chrome_pairing(url):
            QInputDialog.getText(self, "连接 Chrome 采集扩展", "请复制地址，在已安装采集扩展的 Chrome 中打开：", text=url)

    def retry_chrome(self):
        if self.service and self.service.bridge_queue is not None:
            try:
                self.service.send_bridge("discover")
                self.statusBar().showMessage("已请求采集扩展重新检测两端。", 4000)
            except ValueError as error:
                self.statusBar().showMessage(str(error), 4000)
        elif not runtime.open_chrome_pairing(CAPTURE_EXTENSION_ORIGIN + "/options.html"):
            self.statusBar().showMessage("打开已安装采集扩展的浏览器即可检测两端。", 6000)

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
        if self.checking_close:
            return
        self.checking_close = True
        route = "/api/capture/status?closing=" + ("service" if self.busy else "window")
        request = QNetworkRequest(self.origin.resolved(QUrl(route)))
        request.setTransferTimeout(2500)
        reply = self.close_network.get(request)
        reply.finished.connect(lambda: self.confirm_close(reply))

    def confirm_close(self, reply):
        import json
        try:
            pending = json.loads(bytes(reply.readAll())).get("pending_count", 0)
        except (ValueError, AttributeError):
            pending = None
        reply.deleteLater()
        self.checking_close = False
        if self.closing:
            return
        service_busy = self.busy and self.busy()
        if self.downloads or service_busy or pending is None or pending:
            message = "关闭窗口将退出本地服务，运行中的后台任务会请求取消。" if service_busy else ""
            if pending:
                message += f"还有 {pending} 批导入未完成。已接收的文件和保存的草稿会保留在本机，下次可继续导入。"
            elif pending is None:
                message += "未能确认是否还有未完成的导入。"
            if self.downloads:
                message += "本窗口仍在下载的文件将中断。"
            if QMessageBox.question(self, "关闭媒体管理器", message + "确定关闭？",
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
        if self.service is not None:
            with self.service.lock:
                self.service.desktop_pair_prompt = None
                self.service.pending_pair = None
        self.channel.close()
        for view in list(self.references):
            view.deleteLater()
        self.view.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.profile.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.profile_lock.unlock()
        self.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
