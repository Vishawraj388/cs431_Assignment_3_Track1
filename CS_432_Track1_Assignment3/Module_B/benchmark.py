import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app.app import app

QUERY = '''
    SELECT
        c.complaint_id,
        c.description,
        u.username,
        u.email,
        m.name AS member_name,
        s.status_name
    FROM complaint c
    JOIN member m ON c.member_id = m.member_id
    JOIN users u ON m.user_id = u.id
    JOIN status s ON c.status_id = s.status_id
    ORDER BY c.created_at DESC
'''

DROP_INDEXES = [
    "DROP INDEX IF EXISTS idx_complaint_member_id;",
    "DROP INDEX IF EXISTS idx_complaint_status_id;",
    "DROP INDEX IF EXISTS idx_complaint_created_at;",
]

CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_complaint_member_id ON complaint(member_id);",
    "CREATE INDEX IF NOT EXISTS idx_complaint_status_id ON complaint(status_id);",
    "CREATE INDEX IF NOT EXISTS idx_complaint_created_at ON complaint(created_at DESC);",
]


def get_connection():
    # timeout=20 prevents "database is locked" when the Flask test client
    # holds a WAL read lock at the same time as the benchmark write.
    # check_same_thread=False is safe here because we use one connection
    # sequentially in the main thread only.
    return sqlite3.connect(
        ROOT / 'app' / 'local_database.db',
        timeout=20,
        check_same_thread=False
    )


def benchmark_sql(cursor, runs=2000):
    start = time.perf_counter()
    for _ in range(runs):
        cursor.execute(QUERY).fetchall()
    return time.perf_counter() - start


def benchmark_api(client, token, runs=200):
    headers = {'x-access-token': token}
    start = time.perf_counter()
    for _ in range(runs):
        response = client.get('/complaints', headers=headers)
        if response.status_code != 200:
            raise RuntimeError(f"Benchmark request failed: {response.status_code} {response.get_json()}")
    return time.perf_counter() - start


def get_admin_token(client):
    response = client.post('/login', json={'user': 'admin', 'password': 'admin123'})
    payload = response.get_json()
    if response.status_code != 200:
        raise RuntimeError(f"Could not authenticate benchmark user: {payload}")
    return payload['session_token']


def explain_plan(cursor):
    return cursor.execute(f"EXPLAIN QUERY PLAN {QUERY}").fetchall()


def print_plan(label, plan_rows):
    print(label)
    for step in plan_rows:
        print(f" -> {step[3]}")
    print()


def run_benchmark():
    conn = get_connection()
    cursor = conn.cursor()

    # Drop indexes first so we get a fair "before" baseline
    for stmt in DROP_INDEXES:
        cursor.execute(stmt)
    conn.commit()

    print("==================================================")
    print(" PART 1: BEFORE INDEXING")
    print("==================================================")
    print_plan("Execution Plan:", explain_plan(cursor))
    sql_before = benchmark_sql(cursor)
    print(f"SQL Execution Time (2000 runs): {sql_before:.4f} seconds\n")

    # Close raw connection before opening the Flask test client so SQLite
    # WAL doesn't produce a "database is locked" error.
    conn.close()

    with app.test_client() as client:
        token = get_admin_token(client)
        api_before = benchmark_api(client, token)
        print(f"API Response Time (200 runs): {api_before:.4f} seconds\n")

    # Reopen for index creation
    conn = get_connection()
    cursor = conn.cursor()

    print("==================================================")
    print(" PART 2: APPLYING INDEXES")
    print("==================================================")
    for stmt in CREATE_INDEXES:
        cursor.execute(stmt)
    conn.commit()
    print("Indexes created successfully!\n")

    print("==================================================")
    print(" PART 3: AFTER INDEXING")
    print("==================================================")
    print_plan("Execution Plan:", explain_plan(cursor))
    sql_after = benchmark_sql(cursor)
    print(f"SQL Execution Time (2000 runs): {sql_after:.4f} seconds\n")

    conn.close()

    with app.test_client() as client:
        token = get_admin_token(client)
        api_after = benchmark_api(client, token)
        print(f"API Response Time (200 runs): {api_after:.4f} seconds\n")

    print("==================================================")
    print(f"SQL Speedup: {(sql_before / sql_after):.2f}x" if sql_after else "SQL Speedup: N/A")
    print(f"API Speedup: {(api_before / api_after):.2f}x" if api_after else "API Speedup: N/A")
    print("==================================================")


if __name__ == '__main__':
    run_benchmark()
