# Submission source-review copy; upstream production files were not edited.
import os
import sqlite3
import time
from typing import Optional

DB_PATH = os.getenv("DB_PATH", "data/bot.db")


def _connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(r[1] == column for r in rows)


async def init_db():
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                cash INTEGER NOT NULL DEFAULT 0,
                xp INTEGER NOT NULL DEFAULT 0,
                level INTEGER NOT NULL DEFAULT 1,
                last_xp_ts INTEGER NOT NULL DEFAULT 0,
                last_work_ts INTEGER NOT NULL DEFAULT 0,
                last_daily_ts INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        if not _has_column(conn, "users", "voice_xp"):
            cur.execute("ALTER TABLE users ADD COLUMN voice_xp INTEGER NOT NULL DEFAULT 0")
        if not _has_column(conn, "users", "voice_level"):
            cur.execute("ALTER TABLE users ADD COLUMN voice_level INTEGER NOT NULL DEFAULT 1")
        if not _has_column(conn, "users", "last_voice_xp_ts"):
            cur.execute("ALTER TABLE users ADD COLUMN last_voice_xp_ts INTEGER NOT NULL DEFAULT 0")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS shop (
                item_id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                price INTEGER NOT NULL,
                description TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                user_id INTEGER NOT NULL,
                item_name TEXT NOT NULL,
                qty INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, item_name)
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS pets (
                user_id INTEGER PRIMARY KEY,
                species_key TEXT NOT NULL,
                nickname TEXT NOT NULL,
                hunger INTEGER NOT NULL DEFAULT 80,
                mood INTEGER NOT NULL DEFAULT 80,
                energy INTEGER NOT NULL DEFAULT 80,
                bond INTEGER NOT NULL DEFAULT 0,
                training INTEGER NOT NULL DEFAULT 0,
                stage INTEGER NOT NULL DEFAULT 1,
                food INTEGER NOT NULL DEFAULT 3,
                last_feed_ts INTEGER NOT NULL DEFAULT 0,
                last_walk_ts INTEGER NOT NULL DEFAULT 0,
                last_talk_ts INTEGER NOT NULL DEFAULT 0,
                last_train_ts INTEGER NOT NULL DEFAULT 0,
                created_ts INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


async def ensure_user(user_id: int):
    conn = _connect()
    try:
        cur = conn.cursor()
        row = cur.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            cur.execute("INSERT INTO users(user_id) VALUES (?)", (user_id,))
            conn.commit()
    finally:
        conn.close()


async def get_user(user_id: int):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT cash, xp, level, last_xp_ts, last_work_ts, last_daily_ts FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return tuple(row) if row else None
    finally:
        conn.close()


async def get_user_levels(user_id: int) -> Optional[dict]:
    await ensure_user(user_id)
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT xp, level, last_xp_ts, voice_xp, voice_level, last_voice_xp_ts
            FROM users WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
        if not row:
            return None
        return {
            "text_xp": row[0],
            "text_level": row[1],
            "last_text_xp_ts": row[2],
            "voice_xp": row[3],
            "voice_level": row[4],
            "last_voice_xp_ts": row[5],
        }
    finally:
        conn.close()


async def grant_text_xp(user_id: int, amount: int):
    await ensure_user(user_id)
    conn = _connect()
    try:
        conn.execute(
            "UPDATE users SET xp = xp + ?, last_xp_ts = ? WHERE user_id = ?",
            (amount, int(time.time()), user_id),
        )
        conn.commit()
    finally:
        conn.close()


async def grant_voice_xp(user_id: int, amount: int):
    await ensure_user(user_id)
    conn = _connect()
    try:
        conn.execute(
            "UPDATE users SET voice_xp = voice_xp + ?, last_voice_xp_ts = ? WHERE user_id = ?",
            (amount, int(time.time()), user_id),
        )
        conn.commit()
    finally:
        conn.close()


async def set_text_level(user_id: int, level: int):
    await ensure_user(user_id)
    conn = _connect()
    try:
        conn.execute("UPDATE users SET level = ? WHERE user_id = ?", (level, user_id))
        conn.commit()
    finally:
        conn.close()


async def set_voice_level(user_id: int, level: int):
    await ensure_user(user_id)
    conn = _connect()
    try:
        conn.execute("UPDATE users SET voice_level = ? WHERE user_id = ?", (level, user_id))
        conn.commit()
    finally:
        conn.close()


async def add_cash(user_id: int, amount: int):
    await ensure_user(user_id)
    conn = _connect()
    try:
        conn.execute("UPDATE users SET cash = cash + ? WHERE user_id = ?", (amount, user_id))
        conn.commit()
    finally:
        conn.close()


async def set_cash(user_id: int, amount: int):
    await ensure_user(user_id)
    conn = _connect()
    try:
        conn.execute("UPDATE users SET cash = ? WHERE user_id = ?", (amount, user_id))
        conn.commit()
    finally:
        conn.close()


async def grant_xp(user_id: int, amount: int):
    await grant_text_xp(user_id, amount)


async def set_last_times(user_id: int, *, work_ts=None, daily_ts=None):
    await ensure_user(user_id)
    conn = _connect()
    try:
        if work_ts is not None:
            conn.execute("UPDATE users SET last_work_ts = ? WHERE user_id = ?", (int(work_ts), user_id))
        if daily_ts is not None:
            conn.execute("UPDATE users SET last_daily_ts = ? WHERE user_id = ?", (int(daily_ts), user_id))
        conn.commit()
    finally:
        conn.close()


async def set_level(user_id: int, level: int):
    await set_text_level(user_id, level)


async def shop_list():
    conn = _connect()
    try:
        rows = conn.execute("SELECT name, price, IFNULL(description,'') FROM shop ORDER BY price ASC").fetchall()
        return [tuple(r) for r in rows]
    finally:
        conn.close()


async def shop_add(name: str, price: int, description: str | None):
    conn = _connect()
    try:
        conn.execute("INSERT OR REPLACE INTO shop(name, price, description) VALUES (?, ?, ?)", (name, price, description))
        conn.commit()
    finally:
        conn.close()


async def shop_remove(name: str):
    conn = _connect()
    try:
        conn.execute("DELETE FROM shop WHERE name = ?", (name,))
        conn.commit()
    finally:
        conn.close()


async def add_item(user_id: int, item_name: str, qty: int):
    await ensure_user(user_id)
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO inventory(user_id, item_name, qty) VALUES(?,?,?)
            ON CONFLICT(user_id, item_name) DO UPDATE SET qty = qty + excluded.qty
            """,
            (user_id, item_name, qty),
        )
        conn.commit()
    finally:
        conn.close()


async def get_inventory(user_id: int):
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT item_name, qty FROM inventory WHERE user_id = ? AND qty > 0 ORDER BY item_name",
            (user_id,),
        ).fetchall()
        return [tuple(r) for r in rows]
    finally:
        conn.close()


async def buy_item(user_id: int, item_name: str, qty: int):
    conn = _connect()
    try:
        item = conn.execute("SELECT price FROM shop WHERE name = ?", (item_name,)).fetchone()
        if not item:
            return False, "找不到這個商品。"
        price = item[0]
        total = price * qty
        u = conn.execute("SELECT cash FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not u or u[0] < total:
            return False, "餘額不足。"
        conn.execute("UPDATE users SET cash = cash - ? WHERE user_id = ?", (total, user_id))
        conn.execute(
            """
            INSERT INTO inventory(user_id, item_name, qty) VALUES(?,?,?)
            ON CONFLICT(user_id, item_name) DO UPDATE SET qty = qty + excluded.qty
            """,
            (user_id, item_name, qty),
        )
        conn.commit()
        return True, f"已購買 {item_name} x{qty}（共 {total}）"
    finally:
        conn.close()


# ---------- pet system ----------
def _clamp(value: int, min_value: int = 0, max_value: int = 100) -> int:
    return max(min_value, min(max_value, value))


async def create_pet(user_id: int, species_key: str, nickname: str):
    now = int(time.time())
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO pets(
                user_id, species_key, nickname, hunger, mood, energy, bond,
                training, stage, food, created_ts
            ) VALUES (?, ?, ?, 80, 80, 80, 10, 0, 1, 3, ?)
            """,
            (user_id, species_key, nickname, now),
        )
        conn.commit()
    finally:
        conn.close()


