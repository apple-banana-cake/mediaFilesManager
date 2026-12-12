"""A small native shortcut ball for the web app, not a desktop library UI."""
import os
from .runtime import open_browser
from PySide6.QtCore import Qt, QTimer, QPoint, QSize
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import QWidget, QPushButton, QVBoxLayout, QToolTip
from . import settings
from .paths import APP_ICON

class FloatingBall(QWidget):
    def __init__(self,service,url,show_window=None):
        super().__init__(None,Qt.Tool|Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint|Qt.WindowDoesNotAcceptFocus)
        self.service,self.url=service,url
        self.show_window=show_window
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        mode = "桌面版" if show_window else "网页版"
        self.enabled_key = "desktop_floating_enabled" if show_window else "floating_enabled"
        self.position_key = "desktop_floating_position" if show_window else "floating_position"
        self.setWindowTitle(mode + "媒体管理器快捷功能")
        self.anchor=None;self.moved=False
        self.layout=QVBoxLayout(self);self.layout.setContentsMargins(2,2,2,2);self.layout.setSpacing(0)
        self.ball = QPushButton()
        self.ball.setFixedSize(32, 32)
        self.ball.setIcon(QIcon(str(APP_ICON)))
        self.ball.setIconSize(QSize(26, 26))
        self.ball.setStyleSheet("QPushButton{background:#123d36;border:1px solid #a3bfb5;border-radius:16px;padding:0}")
        self.ball.setToolTip(mode + " · 左键获取当前作品，右键显示工具，拖动移动浮球")
        self.ball.setAccessibleName("获取到" + mode)
        self.layout.addWidget(self.ball,0,Qt.AlignRight)
        self.ball.mousePressEvent=self.press;self.ball.mouseMoveEvent=self.drag;self.ball.mouseReleaseEvent=self.release
        self.setFixedSize(36,36)
        self.last_external_is_chrome=False
        area=QGuiApplication.primaryScreen().availableGeometry()
        pos=settings.get(self.position_key,[])
        self.move(*(pos or [area.right()-80,area.center().y() + (44 if show_window else 0)]))
        self.timer=QTimer(self);self.timer.timeout.connect(self.sync);self.timer.start(700);self.clamp();self.sync()

    def press(self,event):
        if event.button()==Qt.LeftButton:
            self.check_foreground()
            self.anchor=event.globalPosition().toPoint()-self.pos()
            self.moved=False

    def drag(self,event):
        if self.anchor is not None and event.buttons()&Qt.LeftButton:
            delta=event.globalPosition().toPoint()-self.anchor
            if (delta-self.pos()).manhattanLength()>4:self.moved=True;self.move(delta)

    def release(self,event):
        if event.button()==Qt.RightButton:
            self.trigger("show")
            return
        if event.button()!=Qt.LeftButton or self.anchor is None:return
        self.anchor=None
        if self.moved:
            self.clamp();settings.set(self.position_key,[self.x(),self.y()])
        else:self.trigger("capture")

    def clamp(self):
        screen=QGuiApplication.screenAt(self.pos()) or QGuiApplication.primaryScreen()
        area=screen.availableGeometry()
        self.move(max(area.left(),min(self.x(),area.right()-self.width())),max(area.top(),min(self.y(),area.bottom()-self.height())))

    def closeEvent(self,event):
        self.timer.stop()
        super().closeEvent(event)

    def check_foreground(self):
        if os.name=="nt":
            import ctypes
            from ctypes import wintypes
            user=ctypes.WinDLL("user32");kernel=ctypes.WinDLL("kernel32")
            user.GetForegroundWindow.restype=wintypes.HWND
            process=wintypes.DWORD()
            user.GetWindowThreadProcessId.argtypes=(wintypes.HWND,ctypes.POINTER(wintypes.DWORD))
            user.GetWindowThreadProcessId(user.GetForegroundWindow(),ctypes.byref(process))
            if process.value and process.value!=os.getpid():
                self.last_external_is_chrome=False
                kernel.OpenProcess.restype=wintypes.HANDLE
                handle=kernel.OpenProcess(0x1000,False,process.value)
                if handle:
                    try:
                        text=ctypes.create_unicode_buffer(4096);length=wintypes.DWORD(len(text))
                        kernel.QueryFullProcessImageNameW.argtypes=(wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD))
                        if kernel.QueryFullProcessImageNameW(handle,0,text,ctypes.byref(length)):
                            self.last_external_is_chrome=text.value.lower().endswith("\\chrome.exe")
                    finally:
                        kernel.CloseHandle.argtypes=(wintypes.HANDLE,);kernel.CloseHandle(handle)

    def sync(self):
        self.check_foreground()
        self.setVisible(settings.get(self.enabled_key,True))

    def trigger(self,action):
        try:
            if action=="show" and self.show_window:
                self.show_window()
                return
            if action.startswith("capture") and os.name=="nt" and not self.last_external_is_chrome:
                raise ValueError("请先在 Chrome 中打开要获取的作品，并将该窗口置于前台")
            if action=="show" and self.service.bridge_queue is None:
                if not open_browser(self.url):raise ValueError("请在浏览器打开："+self.url)
            else:self.service.send_bridge(action)
        except Exception as exc:QToolTip.showText(self.mapToGlobal(QPoint(0,0)),str(exc),self)
