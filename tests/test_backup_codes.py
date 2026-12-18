import codecs
from io import BytesIO

import pytest

from core.security.vault.backup_codes import MAX_FILE_BYTES, read_backup_codes


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_reads_numbered_columns_and_keeps_case_and_leading_zeroes(encoding):
    text = (
        "Backup codes for user@example.org\r\n"
        "1. 0012 3456\t6. aBcd2-eF3gh\r\n"
        "2) 01234567  7) ABCDE-FEDCB\n"
        "* 0012 3456\n2026-11-23\notpauth://totp/test\n"
    )
    assert read_backup_codes(BytesIO(text.encode(encoding))) == [
        "0012 3456", "aBcd2-eF3gh", "01234567", "ABCDE-FEDCB",
    ]


@pytest.mark.parametrize("data", [
    b"", b"These are your backup codes", b"\x00aBcd2-eF3gh",
    codecs.BOM_UTF16_LE + b"x", b"1" * (MAX_FILE_BYTES + 1),
])
def test_invalid_exports_leave_nothing_to_save(data):
    with pytest.raises(ValueError):
        read_backup_codes(BytesIO(data))


def test_alphabetic_codes_and_export_headings():
    data = b"BACKUP-CODES\nrecoverycodes\nAccount\nA7X9B2QW\nKPTWRXQZ\nabcxyz"
    assert read_backup_codes(BytesIO(data)) == [
        "A7X9B2QW", "KPTWRXQZ", "abcxyz",
    ]