async def get_pet(user_id: int):
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT user_id, species_key, nickname, hunger, mood, energy, bond,
                   training, stage, food, last_feed_ts, last_walk_ts, last_talk_ts,
                   last_train_ts, created_ts
            FROM pets WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
        return tuple(row) if row else None
    finally:
        conn.close()


async def get_pet_summary(user_id: int):
    row = await get_pet(user_id)
    if not row:
        return None
    return {
        "user_id": row[0],
        "species_key": row[1],
        "nickname": row[2],
        "hunger": row[3],
        "mood": row[4],
        "energy": row[5],
        "bond": row[6],
        "training": row[7],
        "stage": row[8],
        "food": row[9],
    }


async def feed_pet(user_id: int):
    pet = await get_pet(user_id)
    if not pet:
        return False, "你還沒有領養吉祥物。"
    food = pet[9]
    if food <= 0:
        return False, "你目前沒有飼料。"

    hunger = _clamp(pet[3] + 20)
    mood = _clamp(pet[4] + 6)
    bond = _clamp(pet[6] + 2)
    now = int(time.time())
    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE pets
            SET food = food - 1,
                hunger = ?,
                mood = ?,
                bond = ?,
                last_feed_ts = ?
            WHERE user_id = ?
            """,
            (hunger, mood, bond, now, user_id),
        )
        conn.commit()
    finally:
        conn.close()
    return True, f"{pet[2]} 吃得很開心！目前飽食 {hunger}、心情 {mood}。"


async def talk_pet(user_id: int):
    pet = await get_pet(user_id)
    if not pet:
        return False, None, "你還沒有領養吉祥物。"

    now = int(time.time())
    if now - pet[12] < 1800:
        return False, None, "你們剛聊過天，晚點再來看看牠想說什麼。"

    mood = _clamp(pet[4] + 8)
    bond = _clamp(pet[6] + 3)
    conn = _connect()
    try:
        conn.execute(
            "UPDATE pets SET mood = ?, bond = ?, last_talk_ts = ? WHERE user_id = ?",
            (mood, bond, now, user_id),
        )
        conn.commit()
    finally:
        conn.close()
    updated = await get_pet(user_id)
    return True, updated, f"你陪 {pet[2]} 聊了一下，牠看起來更信任你了。"


async def walk_pet(user_id: int):
    pet = await get_pet(user_id)
    if not pet:
        return False, "你還沒有領養吉祥物。"

    now = int(time.time())
    if now - pet[11] < 3600:
        return False, "今天已經散步過一次了，等等再出門吧。"

    mood = _clamp(pet[4] + 10)
    energy = _clamp(pet[5] - 8)
    bond = _clamp(pet[6] + 4)
    conn = _connect()
    try:
        conn.execute(
            "UPDATE pets SET mood = ?, energy = ?, bond = ?, last_walk_ts = ? WHERE user_id = ?",
            (mood, energy, bond, now, user_id),
        )
        conn.commit()
    finally:
        conn.close()
    return True, f"你帶 {pet[2]} 散步回來了。心情提升到 {mood}，親密增加到 {bond}。"


async def train_pet(user_id: int):
    pet = await get_pet(user_id)
    if not pet:
        return False, "你還沒有領養吉祥物。"

    now = int(time.time())
    if now - pet[13] < 3600:
        return False, "剛訓練過，先讓牠休息一下。"

    if pet[5] < 15:
        return False, "牠太累了，先聊天或餵食再訓練。"

    training = _clamp(pet[7] + 12)
    energy = _clamp(pet[5] - 12)
    hunger = _clamp(pet[3] - 6)
    mood = _clamp(pet[4] + 4)
    bond = _clamp(pet[6] + 3)
    stage = pet[8]
    if training >= 60 and bond >= 40:
        stage = max(stage, 2)
    if training >= 95 and bond >= 70:
        stage = max(stage, 3)

    conn = _connect()
    try:
        conn.execute(
            """
            UPDATE pets
            SET training = ?, energy = ?, hunger = ?, mood = ?, bond = ?,
                stage = ?, last_train_ts = ?
            WHERE user_id = ?
            """,
            (training, energy, hunger, mood, bond, stage, now, user_id),
        )
        conn.commit()
    finally:
        conn.close()

    msg = f"訓練完成！訓練值提升到 {training}。"
    if stage > pet[8]:
        msg += f"\n✨ {pet[2]} 成長到第 {stage} 階段了！"
    return True, msg


async def list_public_pets(limit: int = 10):
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT user_id, species_key, nickname, bond, training, stage FROM pets ORDER BY stage DESC, bond DESC, training DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [tuple(r) for r in rows]
    finally:
        conn.close()
