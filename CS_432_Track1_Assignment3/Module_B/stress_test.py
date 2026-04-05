"""
stress_test.py  –  Module B / Assignment 3
============================================
Multi-user concurrency, race-condition, failure-simulation, and stress tests
for the FixIIT Flask API.

Tests covered
-------------
1.  Concurrent login           – 25 threads login simultaneously
2.  Race condition             – 20 threads create complaints at the same moment
3.  Concurrent status update   – 15 threads update the same complaint simultaneously
4.  Failure simulation         – bad payloads, expired tokens, wrong roles
5a. Stress test (sequential)   – 500 sequential GET /complaints (latency / RPS)
5b. Stress test (concurrent)   – 500 concurrent GET /complaints (true load test)
6.  Concurrent mixed workload  – readers + writers running together
7.  Isolation check            – users cannot see each other's private complaints
8.  Atomicity (SQLite)         – BEGIN/ROLLBACK leaves no partial data
9.  Durability                 – committed data survives connection close & reopen

Run from Module_B directory:
    python stress_test.py
"""

import sys
import os
import threading
import time
import sqlite3
import statistics
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app.app import app, DB_PATH

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

RESULTS = []


def record(name, passed, msg=""):
    status = "PASS ✓" if passed else "FAIL ✗"
    print(f"  [{status}] {name}" + (f": {msg}" if msg else ""))
    RESULTS.append((name, passed, msg))


def get_token(client, username, password):
    r = client.post('/login', json={'user': username, 'password': password})
    if r.status_code == 200:
        return r.get_json()['session_token']
    return None


def auth_headers(token):
    return {'x-access-token': token}


def db_connect():
    """Open a raw SQLite connection with a generous timeout so concurrent
    tests never deadlock waiting for the WAL lock."""
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# ─────────────────────────────────────────────────────────────────────────────
# Test 1 – Concurrent Login (25 threads)
# ─────────────────────────────────────────────────────────────────────────────

def test_concurrent_login():
    print("\n[Test 1] Concurrent Login – 25 threads")
    USERS = [
        ('admin',       'admin123'),
        ('admin1',      'fixiit123'),
        ('rohit.staff', 'fixiit123'),
        ('rahul',       'fixiit123'),
        ('kushal',      'kushal123'),
    ]
    successes = []
    errors    = []
    lock      = threading.Lock()

    def do_login(idx):
        user, pwd = USERS[idx % len(USERS)]
        with app.test_client() as c:
            r = c.post('/login', json={'user': user, 'password': pwd})
            with lock:
                if r.status_code == 200:
                    successes.append(1)
                else:
                    errors.append(r.status_code)

    with ThreadPoolExecutor(max_workers=25) as ex:
        for f in as_completed([ex.submit(do_login, i) for i in range(25)]):
            f.result()

    record("Concurrent Login (25 threads)",
           len(successes) == 25 and len(errors) == 0,
           f"{len(successes)}/25 succeeded, {len(errors)} errors")


# ─────────────────────────────────────────────────────────────────────────────
# Test 2 – Race Condition: Simultaneous Complaint Creation (20 threads)
# ─────────────────────────────────────────────────────────────────────────────

def test_race_condition_complaint_create():
    print("\n[Test 2] Race Condition – 20 threads create complaints simultaneously")

    with app.test_client() as c:
        token = get_token(c, 'rahul', 'fixiit123')

    created  = []
    failures = []
    lock     = threading.Lock()

    conn = db_connect()
    try:
        before = conn.execute("SELECT COUNT(*) FROM complaint").fetchone()[0]
    finally:
        conn.close()

    def submit_complaint(idx):
        with app.test_client() as c:
            r = c.post('/complaints',
                       headers=auth_headers(token),
                       json={
                           'description':   f'Race test complaint {idx}',
                           'location_type': 'location',
                           'location_id':   1,
                           'room_number':   ''
                       })
            with lock:
                if r.status_code == 201:
                    created.append(idx)
                else:
                    failures.append((idx, r.status_code, r.get_json()))

    with ThreadPoolExecutor(max_workers=20) as ex:
        for f in as_completed([ex.submit(submit_complaint, i) for i in range(20)]):
            f.result()

    conn = db_connect()
    try:
        after = conn.execute("SELECT COUNT(*) FROM complaint").fetchone()[0]
    finally:
        conn.close()

    inserted      = after - before
    no_duplicates = inserted == len(created)
    record("Race Condition – complaint create (no duplicates / no data corruption)",
           no_duplicates,
           f"{len(created)}/20 created, {len(failures)} failed, "
           f"DB delta={inserted} (expected {len(created)})")

    conn = db_connect()
    try:
        conn.execute("DELETE FROM complaint WHERE description LIKE 'Race test complaint%'")
        conn.commit()
    finally:
        conn.close()


