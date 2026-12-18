"""Decode vault photos without writing a plaintext preview to disk."""

import io
import os

from PIL import Image, ImageOps
from PIL.ImageQt import ImageQt
from pillow_heif import register_heif_opener
from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QImageIOHandler, QImageReader

register_heif_opener(decode_threads=2)
# Decoders without native downsampling may allocate a full RGBA raster.
MAX_RASTER_PIXELS = 32 * 1024**2
MAX_CONTAINER_BYTES = 64 * 1024**2
MAX_PREVIEW_EDGE = 4096


class DeviceStream(io.RawIOBase):
    """Read and seek a QIODevice without first cloning its buffer."""

    def __init__(self, device):
        super().__init__()
        self.device = device
        self.seek(0)

    def tell(self):
        return self.device.pos()

    def seek(self, offset, whence=os.SEEK_SET):
        if whence == os.SEEK_CUR:
            offset += self.tell()
        elif whence == os.SEEK_END:
            offset += self.device.size()
        if not self.device.seek(offset):
            raise OSError("Unable to seek in photo.")
        return offset

    def read(self, count=-1):
        if count < 0:
            count = self.device.size() - self.tell()
        # Pillow may request all encoded bytes. Avoid a second, Qt-side
        # allocation of the entire container when reading a vault device.
        if count <= 1024 * 1024:
            return bytes(self.device.read(count))
        out = io.BytesIO()
        while count > 0:
            part = self.device.read(min(count, 1024 * 1024))
            if not part:
                break
            out.write(part)
            count -= len(part)
        return out.getvalue()


def thumbnail(image, bounds):
    image.draft("RGB", bounds)
    if image.width * image.height > MAX_RASTER_PIXELS:
        raise ValueError("Image too large to preview. Save a copy to open it.")
    image.thumbnail(bounds)
    ImageOps.exif_transpose(image, in_place=True)
    return image


def read_photo(device, edge=None):
    """Return the oriented image and its original oriented dimensions."""
    device.seek(0)
    reader = QImageReader(device)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and not size.isEmpty():
        oriented = QSize(size)
        if (reader.transformation() &
                QImageIOHandler.Transformation.TransformationRotate90):
            oriented.transpose()
        if edge and max(size.width(), size.height()) > edge:
            reader.setScaledSize(size.scaled(
                edge, edge, Qt.AspectRatioMode.KeepAspectRatio))
        native_scaling = reader.supportsOption(
            QImageIOHandler.ImageOption.ScaledSize)
        if (edge and not native_scaling
                and size.width() * size.height() > MAX_RASTER_PIXELS):
            raise ValueError("Photo too large to decode. Save the original.")
        return reader.read(), oriented

    # Qt installations without HEIF/AVIF plugins use Pillow's decoders.
    if device.size() > MAX_CONTAINER_BYTES:
        raise ValueError("Photo too large to decode. Save the original.")
    with DeviceStream(device) as stream:
        try:
            photo = Image.open(stream, formats=("HEIF", "AVIF", "TIFF"))
        except Image.DecompressionBombError as exc:
            raise ValueError("Photo too large to decode.") from exc
        with photo:
            oriented = QSize(photo.width, photo.height)
            if photo.getexif().get(274) in (5, 6, 7, 8):
                oriented.transpose()
            bounds = (edge, edge) if edge else photo.size
            thumbnail(photo, bounds)
            # Detach from Pillow before publishing to Qt/the clipboard.
            return ImageQt(photo.convert("RGBA")).copy(), oriented
