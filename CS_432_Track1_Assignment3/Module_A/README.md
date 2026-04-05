# Module A - Transaction Management and Crash Recovery
## CS 432 Databases · Assignment 3 · Track 1

### Folder structure

```text
Module_A/
|-- database/
|   |-- __init__.py
|   |-- bplustree.py
|   |-- table.py
|   |-- db_manager.py
|   `-- transaction_manager.py
|-- assignment3_report.ipynb
|-- requirements.txt
`-- README.md
```

### How to run

```bash
pip install -r requirements.txt
jupyter notebook assignment3_report.ipynb
```

Run all notebook cells top-to-bottom. Each experiment uses a fresh WAL and snapshot state.

### ACID coverage

| Property | Experiments | Mechanism |
|---|---|---|
| Atomicity | 1, 2 | Per-transaction undo stack; `rollback()` reverses operations in guaranteed LIFO order |
| Consistency | 3a | B+ Tree key set equals records-dict key set after commit and rollback |
| Isolation | 3b | Sequential transactions remain independent; rollback in one transaction does not corrupt another committed transaction |
| Durability | 4, 5, 6, 7, 8 | Snapshot stores `checkpoint_lsn`; recovery replays only committed WAL entries with `lsn > checkpoint_lsn`; `CREATE_TABLE` enables schema-safe WAL-only recovery |

### Key design decisions

**WAL before apply** - Every `insert`, `update`, and `delete` writes a WAL entry and fsyncs it before touching the in-memory table.

**Atomic snapshot** - The snapshot is written to a temporary file, flushed, fsynced, and then replaced atomically.

**LIFO rollback** - `Transaction._undo_stack` stores undo callables in forward execution order, and `_undo_all()` runs them with `reversed()`.

**Checkpoint-based recovery** - `recover()` reads `checkpoint_lsn` from the snapshot and replays only WAL entries with `lsn > checkpoint_lsn` whose transaction has a `COMMIT`. This avoids unsafe file-mtime based decisions.

**Schema-safe WAL recovery** - `TransactionManager.create_table()` writes a `CREATE_TABLE` record into the WAL containing the true `primary_key` and B+ Tree order, so recovery never has to guess schema from record field order.

### Notes

- The transaction engine assumes serial execution; true concurrent multi-user isolation belongs to Module B.
- The snapshot is a full checkpoint, not an incremental one.
- The WAL is not truncated automatically in this implementation.
