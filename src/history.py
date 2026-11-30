# -*- coding: utf-8 -*-
"""SQLite 备份历史库：日期、时间、用时、文件数、字节数、状态、错误。"""
import os
import sqlite3
import threading
from datetime import datetime, timedelta


class HistoryDB:
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self):
        with self._lock, self._conn:
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS backups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL,
                    duration_sec REAL NOT NULL,
                    status TEXT NOT NULL,
                    source TEXT NOT NULL,
                    target TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    files_total INTEGER NOT NULL,
                    files_copied INTEGER NOT NULL,
                    files_skipped INTEGER NOT NULL,
                    files_failed INTEGER NOT NULL,
                    bytes_copied INTEGER NOT NULL,
                    message TEXT NOT NULL DEFAULT ''
                )
            """)
            self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_backups_start ON backups(start_time DESC)
            """)

    def add(self, rec):
        with self._lock, self._conn:
            cur = self._conn.execute("""
                INSERT INTO backups
                (start_time, end_time, duration_sec, status, source, target, mode,
                 files_total, files_copied, files_skipped, files_failed, bytes_copied, message)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                rec["start_time"], rec["end_time"], rec["duration_sec"], rec["status"],
                rec["source"], rec["target"], rec["mode"], rec["files_total"],
                rec["files_copied"], rec["files_skipped"], rec["files_failed"],
                rec["bytes_copied"], rec.get("message", ""),
            ))
            return cur.lastrowid

    def delete(self, backup_id):
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM backups WHERE id=?", (backup_id,))

    def clear(self):
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM backups")

    def purge_old(self, days):
        if not days or days <= 0:
            return 0
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM backups WHERE start_time < ?", (cutoff,))
            return cur.rowcount

    def list(self, limit=300):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM backups ORDER BY start_time DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def get(self, backup_id):
        with self._lock:
            row = self._conn.execute("SELECT * FROM backups WHERE id=?", (backup_id,)).fetchone()
        return dict(row) if row else None

    def last_success(self):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM backups WHERE status IN ('success','partial') "
                "ORDER BY start_time DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def stats(self):
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM backups").fetchone()[0]
            ok = self._conn.execute(
                "SELECT COUNT(*) FROM backups WHERE status IN ('success','partial')"
            ).fetchone()[0]
            copied = self._conn.execute("SELECT COALESCE(SUM(files_copied),0) FROM backups").fetchone()[0]
            bytes_sum = self._conn.execute("SELECT COALESCE(SUM(bytes_copied),0) FROM backups").fetchone()[0]
        return {"total": total, "ok": ok, "copied": copied, "bytes": bytes_sum}

    def export_csv(self, path):
        import csv
        rows = self.list(limit=100000)
        cols = ["id", "start_time", "end_time", "duration_sec", "status", "source", "target",
                "mode", "files_total", "files_copied", "files_skipped", "files_failed",
                "bytes_copied", "message"]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, "") for k in cols})
        return len(rows)
