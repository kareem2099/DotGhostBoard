"""Media previews with authenticated random access."""

from pathlib import Path

from PyQt6.QtCore import QIODevice, Qt, QUrl
from PyQt6.QtGui import QPainter, QPixmap
from PyQt6.QtWidgets import (
    QDialog, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QHBoxLayout,
    QLabel, QPushButton,
    QSlider,
    QVBoxLayout,
)

from core.security.vault.media_store import BLOCK
from .media_photo import MAX_PREVIEW_EDGE, read_photo


class MediaDevice(QIODevice):
    def __init__(self, store, entry, parent):
        super().__init__(parent)
        self.store = store
        self.uid, self.key, self.info = entry
        self.length = self.info["size"]
        self.offset = 0
        self.cache = b""
        self.seq = -1
        self.open(QIODevice.OpenModeFlag.ReadOnly |
                  QIODevice.OpenModeFlag.Unbuffered)

    def size(self):
        return self.length

    def seek(self, pos):
        if 0 <= pos <= self.length and super().seek(pos):
            self.offset = pos
            return True
        return False

    def readData(self, count):
        if not self.key:
            return bytes()
        output = bytearray()
        try:
            while count > 0 and self.offset < self.length:
                seq, start = divmod(self.offset, BLOCK)
                if seq != self.seq:
                    with self.store.db() as db:
                        self.cache = self.store.read_block(
                            db, self.uid, self.key, self.length, seq)
                    self.seq = seq
                piece = self.cache[start:start + count]
                output.extend(piece)
                self.offset += len(piece)
                count -= len(piece)
        except Exception:
            self.setErrorString("Encrypted media could not be read.")
            return bytes()
        return bytes(output)

    def scrub(self):
        self.close()
        self.key = self.cache = self.info = None


class MediaViewer(QDialog):
    def __init__(self, store, entry, parent):
        super().__init__(parent)
        self.setWindowTitle(entry[2]["name"])
        self.resize(800, 560)
        self.layout_ = QVBoxLayout(self)
        self.device = MediaDevice(store, entry, self)
        self.player = None
        self.scene = None
        if entry[2]["kind"] == "image":
            self.show_photo()
        else:
            self.show_video(entry[2]["name"])

    def show_photo(self):
        try:
            preview, original = read_photo(self.device, edge=1024)
        except (OSError, ValueError, SyntaxError) as exc:
            self.layout_.addWidget(QLabel(str(exc)))
            return
        if preview.isNull():
            self.layout_.addWidget(QLabel(
                "Unable to preview this image. Save a copy to open it."))
            return
        self.scene = QGraphicsScene(self)
        item = self.scene.addPixmap(QPixmap.fromImage(preview))
        item.setShapeMode(QGraphicsPixmapItem.ShapeMode.BoundingRectShape)
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        view = QGraphicsView(self.scene)
        view.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.layout_.addWidget(view)
        zoom = QSlider(Qt.Orientation.Horizontal)
        zoom.setRange(1, 200)
        zoom.setTracking(False)
        fit = min(100, 74000 // original.width(), 44000 // original.height())
        zoom.setValue(max(1, fit))

        def render(percent):
            original_edge = max(original.width(), original.height())
            desired = min(MAX_PREVIEW_EDGE, original_edge,
                          max(1, original_edge * percent // 100))
            pix = item.pixmap()
            current = max(pix.width(), pix.height())
            desired = max(min(original_edge, 1024), desired)
            if desired > current + 1 or desired * 2 < current:
                try:
                    image, _ = read_photo(self.device, edge=desired)
                except (OSError, ValueError, SyntaxError):
                    image = None
                if image is not None and not image.isNull():
                    pix = QPixmap.fromImage(image)
                    item.setPixmap(pix)
                    self.scene.setSceneRect(item.boundingRect())
            view.resetTransform()
            factor = original.width() * percent / (100 * pix.width())
            view.scale(factor, factor)

        zoom.valueChanged.connect(render)
        render(zoom.value())
        self.layout_.addWidget(zoom)

    def show_video(self, name):
        from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PyQt6.QtMultimediaWidgets import QVideoWidget

        video = QVideoWidget(self)
        self.layout_.addWidget(video, 1)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(video)
        controls = QHBoxLayout()
        toggle = QPushButton("Play")
        seek = QSlider(Qt.Orientation.Horizontal)
        seek.setRange(0, 0)
        message = QLabel()
        self.player.errorOccurred.connect(
            lambda *_: message.setText("Playback unavailable for this file."))
        self.player.durationChanged.connect(lambda ms: seek.setMaximum(ms))
        self.player.positionChanged.connect(seek.setValue)
        seek.sliderMoved.connect(self.player.setPosition)
        playing = QMediaPlayer.PlaybackState.PlayingState
        toggle.clicked.connect(
            lambda: self.player.pause() if self.player.playbackState()
            == playing else self.player.play())
        self.player.playbackStateChanged.connect(
            lambda state: toggle.setText("Pause" if state == playing
                                         else "Play"))
        controls.addWidget(toggle)
        controls.addWidget(seek, 1)
        self.layout_.addLayout(controls)
        self.layout_.addWidget(message)
        hint = QUrl("media" + Path(name).suffix)
        self.player.setSourceDevice(self.device, hint)
        self.player.play()

    def done(self, result):
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())
            self.player.setVideoOutput(None)
        self.device.scrub()
        if self.scene is not None:
            self.scene.clear()
        self.setWindowTitle("Media Vault")
        super().done(result)
