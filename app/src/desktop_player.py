"""Native playback for media that the embedded web engine cannot decode."""
from PySide6.QtCore import Qt, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget


class DesktopPlayer(QWidget):
    def __init__(self, parent):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("媒体播放器")
        self.resize(800, 520)
        layout = QVBoxLayout(self)
        self.video = QVideoWidget(self)
        layout.addWidget(self.video, 1)
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.toggle = QPushButton("播放")
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setAccessibleName("播放进度")
        controls.addWidget(self.toggle)
        controls.addWidget(self.seek, 1)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        loop = QCheckBox("循环播放")
        loop.toggled.connect(lambda checked: self.player.setLoops(QMediaPlayer.Infinite.value if checked else 1))
        mute = QCheckBox("静音")
        mute.toggled.connect(self.audio.setMuted)
        controls.addWidget(loop)
        controls.addWidget(mute)
        self.toggle.clicked.connect(self.toggle_playback)
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.player.durationChanged.connect(lambda duration: self.seek.setRange(0, min(duration, 2147483647)))
        self.player.positionChanged.connect(lambda pos: None if self.seek.isSliderDown() else self.seek.setValue(min(pos, 2147483647)))
        self.player.playbackStateChanged.connect(lambda state: self.toggle.setText(
            "暂停" if state == QMediaPlayer.PlayingState else "播放"))
        self.player.errorOccurred.connect(lambda error, reason: self.message.setText("无法播放：" + reason))

    def toggle_playback(self):
        if self.player.isPlaying():
            self.player.pause()
        else:
            self.player.play()

    def play(self, url):
        self.message.clear()
        self.player.setSource(url)
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.player.play()

    def closeEvent(self, event):
        self.player.stop()
        self.player.setSource(QUrl())
        super().closeEvent(event)
