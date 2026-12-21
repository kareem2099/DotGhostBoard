"""
core/security/qr_scan.py
────────────────────────
Read 2FA QR codes from images (screen captures, pasted images, files).

Decoding uses zxing-cpp when it's installed. Everything stays in memory; the
only file this module deletes is a capture the desktop portal wrote for us.
"""

from __future__ import annotations

import os

from core.security.totp import OtpAccount, OtpError, looks_like_otpauth, parse_any

MAX_IMAGE_PIXELS = 60_000_000      # ~8K x 7K; refuse anything bigger


class QrUnavailable(RuntimeError):
    """QR decoding isn't available in this build."""


def available() -> bool:
    try:
        import zxingcpp  # noqa: F401
    except ImportError:
        return False
    return True


def _pil_from_qimage(image):
    from PIL import Image
    from PyQt6.QtGui import QImage

    gray = image.convertToFormat(QImage.Format.Format_Grayscale8)
    ptr = gray.constBits()
    ptr.setsize(gray.sizeInBytes())
    return Image.frombuffer("L", (gray.width(), gray.height()), bytes(ptr),
                            "raw", "L", gray.bytesPerLine(), 1)


def decode_texts(image) -> list[str]:
    """Texts of every QR code in *image* (PIL image, QImage or file path)."""
    try:
        import zxingcpp
    except ImportError as exc:
        raise QrUnavailable("QR reading isn't available in this build.") from exc
    from PIL import Image

    if isinstance(image, (str, os.PathLike)):
        with Image.open(image) as opened:
            if opened.width * opened.height > MAX_IMAGE_PIXELS:
                raise ValueError("The image is too large.")
            image = opened.convert("L")
    elif not isinstance(image, Image.Image):
        if image.width() * image.height() > MAX_IMAGE_PIXELS:
            raise ValueError("The image is too large.")
        image = _pil_from_qimage(image)
    elif image.width * image.height > MAX_IMAGE_PIXELS:
        raise ValueError("The image is too large.")

    texts = []
    for result in zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode):
        if result.valid and result.text and result.text not in texts:
            texts.append(result.text)
    return texts


def accounts_from_texts(texts) -> tuple[list[OtpAccount], list[str]]:
    """Accounts from decoded texts, plus a reason for every text skipped."""
    accounts, problems = [], []
    for text in texts:
        if not looks_like_otpauth(text):
            problems.append("A QR code was found, but it isn't a 2FA code.")
            continue
        try:
            accounts.extend(parse_any(text))
        except OtpError as exc:
            problems.append(str(exc))
    return accounts, problems


def wipe_file(path: str) -> None:
    """Overwrite and delete a capture that may show a 2FA secret."""
    try:
        size = os.path.getsize(path)
        with open(path, "r+b", buffering=0) as fh:
            fh.write(b"\0" * size)
            os.fsync(fh.fileno())
    except OSError:
        pass
    try:
        os.unlink(path)
    except OSError:
        pass
