"""Read candidate recovery codes from a user-selected local text export."""

import codecs
import re

MAX_FILE_BYTES = 64 * 1024
_COLUMNS = re.compile(r"\t+| {2,}| +(?=[0-9]{1,3}[.)] )")
_PREFIX = re.compile(r"^(?:[0-9]{1,3}[.)]|[-*•])\s*")
_CODE = re.compile(
    r"(?:[0-9]{4} [0-9]{4}|[A-Za-z0-9]{6,32}"
    r"|[A-Za-z0-9]{2,8}(?:-[A-Za-z0-9]{2,8}){1,5})"
)
_DATE = re.compile(r"[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}")


_HEADING = re.compile(
    r"(?:(?:2fa[-_ ]?)?(?:backup|recovery|emergency|authentication|security)"
    r"[-_ ]?codes?|codes|account|instructions|username|password)", re.I,
)


def read_backup_codes(stream) -> list[str]:
    raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Choose a TXT file of 64 KiB or less.")
    utf16 = raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    try:
        text = raw.decode("utf-16" if utf16 else "utf-8-sig")
    except UnicodeError:
        raise ValueError("Choose a UTF-8 or UTF-16 text file.") from None
    if "\x00" in text:
        raise ValueError("Choose a text file.")
    codes = {}
    for line in text.splitlines():
        for cell in _COLUMNS.split(line.strip()):
            code = _PREFIX.sub("", cell.strip())
            if not _CODE.fullmatch(code) or _DATE.fullmatch(code):
                continue
            if _HEADING.fullmatch(code):
                continue
            codes[code] = None
    if not codes:
        raise ValueError("No backup codes recognized. Enter them manually.")
    return list(codes)
