"""Bot stand-in for the storage drill (scripts/storage_drill/run.sh); test machines only.

    python /drill/drill_bot.py populate|verify

Runs in the bot's container (user 10001, groups 10020 and 10030) against the real key
holder: the same Database (read group 10020), KeyHolderClient (separate user ID required)
and SecureStorage as the bot. Prints one JSON line; never prints a key or a token.
"""

import json
import os
import sys
from pathlib import Path

from image_inspector.clock import SystemClock
from image_inspector.keyholder.client import KeyHolderClient
from image_inspector.storage.db import DB_FILENAME, Database
from image_inspector.storage.secure import SecureStorage

USER = "ab" * 32
DATA = Path("/app/data")
STATE = Path("/app/backup/drill-state.json")


def main() -> int:
    phase = sys.argv[1]
    db = Database(DATA / DB_FILENAME, backup_dir=Path("/app/backup/pre-migration"), read_gid=10020)
    db.open()
    st = SecureStorage(
        conn=db.connection, clock=SystemClock(),
        kh=KeyHolderClient("/app/run/keyholder.sock", separate_uid=True),
        data_dir=DATA, backup_dir=Path("/app/backup"), offsite_dir=None, roll_offset=0.0,
        app_env="production",
    )  # fmt: skip
    out: dict[str, object] = {"bootstrapped": st.start().bootstrapped}

    def store(text: str) -> str:
        image_id, _ = st.vault.store_image(
            USER, source="photo", fmt="JPEG", width=1, height=1,
            original=text.encode(), prepared=b"p", thumb=b"t",
        )  # fmt: skip
        return image_id

    def live() -> dict[str, str]:
        return {
            i.id: st.vault.read_blob(USER, i.id, "original").decode()
            for i in st.vault.list_images(USER, deleted=False)
        }

    if phase == "populate":
        ids = [store(f"image-{n}") for n in range(3)]
        st.vault.soft_delete(USER, [ids[2]])  # Recently Deleted: in the backup set too
        out["backup"] = st.backups.take()
        late = store("after-backup")  # not in the set: a restore goes back to the set
        out["purged"] = st.vault.purge(USER, [ids[0]])  # tombstone: must stay gone
        STATE.write_text(json.dumps({"ids": ids, "late": late}))
        out["live"] = live()
    elif phase == "verify":
        state = json.loads(STATE.read_text())
        ids = state["ids"]
        now = live()
        trash = [i.id for i in st.vault.list_images(USER, deleted=True)]
        out["live"] = now
        out["trash"] = trash
        out["checks"] = {
            "purged_absent": ids[0] not in now and ids[0] not in trash,
            "kept_readable": now.get(ids[1]) == "image-1",
            "trash_restored": ids[2] in trash,
            "late_absent": state["late"] not in now,
        }
    out["mode_db"] = oct(os.stat(DATA / DB_FILENAME).st_mode & 0o7777)
    out["mode_dir"] = oct(os.stat(DATA).st_mode & 0o7777)
    print(json.dumps(out, default=str))
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
