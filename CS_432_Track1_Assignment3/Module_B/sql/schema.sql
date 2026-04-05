-- ============================================================
-- schema.sql  –  FixIIT local SQLite schema
-- ============================================================
-- NOTE ON audit_context:
--   The persistent audit_context table below is kept for
--   compatibility with direct-DB access and legacy tooling.
--   The Flask application now uses a per-connection TEMP TABLE
--   (also named audit_context) so that concurrent requests each
--   maintain their own isolated actor value — eliminating the
--   race condition where Thread A's identity was overwritten by
--   Thread B before the trigger fired.
--
--   Priority: temp.audit_context > main.audit_context
--   SQLite resolves "audit_context" to the temp schema first
--   when a temp table of that name exists, so the triggers work
--   correctly with both the app (temp) and direct-DB tools (main).
-- ============================================================

CREATE TABLE users (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    email    TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,       -- LIMITATION: plain-text for this assignment
    role     TEXT NOT NULL
);

CREATE TABLE logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    actor      TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'API',
    table_name TEXT,
    action     TEXT NOT NULL,
    details    TEXT,
    timestamp  DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Persistent fallback audit_context (used by direct-DB sessions).
-- The Flask app creates a per-connection TEMP TABLE with the same
-- name, which shadows this table for the duration of that connection.
CREATE TABLE audit_context (
    id     INTEGER PRIMARY KEY CHECK (id = 1),
    actor  TEXT NOT NULL,
    source TEXT NOT NULL
);

INSERT INTO audit_context (id, actor, source)
VALUES (1, 'DIRECT_DB', 'DIRECT_DB');

-- Triggers read from "audit_context" which resolves to temp.audit_context
-- when called from the Flask app, and main.audit_context otherwise.
CREATE TRIGGER trg_users_insert
AFTER INSERT ON users
BEGIN
    INSERT INTO logs (actor, source, table_name, action, details)
    SELECT actor, source, 'users', 'INSERT',
           'user_id=' || NEW.id || ', username=' || NEW.username
    FROM audit_context WHERE id = 1;
END;

CREATE TRIGGER trg_users_update
AFTER UPDATE ON users
BEGIN
    INSERT INTO logs (actor, source, table_name, action, details)
    SELECT actor, source, 'users', 'UPDATE',
           'user_id=' || NEW.id || ', username=' || NEW.username
    FROM audit_context WHERE id = 1;
END;

CREATE TRIGGER trg_users_delete
AFTER DELETE ON users
BEGIN
    INSERT INTO logs (actor, source, table_name, action, details)
    SELECT actor, source, 'users', 'DELETE',
           'user_id=' || OLD.id || ', username=' || OLD.username
    FROM audit_context WHERE id = 1;
END;