# ─────────────────────────────────────────────────────────────────────────────
# Test 3 – Concurrent Status Update on Same Complaint (15 threads)
# ─────────────────────────────────────────────────────────────────────────────

def test_concurrent_status_update():
    print("\n[Test 3] Concurrent Status Update – 15 threads hit same complaint")

    with app.test_client() as c:
        admin_token = get_token(c, 'admin', 'admin123')
        user_token  = get_token(c, 'rahul', 'fixiit123')
        c.post('/complaints',
               headers=auth_headers(user_token),
               json={'description': 'Concurrent update test',
                     'location_type': 'location',
                     'location_id': 1,
                     'room_number': ''})

    complaint_id = None
    conn = db_connect()
    try:
        row = conn.execute(
            "SELECT complaint_id FROM complaint "
            "WHERE description = 'Concurrent update test' "
            "ORDER BY complaint_id DESC LIMIT 1"
        ).fetchone()
        if row:
            complaint_id = row[0]
    finally:
        conn.close()

    if not complaint_id:
        record("Concurrent Status Update", False, "Could not create test complaint")
        return

    responses = []
    lock      = threading.Lock()

    def update_status(status_id):
        with app.test_client() as c:
            r = c.patch(f'/complaints/{complaint_id}',
                        headers=auth_headers(admin_token),
                        json={'status_id': status_id})
            with lock:
                responses.append(r.status_code)

    with ThreadPoolExecutor(max_workers=15) as ex:
        for f in as_completed([ex.submit(update_status, (i % 3) + 1) for i in range(15)]):
            f.result()

    ok_count = responses.count(200)
    record("Concurrent Status Update (all threads get 200)",
           ok_count == 15,
           f"{ok_count}/15 got HTTP 200")

    conn = db_connect()
    try:
        final = conn.execute(
            "SELECT status_id FROM complaint WHERE complaint_id = ?", (complaint_id,)
        ).fetchone()
        record("Concurrent Status Update – DB not corrupted",
               final is not None and final[0] in (1, 2, 3),
               f"Final status_id = {final[0] if final else 'NULL'}")
        conn.execute("DELETE FROM complaint WHERE complaint_id = ?", (complaint_id,))
        conn.commit()
    finally:
        conn.close()


# ─────────────────────────────────────────────────────────────────────────────
# Test 4 – Failure Simulation
# ─────────────────────────────────────────────────────────────────────────────

def test_failure_simulation():
    print("\n[Test 4] Failure Simulation – bad payloads / unauthorized access")
    with app.test_client() as c:

        r = c.post('/login', json={'user': 'admin', 'password': 'wrongpassword'})
        record("Failure – wrong password returns 401", r.status_code == 401)

        r = c.get('/complaints')
        record("Failure – no token returns 401", r.status_code == 401)

        r = c.get('/complaints', headers={'x-access-token': 'garbage.token.value'})
        record("Failure – invalid token returns 401", r.status_code == 401)

        user_token = get_token(c, 'rahul', 'fixiit123')

        r = c.delete('/portfolio/1', headers=auth_headers(user_token))
        record("Failure – regular user cannot delete member (403)", r.status_code == 403)

        r = c.patch('/complaints/1',
                    headers=auth_headers(user_token),
                    json={'status_id': 2})
        record("Failure – regular user cannot update status (403)", r.status_code == 403)

        r = c.post('/complaints',
                   headers=auth_headers(user_token),
                   json={'location_type': 'location', 'location_id': 1})
        record("Failure – empty description returns 400", r.status_code == 400)

        r = c.post('/complaints',
                   headers=auth_headers(user_token),
                   json={'description': 'Test', 'location_type': 'mars', 'location_id': 1})
        record("Failure – invalid location_type returns 400", r.status_code == 400)

        r = c.get('/audit_logs', headers=auth_headers(user_token))
        record("Failure – regular user cannot access audit_logs (403)", r.status_code == 403)


# ─────────────────────────────────────────────────────────────────────────────
# Test 5a – Stress Test: 500 sequential GET /complaints
# ─────────────────────────────────────────────────────────────────────────────

