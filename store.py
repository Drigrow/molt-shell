import copy
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

DB = Path(os.getenv("MOLT_DB", Path(__file__).with_name("data") / "molt.sqlite"))
LOCK = threading.RLock()
DEFAULT = dict(
    name="molt",
    bg="#f5f5ef",
    ink="#202921",
    accent="#206548",
    panel="#ffffff",
    layout="grid",
    columns=2,
    radius=16,
    size=16,
    gap=18,
    font="sans",
    x=50,
    y=97,
    width=680,
    hint="告诉我，想改什么？",
    bar="#192d25",
    text="#ffffff",
    barRadius=24,
    barSize=16,
)
EMPTY = dict(theme=DEFAULT, jobs=[], posts=[])


@contextmanager
def connection():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with LOCK:
        db = sqlite3.connect(DB, timeout=10)
        try:
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, stamp INTEGER, reason TEXT, body TEXT)"
                )
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()


class SnapshotExpired(ValueError):
    pass


def read(db, version=None):
    row = (
        db.execute("SELECT id,body FROM history WHERE id=?", (version,)).fetchone()
        if version is not None
        else db.execute(
            "SELECT id,body FROM history ORDER BY id DESC LIMIT 1"
        ).fetchone()
    )
    if row:
        return row[0], json.loads(row[1])
    if version is not None:
        raise SnapshotExpired("快照已过期，请从最新列表选择")
    return 0, copy.deepcopy(EMPTY)


def save(db, state, reason):
    rev = db.execute(
        "INSERT INTO history(stamp,reason,body) VALUES (?,?,?)",
        (int(time.time()), reason, json.dumps(state, ensure_ascii=False)),
    ).lastrowid
    # Only retain the latest tick between two owner actions.
    if reason == "调度":
        db.execute(
            "DELETE FROM history WHERE id=last_insert_rowid()-1 AND reason='调度'"
        )
    db.execute(
        "DELETE FROM history WHERE id IN (SELECT id FROM history ORDER BY id DESC LIMIT -1 OFFSET 50)"
    )
    return rev


def pause_all(state):
    for job in state["jobs"]:
        job.update(active=False, status="暂停")


def recover(action):
    with connection() as db:
        if action == "reset":
            _, s = read(db)
            s["theme"] = DEFAULT.copy()
        else:
            version = None
            if action != "pause":
                if not (
                    1 <= len(action) <= 19
                    and action.isascii()
                    and action.isdecimal()
                    and 0 < int(action) <= 2**63 - 1
                ):
                    raise ValueError("无效的快照编号")
                version = int(action)
            _, s = read(db, version)
            pause_all(s)
        save(db, s, "救援 / " + action)
