"""Child process that loses power at a requested credential write boundary."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import crypto, storage  # noqa: E402
from core.security import credential_transaction as tx  # noqa: E402
from core.services import SecurityService  # noqa: E402

operation, step = sys.argv[1:]
old, new = "Original-Password-2026", "Replacement-Password-2026"
service = SecurityService()


def interrupt_after(owner, name):
    real = getattr(owner, name)

    def interrupted(*args, **kwargs):
        real(*args, **kwargs)
        os._exit(73)
    setattr(owner, name, interrupted)


if step == "journal":
    interrupt_after(tx, "atomic_write")
elif step == "rows":
    interrupt_after(storage, "rewrite_secret_items")
elif step == "wrapped":
    interrupt_after(service.vault, "rewrap_dek")
elif step == "inbox":
    method = "write_config" if operation == "rotate" else "reset_empty"
    interrupt_after(service.capture_inbox, method)
elif step == "verifier":
    method = ("save_master_password" if operation == "rotate"
              else "remove_master_password")
    interrupt_after(crypto, method)
elif step == "vault":
    interrupt_after(service.vault, "reset_empty_envelope")
elif step == "recovery_config":
    interrupt_after(service.vault.recovery, "disable")
elif step == "committed":
    # Stop after COMMIT and before removing the durable undo file.
    tx._discard = lambda: os._exit(73)
elif step == "undo":
    def fail(*args):
        raise OSError("simulated write failure")
    crypto.save_master_password = fail
    interrupt_after(tx, "_restore")
else:
    raise AssertionError(step)
if operation == "rotate":
    result = service.change_master_password(old, new)
else:
    result = service.remove_master_password(old)
raise AssertionError(f"Did not reach {step}: {result}")
