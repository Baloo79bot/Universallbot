import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional
from zoneinfo import ZoneInfo


class Database:
    def __init__(self, path: Path, timezone: str = "Europe/Rome") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.tz = ZoneInfo(timezone)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY,
                title TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS members (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT,
                first_name TEXT,
                last_name TEXT,
                is_bot INTEGER NOT NULL DEFAULT 0,
                gender TEXT,
                birthday TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                last_seen TEXT,
                first_seen TEXT,
                last_message_at TEXT,
                inactivity_notified INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                sent_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS birthday_sent (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                year INTEGER NOT NULL,
                PRIMARY KEY (chat_id, user_id, year)
            );

            CREATE TABLE IF NOT EXISTS ranking_sent (
                chat_id INTEGER NOT NULL,
                week_start TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, week_start)
            );

            CREATE TABLE IF NOT EXISTS daily_ranking_sent (
                chat_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, day)
            );

            CREATE TABLE IF NOT EXISTS milestone_sent (
                chat_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                milestone INTEGER NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, day, milestone)
            );

            CREATE TABLE IF NOT EXISTS admin_inbox (
                user_id INTEGER PRIMARY KEY,
                started_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS inactive_report_sent (
                chat_id INTEGER NOT NULL,
                week_start TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, week_start)
            );

            CREATE TABLE IF NOT EXISTS bot_settings (
                chat_id INTEGER NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (chat_id, key)
            );

            CREATE INDEX IF NOT EXISTS idx_messages_chat_time
                ON messages (chat_id, sent_at);
            CREATE INDEX IF NOT EXISTS idx_members_gender
                ON members (chat_id, gender, active);
            """
        )
        self.conn.commit()
        self._migrate()
        self._backfill_activity()

    def _columns(self, table: str) -> set[str]:
        rows = self.conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {row["name"] for row in rows}

    def _migrate(self) -> None:
        columns = self._columns("members")
        statements = []
        if "first_seen" not in columns:
            statements.append("ALTER TABLE members ADD COLUMN first_seen TEXT")
        if "last_message_at" not in columns:
            statements.append("ALTER TABLE members ADD COLUMN last_message_at TEXT")
        if "inactivity_notified" not in columns:
            statements.append(
                "ALTER TABLE members ADD COLUMN inactivity_notified INTEGER NOT NULL DEFAULT 0"
            )
        for sql in statements:
            self.conn.execute(sql)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inactivity_digest_sent (
                chat_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, day)
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_ranking_sent (
                chat_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, day)
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS milestone_sent (
                chat_id INTEGER NOT NULL,
                day TEXT NOT NULL,
                milestone INTEGER NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, day, milestone)
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_inbox (
                user_id INTEGER PRIMARY KEY,
                started_at TEXT NOT NULL
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inactive_report_sent (
                chat_id INTEGER NOT NULL,
                week_start TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, week_start)
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_settings (
                chat_id INTEGER NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (chat_id, key)
            )
            """
        )
        self.conn.commit()

    def _backfill_activity(self) -> None:
        self.conn.execute(
            """
            UPDATE members
            SET first_seen = COALESCE(first_seen, last_seen)
            WHERE first_seen IS NULL
            """
        )
        self.conn.execute(
            """
            UPDATE members
            SET last_message_at = (
                SELECT MAX(messages.sent_at)
                FROM messages
                WHERE messages.chat_id = members.chat_id
                  AND messages.user_id = members.user_id
            )
            WHERE last_message_at IS NULL
            """
        )
        self.conn.commit()

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def upsert_chat(self, chat_id: int, title: Optional[str]) -> None:
        self.conn.execute(
            """
            INSERT INTO chats (chat_id, title, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                title = excluded.title,
                updated_at = excluded.updated_at
            """,
            (chat_id, title, self.now().isoformat()),
        )
        self.conn.commit()

    def list_chats(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT chat_id, title FROM chats"))

    def get_chat(self, chat_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT chat_id, title FROM chats WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()

    def register_admin_inbox(self, user_id: int) -> None:
        self.conn.execute(
            """
            INSERT INTO admin_inbox (user_id, started_at)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET started_at = excluded.started_at
            """,
            (user_id, self.now().isoformat()),
        )
        self.conn.commit()

    def admin_has_inbox(self, user_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM admin_inbox WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return row is not None

    def upsert_member(
        self,
        chat_id: int,
        user_id: int,
        username: Optional[str],
        first_name: Optional[str],
        last_name: Optional[str],
        is_bot: bool = False,
        active: bool = True,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO members (
                chat_id, user_id, username, first_name, last_name,
                is_bot, active, last_seen, first_seen
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name,
                last_name = excluded.last_name,
                is_bot = excluded.is_bot,
                active = excluded.active,
                last_seen = excluded.last_seen,
                first_seen = COALESCE(members.first_seen, excluded.first_seen)
            """,
            (
                chat_id,
                user_id,
                username,
                first_name,
                last_name,
                1 if is_bot else 0,
                1 if active else 0,
                self.now().isoformat(),
                self.now().isoformat(),
            ),
        )
        self.conn.commit()

    def set_member_active(self, chat_id: int, user_id: int, active: bool) -> None:
        self.conn.execute(
            """
            UPDATE members
            SET active = ?, last_seen = ?
            WHERE chat_id = ? AND user_id = ?
            """,
            (1 if active else 0, self.now().isoformat(), chat_id, user_id),
        )
        self.conn.commit()

    def get_member(self, chat_id: int, user_id: int) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM members WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        ).fetchone()

    def find_member_by_username(
        self, chat_id: int, username: str, include_inactive: bool = False
    ) -> Optional[sqlite3.Row]:
        clean = username.lstrip("@").lower()
        if include_inactive:
            return self.conn.execute(
                """
                SELECT * FROM members
                WHERE chat_id = ? AND lower(username) = ?
                """,
                (chat_id, clean),
            ).fetchone()
        return self.conn.execute(
            """
            SELECT * FROM members
            WHERE chat_id = ? AND lower(username) = ? AND active = 1
            """,
            (chat_id, clean),
        ).fetchone()

    def list_active_members(self, chat_id: int) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT * FROM members
                WHERE chat_id = ? AND active = 1 AND is_bot = 0
                ORDER BY lower(COALESCE(first_name, username, ''))
                """,
                (chat_id,),
            )
        )

    def list_by_gender(self, chat_id: int, gender: str) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT * FROM members
                WHERE chat_id = ? AND active = 1 AND is_bot = 0 AND gender = ?
                ORDER BY lower(COALESCE(first_name, username, ''))
                """,
                (chat_id, gender),
            )
        )

    def set_gender(self, chat_id: int, user_id: int, gender: Optional[str]) -> None:
        self.conn.execute(
            "UPDATE members SET gender = ? WHERE chat_id = ? AND user_id = ?",
            (gender, chat_id, user_id),
        )
        self.conn.commit()

    def set_birthday(self, chat_id: int, user_id: int, birthday: Optional[str]) -> None:
        self.conn.execute(
            "UPDATE members SET birthday = ? WHERE chat_id = ? AND user_id = ?",
            (birthday, chat_id, user_id),
        )
        self.conn.commit()

    def list_birthdays(self, chat_id: int) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT * FROM members
                WHERE chat_id = ? AND active = 1 AND is_bot = 0
                  AND birthday IS NOT NULL
                ORDER BY substr(birthday, -5), lower(COALESCE(first_name, ''))
                """,
                (chat_id,),
            )
        )

    def birthdays_on(self, chat_id: int, month_day: str) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT * FROM members
                WHERE chat_id = ? AND active = 1 AND is_bot = 0
                  AND birthday IS NOT NULL
                  AND substr(birthday, -5) = ?
                """,
                (chat_id, month_day),
            )
        )

    def birthday_already_sent(self, chat_id: int, user_id: int, year: int) -> bool:
        row = self.conn.execute(
            """
            SELECT 1 FROM birthday_sent
            WHERE chat_id = ? AND user_id = ? AND year = ?
            """,
            (chat_id, user_id, year),
        ).fetchone()
        return row is not None

    def mark_birthday_sent(self, chat_id: int, user_id: int, year: int) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO birthday_sent (chat_id, user_id, year)
            VALUES (?, ?, ?)
            """,
            (chat_id, user_id, year),
        )
        self.conn.commit()

    def add_message(self, chat_id: int, user_id: int, sent_at: Optional[datetime] = None) -> None:
        when = sent_at or self.now()
        if when.tzinfo is None:
            when = when.replace(tzinfo=self.tz)
        stored = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        self.conn.execute(
            "INSERT INTO messages (chat_id, user_id, sent_at) VALUES (?, ?, ?)",
            (chat_id, user_id, stored),
        )
        self.conn.execute(
            """
            UPDATE members
            SET last_message_at = ?, inactivity_notified = 0, last_seen = ?
            WHERE chat_id = ? AND user_id = ?
            """,
            (stored, self.now().isoformat(), chat_id, user_id),
        )
        self.conn.commit()

    def week_bounds(self, when: Optional[datetime] = None) -> tuple[datetime, datetime]:
        now = when or self.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=self.tz)
        now = now.astimezone(self.tz)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
            days=now.weekday()
        )
        end = start + timedelta(days=7)
        return start, end

    def previous_week_bounds(
        self, when: Optional[datetime] = None
    ) -> tuple[datetime, datetime]:
        start, _end = self.week_bounds(when)
        previous_start = start - timedelta(days=7)
        return previous_start, start

    def day_bounds(self, when: Optional[datetime] = None) -> tuple[datetime, datetime]:
        now = when or self.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=self.tz)
        now = now.astimezone(self.tz)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        return start, end

    def ranking_between(
        self,
        chat_id: int,
        start: datetime,
        end: datetime,
        limit: int = 10,
    ) -> list[sqlite3.Row]:
        start_utc = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        end_utc = end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        return list(
            self.conn.execute(
                """
                SELECT
                    m.user_id,
                    mem.username,
                    mem.first_name,
                    mem.last_name,
                    mem.last_message_at,
                    COUNT(*) AS total
                FROM messages m
                LEFT JOIN members mem
                    ON mem.chat_id = m.chat_id AND mem.user_id = m.user_id
                WHERE m.chat_id = ?
                  AND m.sent_at >= ?
                  AND m.sent_at < ?
                GROUP BY m.user_id
                ORDER BY total DESC, lower(COALESCE(mem.first_name, mem.username, ''))
                LIMIT ?
                """,
                (chat_id, start_utc, end_utc, limit),
            )
        )

    def weekly_ranking(
        self,
        chat_id: int,
        limit: int = 10,
        when: Optional[datetime] = None,
    ) -> list[sqlite3.Row]:
        start, end = self.week_bounds(when)
        return self.ranking_between(chat_id, start, end, limit)

    def daily_ranking(
        self,
        chat_id: int,
        limit: int = 10,
        when: Optional[datetime] = None,
    ) -> list[sqlite3.Row]:
        start, end = self.day_bounds(when)
        return self.ranking_between(chat_id, start, end, limit)

    def user_message_count(self, chat_id: int, user_id: int) -> int:
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total
            FROM messages
            WHERE chat_id = ? AND user_id = ?
            """,
            (chat_id, user_id),
        ).fetchone()
        return int(row["total"] if row else 0)

    def daily_message_count(
        self, chat_id: int, when: Optional[datetime] = None
    ) -> int:
        start, end = self.day_bounds(when)
        start_utc = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        end_utc = end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total
            FROM messages
            WHERE chat_id = ? AND sent_at >= ? AND sent_at < ?
            """,
            (chat_id, start_utc, end_utc),
        ).fetchone()
        return int(row["total"] if row else 0)

    def ranking_already_sent(self, chat_id: int, week_start: datetime) -> bool:
        key = week_start.astimezone(self.tz).strftime("%Y-%m-%d")
        row = self.conn.execute(
            """
            SELECT 1 FROM ranking_sent
            WHERE chat_id = ? AND week_start = ?
            """,
            (chat_id, key),
        ).fetchone()
        return row is not None

    def mark_member_left(self, chat_id: int, user_id: int) -> Optional[sqlite3.Row]:
        member = self.get_member(chat_id, user_id)
        self.conn.execute(
            """
            UPDATE members
            SET active = 0, gender = NULL, last_seen = ?
            WHERE chat_id = ? AND user_id = ?
            """,
            (self.now().isoformat(), chat_id, user_id),
        )
        self.conn.commit()
        return member

    def _parse_stored_time(self, value: Optional[str]) -> Optional[datetime]:
        if not value:
            return None
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(self.tz)

    def inactive_members(
        self, chat_id: int, days: int = 7, only_unnotified: bool = False
    ) -> list[sqlite3.Row]:
        cutoff = self.now() - timedelta(days=days)
        sql = """
            SELECT * FROM members
            WHERE chat_id = ? AND active = 1 AND is_bot = 0
        """
        if only_unnotified:
            sql += " AND inactivity_notified = 0"
        sql += " ORDER BY lower(COALESCE(first_name, username, ''))"
        rows = list(self.conn.execute(sql, (chat_id,)))
        inactive = []
        for row in rows:
            last_activity = self._parse_stored_time(
                row["last_message_at"] or row["first_seen"] or row["last_seen"]
            )
            if last_activity and last_activity <= cutoff:
                inactive.append(row)
        return inactive

    def mark_inactivity_notified(self, chat_id: int, user_ids: list[int]) -> None:
        for user_id in user_ids:
            self.conn.execute(
                """
                UPDATE members
                SET inactivity_notified = 1
                WHERE chat_id = ? AND user_id = ?
                """,
                (chat_id, user_id),
            )
        self.conn.commit()

    def inactivity_digest_already_sent(self, chat_id: int, day: str) -> bool:
        row = self.conn.execute(
            """
            SELECT 1 FROM inactivity_digest_sent
            WHERE chat_id = ? AND day = ?
            """,
            (chat_id, day),
        ).fetchone()
        return row is not None

    def mark_inactivity_digest_sent(self, chat_id: int, day: str) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO inactivity_digest_sent (chat_id, day, sent_at)
            VALUES (?, ?, ?)
            """,
            (chat_id, day, self.now().isoformat()),
        )
        self.conn.commit()

    def daily_ranking_already_sent(self, chat_id: int, day: str) -> bool:
        row = self.conn.execute(
            """
            SELECT 1 FROM daily_ranking_sent
            WHERE chat_id = ? AND day = ?
            """,
            (chat_id, day),
        ).fetchone()
        return row is not None

    def mark_daily_ranking_sent(self, chat_id: int, day: str) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO daily_ranking_sent (chat_id, day, sent_at)
            VALUES (?, ?, ?)
            """,
            (chat_id, day, self.now().isoformat()),
        )
        self.conn.commit()

    def milestone_already_sent(self, chat_id: int, day: str, milestone: int) -> bool:
        row = self.conn.execute(
            """
            SELECT 1 FROM milestone_sent
            WHERE chat_id = ? AND day = ? AND milestone = ?
            """,
            (chat_id, day, milestone),
        ).fetchone()
        return row is not None

    def mark_milestone_sent(self, chat_id: int, day: str, milestone: int) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO milestone_sent (chat_id, day, milestone, sent_at)
            VALUES (?, ?, ?, ?)
            """,
            (chat_id, day, milestone, self.now().isoformat()),
        )
        self.conn.commit()

    def inactive_report_already_sent(self, chat_id: int, week_start: datetime) -> bool:
        key = week_start.astimezone(self.tz).strftime("%Y-%m-%d")
        row = self.conn.execute(
            """
            SELECT 1 FROM inactive_report_sent
            WHERE chat_id = ? AND week_start = ?
            """,
            (chat_id, key),
        ).fetchone()
        return row is not None

    def mark_inactive_report_sent(self, chat_id: int, week_start: datetime) -> None:
        key = week_start.astimezone(self.tz).strftime("%Y-%m-%d")
        self.conn.execute(
            """
            INSERT OR IGNORE INTO inactive_report_sent (chat_id, week_start, sent_at)
            VALUES (?, ?, ?)
            """,
            (chat_id, key, self.now().isoformat()),
        )
        self.conn.commit()

    def mark_ranking_sent(self, chat_id: int, week_start: datetime) -> None:
        key = week_start.astimezone(self.tz).strftime("%Y-%m-%d")
        self.conn.execute(
            """
            INSERT OR IGNORE INTO ranking_sent (chat_id, week_start, sent_at)
            VALUES (?, ?, ?)
            """,
            (chat_id, key, self.now().isoformat()),
        )
        self.conn.commit()

    def get_setting(self, chat_id: int, key: str) -> Optional[str]:
        row = self.conn.execute(
            "SELECT value FROM bot_settings WHERE chat_id = ? AND key = ?",
            (chat_id, key),
        ).fetchone()
        return row["value"] if row else None

    def set_setting(self, chat_id: int, key: str, value: str) -> None:
        self.conn.execute(
            """
            INSERT INTO bot_settings (chat_id, key, value)
            VALUES (?, ?, ?)
            ON CONFLICT(chat_id, key) DO UPDATE SET value = excluded.value
            """,
            (chat_id, key, value),
        )
        self.conn.commit()

    def delete_setting(self, chat_id: int, key: str) -> None:
        self.conn.execute(
            "DELETE FROM bot_settings WHERE chat_id = ? AND key = ?",
            (chat_id, key),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


def daily_milestones(count: int, first: int = 500) -> list[int]:
    reached = []
    milestone = first
    while milestone <= count:
        reached.append(milestone)
        milestone *= 2
    return reached


def display_name(row: sqlite3.Row | dict) -> str:
    first = (row["first_name"] or "").strip()
    last = (row["last_name"] or "").strip()
    full = " ".join(part for part in (first, last) if part)
    if full:
        return full
    if row["username"]:
        return f"@{row['username']}"
    return f"utente {row['user_id']}"


def parse_birthday(text: str) -> str:
    """Restituisce MM-DD se manca l'anno, altrimenti YYYY-MM-DD."""
    raw = text.strip().replace(".", "/").replace("-", "/")
    parts = [p for p in raw.split("/") if p]
    if len(parts) not in (2, 3):
        raise ValueError("Usa il formato GG/MM oppure GG/MM/AAAA.")

    try:
        day = int(parts[0])
        month = int(parts[1])
        year = int(parts[2]) if len(parts) == 3 else 2000
    except ValueError as exc:
        raise ValueError("Giorno, mese e anno devono essere numeri.") from exc

    if len(parts) == 3 and (year < 1900 or year > datetime.now().year):
        raise ValueError("Anno non valido.")

    try:
        parsed = datetime(year, month, day)
    except ValueError as exc:
        raise ValueError("Data inesistente.") from exc

    if len(parts) == 3 and parsed.date() > datetime.now().date():
        raise ValueError("La data di nascita non può essere nel futuro.")

    if len(parts) == 2:
        return parsed.strftime("%m-%d")
    return parsed.strftime("%Y-%m-%d")


def format_birthday(stored: str) -> str:
    parts = stored.split("-")
    if len(parts) == 2:
        month, day = parts
        return f"{day}/{month}"
    year, month, day = parts
    return f"{day}/{month}/{year}"


def chunked(items: Iterable, size: int) -> Iterable[list]:
    batch: list = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch
