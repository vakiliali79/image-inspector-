"""A bot-side storage process for the real-process AC-K tests.

    python -m tests.kh_bot ROOT

reads one JSON operation per line from stdin and answers one JSON line on stdout. One
process is one life of the bot (or, from P11, the API): killing it and starting another
is a bot restart, with its own registration at the key holder. Every ``storage_alert`` is
reported with the simulated time it was raised at.
"""

import json
import os
import sys
import traceback
import types
from pathlib import Path
from typing import Any

from image_inspector.clock import FileClock
from image_inspector.keyholder.client import KeyHolderClient
from image_inspector.storage import backup as backup_module
from image_inspector.storage import keys as keys_module
from image_inspector.storage import secure as secure_module
from image_inspector.storage.db import DB_FILENAME, Database
from image_inspector.storage.secure import SecureStorage

ALERTS: list[tuple[str, float]] = []


def main() -> int:
    root = Path(sys.argv[1])
    clock = FileClock(Path(os.environ["II_TEST_CLOCK_FILE"]))
    original_alert = keys_module.alert

    def record(kind: str) -> None:
        ALERTS.append((kind, clock.now()))
        original_alert(kind)

    keys_module.alert = record
    secure_module.alert = record  # type: ignore[attr-defined]
    backup_module.alert = record  # type: ignore[attr-defined]
    db = Database(Path(os.environ["DATA_DIR"]) / DB_FILENAME, backup_dir=root / "pre-migration")
    db.open()
    (root / "offsite").mkdir(mode=0o700, exist_ok=True)  # the off-site stand-in target
    kh = KeyHolderClient(os.environ["KEYHOLDER_SOCKET"], timeout=10.0)
    st = SecureStorage(
        conn=db.connection, clock=clock, kh=kh, data_dir=Path(os.environ["DATA_DIR"]),
        backup_dir=root / "backup", offsite_dir=root / "offsite", roll_offset=0.0,
        app_env="test",
    )  # fmt: skip
    for line in sys.stdin:
        msg = json.loads(line)
        try:
            out = {"ok": True, "result": run(st, kh, msg)}
        except SystemExit:
            raise
        except BaseException as exc:  # reported to the test, which decides
            out = {"ok": False, "error": type(exc).__name__, "message": str(exc)[:200],
                   "trace": traceback.format_exc()[-800:]}  # fmt: skip
        out["alerts"] = list(ALERTS)
        ALERTS.clear()
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()
    db.close()
    return 0


def _kill_at(point: str) -> Any:
    def fault(at: str) -> None:
        if at == point:
            os._exit(9)  # a kill: no clean-up, no rollback by Python

    return fault


def run(st: SecureStorage, kh: KeyHolderClient, msg: dict[str, Any]) -> Any:
    op = msg["op"]
    if op == "start":
        report = st.start()
        return {"bootstrapped": report.bootstrapped, "problems": report.problems}
    if op == "store":
        image_id, job_id = st.vault.store_image(
            msg["user"], source="photo", fmt="JPEG", width=1, height=1,
            original=msg["data"].encode(), prepared=b"p", thumb=b"t",
        )  # fmt: skip
        return [image_id, job_id]
    if op == "store_killed":
        # Killed while persisting: after the first blob, in the middle of the second write.
        real_put = st.blobs.put
        calls = []

        def put(blob_id: str, data: bytes) -> int:
            calls.append(blob_id)
            if len(calls) == 2:
                path = st.blobs.root / blob_id[:2] / blob_id[2:4]
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
                (path / f".{blob_id}.dead.tmp").write_bytes(data[: len(data) // 2])
                os._exit(9)
            return real_put(blob_id, data)

        st.blobs.put = put  # type: ignore[method-assign]
        st.vault.store_image(
            msg["user"], source="photo", fmt="JPEG", width=1, height=1,
            original=msg["data"].encode(), prepared=b"p", thumb=b"t",
        )  # fmt: skip
        return None
    if op == "read":
        return st.vault.read_blob(msg["user"], msg["image"], "original").decode()
    if op == "read_all":
        out = {}
        for (user_key,) in st.conn.execute("SELECT user_key FROM users").fetchall():
            for info in st.vault.list_images(user_key, deleted=False):
                out[info.id] = st.vault.read_blob(user_key, info.id, "original").decode()
        return out
    if op == "purge":
        return st.vault.purge(msg["user"], [msg["image"]])
    if op == "tick":
        r = st.tick()
        return {
            "roll": r.roll.outcome if r.roll else None, "roll_failed": r.roll_failed,
            "backup": r.backup, "handed_over": r.handed_over, "damaged": r.roll.damaged
            if r.roll else 0,
        }  # fmt: skip
    if op == "roll":
        fault = _kill_at(msg["kill_at"]) if msg.get("kill_at") else None
        st.roll_fault = fault
        rolled = st.roll_now()
        return {"outcome": rolled.outcome, "users": rolled.users, "images": rolled.image_keys}
    if op == "backup":
        return st.backups.take()
    if op == "state":
        conn = st.conn
        return {
            "current": st.keys.current_epoch(),
            "generations": sorted(
                {int(g) for (g,) in conn.execute("SELECT generation FROM key_store")}
            ),
            "epoch_rows": [int(e) for (e,) in conn.execute("SELECT epoch FROM epoch_keys")],
            "images": int(conn.execute("SELECT COUNT(*) FROM images").fetchone()[0]),
            "pool": st.keys.pool_size(),
            "problems": st.keys.invariant_problems(),
            "lifetime_limit": st.keys.lifetime_limit(),
        }
    if op == "watchdog":
        from image_inspector.bot.app import start_watchdog

        start_watchdog(types.SimpleNamespace(storage=st))  # type: ignore[arg-type]
        return st.keys.lifetime_limit()
    if op == "kh":
        return kh.call(msg["call"], **msg.get("args", {}))
    raise ValueError("unknown op")


if __name__ == "__main__":
    raise SystemExit(main())
