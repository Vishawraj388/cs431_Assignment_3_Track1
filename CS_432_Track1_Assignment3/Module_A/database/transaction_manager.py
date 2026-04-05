"""
transaction_manager.py  –  WAL-based transaction engine for Assignment 3 (Module A)

Bug fixes in this version
--------------------------
1. Crash recovery no longer uses file modification timestamps (mtime) to decide
   what to replay.  Instead, the snapshot stores the LSN of the last WAL entry
   it reflects (checkpoint_lsn).  recover() replays every WAL entry whose
   lsn > checkpoint_lsn AND whose transaction has a COMMIT in the WAL.
   This is correct even if the snapshot file is later copied or touched.

2. WAL-only table reconstruction no longer guesses the primary key from the
   first dict key of a record.  create_table() writes a CREATE_TABLE entry to
   the WAL that records the real primary_key and B+ Tree order.  recover()
   reads that entry to rebuild the schema correctly.

Classes
-------
WAL            : append-only write-ahead log (JSON-lines, fsynced before every apply)
Snapshot       : full-DB checkpoint written on every commit; stores checkpoint_lsn
Transaction    : per-transaction undo log (LIFO rollback guaranteed)
TransactionManager : facade used by application code and the report notebook
"""

import copy
import json
import os
import time
import uuid

from database.db_manager import DatabaseManager


# ---------------------------------------------------------------------------
# WAL
# ---------------------------------------------------------------------------

class WAL:
    """Append-only, fsync-before-apply write-ahead log (JSON lines)."""

    def __init__(self, path: str):
        self.path = path
        self._lsn = self._next_lsn()

    def _next_lsn(self) -> int:
        entries = self.read_all()
        return entries[-1]["lsn"] + 1 if entries else 0

    def read_all(self) -> list:
        if not os.path.exists(self.path):
            return []
        entries = []
        with open(self.path, "r") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass  # skip corrupt tail
        return entries

    def append(self, txn_id: str, op: str, table=None, key=None,
                before=None, after=None, meta=None) -> int:
        """Write one entry to disk with fsync, then return its LSN."""
        entry = {
            "lsn":    self._lsn,
            "txn_id": txn_id,
            "op":     op,
            "table":  table,
            "key":    key,
            "before": copy.deepcopy(before),
            "after":  copy.deepcopy(after),
            "meta":   meta,          # used by CREATE_TABLE to carry schema
            "ts":     time.time(),
        }
        with open(self.path, "a") as f:
            f.write(json.dumps(entry) + "\n")
            f.flush()
            os.fsync(f.fileno())
        lsn = self._lsn
        self._lsn += 1
        return lsn

    @property
    def current_lsn(self) -> int:
        """LSN that will be assigned to the *next* append."""
        return self._lsn


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------

class Snapshot:
    """
    Full-database checkpoint written and fsynced on every commit.

    The snapshot stores 'checkpoint_lsn': the LSN of the COMMIT entry that
    triggered this save.  recover() uses this value — not file mtime — to
    determine which WAL entries are already reflected here and which must be
    replayed.  This makes recovery correct even if the file is later copied,
    touched, or its mtime changes for any filesystem reason.
    """

    def __init__(self, path: str):
        self.path = path

    def save(self, db: DatabaseManager, checkpoint_lsn: int) -> None:
        state = {"checkpoint_lsn": checkpoint_lsn}
        for tname in db.list_tables():
            t = db.get_table(tname)
            state[tname] = {
                "primary_key": t.primary_key,
                "order":       t.index.order,
                "records":     {str(k): v for k, v in t.records.items()},
            }
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)   # atomic rename — never a half-written file

    def load(self) -> dict:
        if not os.path.exists(self.path):
            return {}
        with open(self.path, "r") as f:
            return json.load(f)


# ---------------------------------------------------------------------------
# Transaction  (undo log with guaranteed LIFO reversal)
# ---------------------------------------------------------------------------

class Transaction:
    """
    Tracks every mutation so rollback() can undo them in reverse order.

    Each undo entry is a callable that reverts exactly one operation.
    Storing callables (rather than raw op strings) makes LIFO trivial:
    we simply iterate self._undo_stack in reverse and call each function.

    Forward:   INSERT A  →  UPDATE B  →  DELETE C
    Rollback:  re-INSERT C  →  restore B  →  DELETE A   (exact reverse)
    """

    def __init__(self, txn_id: str):
        self.txn_id     = txn_id
        self.committed  = False
        self.rolled_back = False
        # List of (description, undo_fn) tuples — appended in forward order,
        # iterated in reverse on rollback (guaranteed LIFO).
        self._undo_stack: list = []

    def _push(self, description: str, undo_fn) -> None:
        self._undo_stack.append((description, undo_fn))

    def _undo_all(self) -> None:
        """Execute every undo function in last-in, first-out order."""
        for _desc, fn in reversed(self._undo_stack):
            fn()
        self._undo_stack.clear()


