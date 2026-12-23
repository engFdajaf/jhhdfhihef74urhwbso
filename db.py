"""SQLite storage: users, channels, settings, observed bans and global options."""

from __future__ import annotations

import json
import os
import sqlite3
import time

import config

PATH = os.environ.get("DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "mohelper.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, username TEXT, seen REAL, blocked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY, title TEXT, type TEXT, owner INTEGER,
                                 active INTEGER DEFAULT 1, settings TEXT DEFAULT '{}', last_msg INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS bans(chat_id INTEGER, user_id INTEGER, name TEXT, ts REAL, PRIMARY KEY(chat_id, user_id));
CREATE TABLE IF NOT EXISTS members(chat_id INTEGER, user_id INTEGER, PRIMARY KEY(chat_id, user_id));
CREATE TABLE IF NOT EXISTS promoted(chat_id INTEGER, user_id INTEGER, name TEXT, PRIMARY KEY(chat_id, user_id));
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
"""

# Global options. First values come from config.py; changes made in /admin are stored and win.
DEFAULTS = {
    "nsfw_enabled": True,
    "delete_suggestive": config.DELETE_SUGGESTIVE,
    "notice": config.NOTICE,
    "notice_seconds": config.NOTICE_SECONDS,
    "ban_threshold": config.BAN_THRESHOLD,
    "maintenance": False,
    "force_sub": True,
    "force_sub_channels": config.FORCE_SUB_CHANNELS,
    "source_label": config.CHANNEL_NAME,
    "source_url": config.CHANNEL_URL,
    "welcome_extra": "",
    "notify_new_users": False,
    "banned_users": [],
}

_conn: sqlite3.Connection | None = None


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(PATH, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
    return _conn


def q(sql: str, *args) -> list[sqlite3.Row]:
    return conn().execute(sql, args).fetchall()


def one(sql: str, *args) -> sqlite3.Row | None:
    return conn().execute(sql, args).fetchone()


# ---------------------------------------------------------------- global options and counters

def cfg(key: str):
    row = one("SELECT value FROM kv WHERE key=?", key)
    if row:
        return json.loads(row["value"])
    value = DEFAULTS.get(key)
    return list(value) if isinstance(value, list) else value


def set_cfg(key: str, value) -> None:
    q("INSERT OR REPLACE INTO kv(key, value) VALUES(?, ?)", key, json.dumps(value, ensure_ascii=False))


def bump(name: str, by: int = 1) -> None:
    set_cfg("stat:" + name, (cfg("stat:" + name) or 0) + by)


def stat(name: str) -> int:
    return cfg("stat:" + name) or 0


# ---------------------------------------------------------------- users

def touch_user(user_id: int, name: str, username: str | None) -> bool:
    """Record a private-chat user; returns True the first time."""
    new = one("SELECT 1 FROM users WHERE id=?", user_id) is None
    q("INSERT INTO users(id, name, username, seen) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
      "name=excluded.name, username=excluded.username, seen=excluded.seen, blocked=0",
      user_id, name, username, time.time())
    return new


# ---------------------------------------------------------------- chats

def add_chat(chat_id: int, title: str, ctype: str, owner: int) -> None:
    q("INSERT INTO chats(id, title, type, owner) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
      "title=excluded.title, type=excluded.type, owner=excluded.owner", chat_id, title, ctype, owner)


def chat(chat_id: int) -> sqlite3.Row | None:
    return one("SELECT * FROM chats WHERE id=?", chat_id)


def chats_of(owner: int) -> list[sqlite3.Row]:
    return q("SELECT * FROM chats WHERE owner=? ORDER BY title", owner)


def drop_chat(chat_id: int) -> None:
    for table, column in (("chats", "id"), ("bans", "chat_id"), ("members", "chat_id"), ("promoted", "chat_id")):
        q(f"DELETE FROM {table} WHERE {column}=?", chat_id)


def settings(chat_id: int) -> dict:
    row = chat(chat_id)
    data = json.loads(row["settings"]) if row else {}
    data.setdefault("locks", [])       # names of locked content types
    data.setdefault("flags", {"commands": True, "nsfw": True})
    return data


def save_settings(chat_id: int, data: dict) -> None:
    q("UPDATE chats SET settings=? WHERE id=?", json.dumps(data, ensure_ascii=False), chat_id)