def test_stress_sequential():
    print("\n[Test 5a] Stress Test – 500 sequential GET /complaints")
    with app.test_client() as c:
        token  = get_token(c, 'admin', 'admin123')
        times  = []
        errors = 0
        for _ in range(500):
            t0 = time.perf_counter()
            r  = c.get('/complaints', headers=auth_headers(token))
            times.append(time.perf_counter() - t0)
            if r.status_code != 200:
                errors += 1

    avg_ms = statistics.mean(times) * 1000
    p95_ms = sorted(times)[int(len(times) * 0.95)] * 1000
    rps    = 500 / sum(times)
    record("Stress Test (sequential) – 500 requests, 0 errors",
           errors == 0,
           f"errors={errors}, avg={avg_ms:.1f}ms, p95={p95_ms:.1f}ms, RPS={rps:.1f}")


# ─────────────────────────────────────────────────────────────────────────────
# Test 5b – Stress Test: 500 CONCURRENT GET /complaints (50 workers)
# ─────────────────────────────────────────────────────────────────────────────

def test_stress_concurrent():
    print("\n[Test 5b] Stress Test – 500 concurrent GET /complaints (50 workers)")
    with app.test_client() as c:
        token = get_token(c, 'admin', 'admin123')

    times  = []
    errors = []
    lock   = threading.Lock()

    def one_request(_):
        with app.test_client() as c:
            t0 = time.perf_counter()
            r  = c.get('/complaints', headers=auth_headers(token))
            elapsed = time.perf_counter() - t0
            with lock:
                times.append(elapsed)
                if r.status_code != 200:
                    errors.append(r.status_code)

    with ThreadPoolExecutor(max_workers=50) as ex:
        for f in as_completed([ex.submit(one_request, i) for i in range(500)]):
            f.result()

    avg_ms = statistics.mean(times) * 1000
    p95_ms = sorted(times)[int(len(times) * 0.95)] * 1000
    record("Stress Test (concurrent) – 500 concurrent requests, 0 errors",
           len(errors) == 0,
           f"errors={len(errors)}, avg={avg_ms:.1f}ms, p95={p95_ms:.1f}ms")


# ─────────────────────────────────────────────────────────────────────────────
# Test 6 – Concurrent Mixed Workload (readers + writers simultaneously)
# ─────────────────────────────────────────────────────────────────────────────

def test_concurrent_mixed_workload():
    print("\n[Test 6] Concurrent Mixed Workload – readers + writers simultaneously")
    with app.test_client() as c:
        admin_token = get_token(c, 'admin', 'admin123')
        user_token  = get_token(c, 'rahul', 'fixiit123')

    reader_errors = []
    writer_errors = []
    lock          = threading.Lock()

    def reader(_):
        with app.test_client() as c:
            r = c.get('/complaints', headers=auth_headers(admin_token))
            if r.status_code != 200:
                with lock:
                    reader_errors.append(r.status_code)

    def writer(idx):
        with app.test_client() as c:
            r = c.post('/complaints',
                       headers=auth_headers(user_token),
                       json={'description': f'Mixed workload write {idx}',
                             'location_type': 'location',
                             'location_id': 1,
                             'room_number': ''})
            if r.status_code not in (200, 201):
                with lock:
                    writer_errors.append(r.status_code)

    with ThreadPoolExecutor(max_workers=30) as ex:
        tasks = ([ex.submit(reader, i) for i in range(20)] +
                 [ex.submit(writer, i) for i in range(10)])
        for f in as_completed(tasks):
            f.result()

    record("Mixed Workload – readers never fail",
           len(reader_errors) == 0,
           f"reader errors: {reader_errors}")
    record("Mixed Workload – writers never fail",
           len(writer_errors) == 0,
           f"writer errors: {writer_errors}")

    conn = db_connect()
    try:
        conn.execute("DELETE FROM complaint WHERE description LIKE 'Mixed workload write%'")
        conn.commit()
    finally:
        conn.close()


# ─────────────────────────────────────────────────────────────────────────────
# Test 7 – Isolation: Users Cannot See Each Other's Private Data
# ─────────────────────────────────────────────────────────────────────────────

def test_isolation():
    print("\n[Test 7] Isolation – users cannot see each other's complaints")
    with app.test_client() as c:
        rahul_token  = get_token(c, 'rahul',  'fixiit123')
        kushal_token = get_token(c, 'kushal', 'kushal123')
        r_rahul  = c.get('/complaints', headers=auth_headers(rahul_token))
        r_kushal = c.get('/complaints', headers=auth_headers(kushal_token))

    rahul_ids  = {x['id'] for x in r_rahul.get_json().get('complaints', [])}
    kushal_ids = {x['id'] for x in r_kushal.get_json().get('complaints', [])}
    overlap    = rahul_ids & kushal_ids
    record("Isolation – rahul and kushal see no overlapping complaints",
           len(overlap) == 0,
           f"overlapping complaint IDs: {overlap}")