# ---------------------------------------------------------------------------
# TransactionManager
# ---------------------------------------------------------------------------

class TransactionManager:
    """
    Facade that coordinates WAL + Snapshot + DatabaseManager.

    ACID guarantees
    ---------------
    Atomicity   : every op is WAL-logged before apply; rollback() undoes all
                  ops in LIFO order via Transaction._undo_all().
    Consistency : Table enforces PK uniqueness; B+ Tree index and records dict
                  are always updated together by Table.insert/update/delete.
    Isolation   : each Transaction object is independent; serial execution
                  prevents concurrent interference.
    Durability  : snapshot is fsynced on commit and stores checkpoint_lsn;
                  recover() replays WAL entries with lsn > checkpoint_lsn
                  whose transaction has a COMMIT — no mtime comparison.

    Recovery correctness
    --------------------
    The key insight: the snapshot's checkpoint_lsn is the ground truth for
    what is already durable.  Any WAL entry with lsn <= checkpoint_lsn is
    already reflected in the snapshot and must NOT be replayed.  Any WAL entry
    with lsn > checkpoint_lsn belonging to a committed transaction MUST be
    replayed.  Uncommitted transactions (no COMMIT in WAL) are ignored.

    Schema recovery
    ---------------
    create_table() writes a CREATE_TABLE entry to the WAL with the real
    primary_key and B+ Tree order.  When recovery must rebuild a table from
    the WAL (no snapshot or table missing from snapshot), it reads the
    CREATE_TABLE entry — no guessing from record field order.
    """

    def __init__(self, db: DatabaseManager, wal_path: str = "wal.log",
                 snapshot_path: str = "snapshot.json"):
        self._db   = db
        self._wal  = WAL(wal_path)
        self._snap = Snapshot(snapshot_path)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def create_table(self, name: str, primary_key: str = "id",
                     order: int = 4):
        """
        Create a table AND log its schema to the WAL so recovery can
        reconstruct it without guessing from record field order.
        """
        t = self._db.create_table(name, primary_key=primary_key, order=order)
        # txn_id "ddl" marks DDL entries; they are replayed unconditionally
        # by recover() (schema must exist before data can be inserted).
        self._wal.append(
            txn_id="ddl",
            op="CREATE_TABLE",
            table=name,
            meta={"primary_key": primary_key, "order": order},
        )
        return t

    def begin(self) -> Transaction:
        txn_id = uuid.uuid4().hex[:8]
        return Transaction(txn_id)

    def insert(self, txn: Transaction, table_name: str, record: dict) -> None:
        self._require_active(txn)
        t   = self._db.get_table(table_name)
        key = record[t.primary_key]
        # WAL first, then apply
        self._wal.append(txn.txn_id, "INSERT", table=table_name,
                         key=key, before=None, after=record)
        t.insert(record)
        # Register LIFO undo: delete the inserted key
        def _undo(tbl=t, k=key):
            tbl.delete(k)
        txn._push(f"undo INSERT {table_name}[{key}]", _undo)

    def update(self, txn: Transaction, table_name: str, key,
               new_record: dict) -> None:
        self._require_active(txn)
        t          = self._db.get_table(table_name)
        old_record = copy.deepcopy(t.records.get(key))
        # WAL first, then apply
        self._wal.append(txn.txn_id, "UPDATE", table=table_name,
                         key=key, before=old_record, after=new_record)
        t.update(key, new_record)
        # Register LIFO undo: restore old record
        def _undo(tbl=t, k=key, old=old_record):
            tbl.update(k, old)
        txn._push(f"undo UPDATE {table_name}[{key}]", _undo)

    def delete(self, txn: Transaction, table_name: str, key) -> None:
        self._require_active(txn)
        t          = self._db.get_table(table_name)
        old_record = copy.deepcopy(t.records.get(key))
        # WAL first, then apply
        self._wal.append(txn.txn_id, "DELETE", table=table_name,
                         key=key, before=old_record, after=None)
        t.delete(key)
        # Register LIFO undo: re-insert deleted record
        def _undo(tbl=t, old=old_record):
            tbl.insert(old)
        txn._push(f"undo DELETE {table_name}[{key}]", _undo)

    def commit(self, txn: Transaction) -> None:
        self._require_active(txn)
        commit_lsn = self._wal.append(txn.txn_id, "COMMIT")
        # Save snapshot with the LSN of this COMMIT as the checkpoint marker.
        # recover() will only replay WAL entries with lsn > commit_lsn.
        self._snap.save(self._db, checkpoint_lsn=commit_lsn)
        txn.committed = True

    def rollback(self, txn: Transaction) -> None:
        self._require_active(txn)
        txn._undo_all()   # LIFO reversal
        self._wal.append(txn.txn_id, "ROLLBACK")
        txn.rolled_back = True

    def recover(self) -> None:
        """
        Crash recovery — two phases:

        Phase 1 – Snapshot load
            Read checkpoint_lsn from the snapshot.  Rebuild all tables and
            records that the snapshot contains.

        Phase 2 – WAL redo
            Scan WAL entries with lsn > checkpoint_lsn.
            - CREATE_TABLE entries: ensure the table exists with the correct
              primary_key and order (idempotent).
            - Data entries (INSERT/UPDATE/DELETE): replay only if their
              txn_id has a COMMIT entry anywhere in the WAL.
            - ROLLBACK / uncommitted txns: skip entirely.

        Why lsn-based, not mtime-based
        --------------------------------
        File modification times can be changed by copies, backups, NFS clock
        skew, or even a manual `touch`.  checkpoint_lsn is written atomically
        inside the snapshot JSON itself, so it is always consistent with the
        data the snapshot contains, regardless of what happens to the file's
        metadata afterwards.

        Why CREATE_TABLE is in the WAL
        --------------------------------
        Without a snapshot, or when a table is missing from a stale snapshot,
        recovery must know the real primary_key before it can insert any
        records.  Reading it from the WAL's CREATE_TABLE entry is exact.
        Inferring it from the first key of a record dict is wrong whenever
        the primary key is not the first field — Python dicts preserve
        insertion order, but the caller is free to construct records in any
        order.
        """
        # ── Phase 1: load snapshot ──────────────────────────────────────
        state          = self._snap.load()
        checkpoint_lsn = state.pop("checkpoint_lsn", -1)  # -1 → no snapshot

        for tname, tdata in state.items():
            pk    = tdata["primary_key"]
            order = tdata.get("order", 4)
            try:
                self._db.create_table(tname, primary_key=pk, order=order)
            except ValueError:
                pass  # table already exists (idempotent)
            t = self._db.get_table(tname)
            for _raw_key, record in tdata["records"].items():
                key = record[pk]
                if key not in t.records:
                    t.insert(record)

        # ── Phase 2: WAL redo ───────────────────────────────────────────
        wal_entries = self._wal.read_all()
        if not wal_entries:
            return

        # Collect txn_ids that have a COMMIT anywhere in the WAL
        committed_txns = {
            e["txn_id"]
            for e in wal_entries
            if e["op"] == "COMMIT"
        }

        for e in wal_entries:
            # Skip everything already in the snapshot
            if e["lsn"] <= checkpoint_lsn:
                continue

            if e["op"] == "CREATE_TABLE":
                # DDL: ensure table exists with the correct schema.
                # This runs even if lsn <= checkpoint_lsn is false (above check
                # already passed), so the table is always ready before data ops.
                meta  = e.get("meta") or {}
                pk    = meta.get("primary_key", "id")
                order = meta.get("order", 4)
                try:
                    self._db.create_table(e["table"], primary_key=pk, order=order)
                except ValueError:
                    pass  # already created by snapshot load
                continue

            # Data ops: only replay if txn committed
            if e["txn_id"] not in committed_txns:
                continue

            if e["op"] in ("INSERT", "UPDATE", "DELETE"):
                tname = e["table"]
                try:
                    t = self._db.get_table(tname)
                except KeyError:
                    # Table not in snapshot and CREATE_TABLE lsn was also
                    # > checkpoint_lsn — it was processed above, so this
                    # branch should not be reached in normal operation.
                    # Raise clearly rather than silently creating a wrong table.
                    raise RuntimeError(
                        f"recover(): table '{tname}' not found. "
                        "Ensure create_table() is called via TransactionManager "
                        "so the schema is recorded in the WAL."
                    )

            if e["op"] == "INSERT":
                if e["key"] not in t.records:
                    t.insert(e["after"])
            elif e["op"] == "UPDATE":
                t.update(e["key"], e["after"])
            elif e["op"] == "DELETE":
                if e["key"] in t.records:
                    t.delete(e["key"])

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _require_active(txn: Transaction) -> None:
        if txn.committed:
            raise RuntimeError("Transaction already committed")
        if txn.rolled_back:
            raise RuntimeError("Transaction already rolled back")