# ─────────────────────────────────────────────────────────────────────────────
# Test 8 – Atomicity: BEGIN + ROLLBACK leaves no partial data
# ─────────────────────────────────────────────────────────────────────────────

def test_sqlite_atomicity():
    print("\n[Test 8] Atomicity – SQLite BEGIN/ROLLBACK leaves no partial data")
    conn = db_connect()
    mid_count = None
    try:
        before    = conn.execute("SELECT COUNT(*) FROM complaint").fetchone()[0]
        member_id = conn.execute("SELECT member_id FROM member LIMIT 1").fetchone()[0]
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO complaint (member_id, issue_type_id, priority_id, status_id, "
            "description, created_at, location_id) VALUES (?, 1, 2, 1, 'ATOMIC TEST', datetime('now'), 1)",
            (member_id,)
        )
        mid_count = conn.execute("SELECT COUNT(*) FROM complaint").fetchone()[0]
        raise RuntimeError("SIMULATED CRASH before commit")
    except RuntimeError:
        conn.execute("ROLLBACK")
    finally:
        after = conn.execute("SELECT COUNT(*) FROM complaint").fetchone()[0]
        conn.close()

    record("SQLite Atomicity – row count unchanged after rollback",
           after == before,
           f"before={before}, mid-tx={mid_count}, after={after}")


# ─────────────────────────────────────────────────────────────────────────────
# Test 9 – Durability: committed data survives connection close & reopen
# ─────────────────────────────────────────────────────────────────────────────

def test_durability():
    print("\n[Test 9] Durability – committed data persists after connection close & reopen")
    MARKER = 'DURABILITY_TEST_MARKER_XQ9'

    # Phase 1: insert, commit, close — simulates server restart
    conn = db_connect()
    try:
        member_id = conn.execute("SELECT member_id FROM member LIMIT 1").fetchone()[0]
        conn.execute(
            "INSERT INTO complaint (member_id, issue_type_id, priority_id, status_id, "
            "description, created_at, location_id) VALUES (?, 1, 2, 1, ?, datetime('now'), 1)",
            (member_id, MARKER)
        )
        conn.commit()
    finally:
        conn.close()

    # Phase 2: fresh connection — record must still exist
    conn2 = db_connect()
    try:
        row      = conn2.execute(
            "SELECT complaint_id FROM complaint WHERE description = ?", (MARKER,)
        ).fetchone()
        survived = row is not None
        record("Durability – committed row exists after connection close & reopen",
               survived,
               f"complaint_id = {row[0] if row else 'NOT FOUND'}")

        # Phase 3: rollback inside this same fresh connection
        try:
            conn2.execute("BEGIN")
            conn2.execute(
                "INSERT INTO complaint (member_id, issue_type_id, priority_id, status_id, "
                "description, created_at, location_id) VALUES (?, 1, 2, 1, 'ROLLBACK_MARKER', datetime('now'), 1)",
                (member_id,)
            )
            raise RuntimeError("SIMULATED CRASH")
        except RuntimeError:
            conn2.execute("ROLLBACK")
    finally:
        conn2.close()

    # Phase 4: yet another fresh connection — rollback row must be absent
    conn3 = db_connect()
    try:
        rollback_row = conn3.execute(
            "SELECT complaint_id FROM complaint WHERE description = 'ROLLBACK_MARKER'"
        ).fetchone()
        record("Durability – rolled-back row absent after connection reopen",
               rollback_row is None,
               "ROLLBACK_MARKER" + (" found (BAD)" if rollback_row else " not found (GOOD)"))
        # Cleanup
        conn3.execute("DELETE FROM complaint WHERE description = ?", (MARKER,))
        conn3.commit()
    finally:
        conn3.close()


# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────

def print_summary():
    print("\n" + "=" * 60)
    print("  STRESS TEST SUMMARY")
    print("=" * 60)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total  = len(RESULTS)
    for name, ok, msg in RESULTS:
        print(f"  [{'✓' if ok else '✗'}] {name}")
    print("-" * 60)
    print(f"  {passed}/{total} tests passed")
    print("=" * 60)


if __name__ == '__main__':
    print("=" * 60)
    print("  FixIIT – Module B / Assignment 3 Stress Tests")
    print("=" * 60)

    test_concurrent_login()
    test_race_condition_complaint_create()
    test_concurrent_status_update()
    test_failure_simulation()
    test_stress_sequential()
    test_stress_concurrent()
    test_concurrent_mixed_workload()
    test_isolation()
    test_sqlite_atomicity()
    test_durability()

    print_summary()
