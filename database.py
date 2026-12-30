from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row


class Database:
    def __init__(self, dsn: str, timezone: str = "Europe/Rome") -> None:
        if not dsn or not dsn.strip():
            raise ValueError("DATABASE_URL / DSN mancante per PostgreSQL.")
        self.dsn = dsn.strip()
        self.tz = ZoneInfo(timezone)
        self.conn = psycopg.connect(
            self.dsn,
            row_factory=dict_row,
            autocommit=False,
            prepare_threshold=None,
        )
        self._init_schema()

    def init(self) -> None:
        self._init_schema()

    def _ensure_conn(self) -> None:
        if self.conn.closed:
            self.conn = psycopg.connect(
                self.dsn,
                row_factory=dict_row,
                autocommit=False,
                prepare_threshold=None,
            )

    def _execute(self, sql: str, params: tuple = ()):
        self._ensure_conn()
        try:
            cur = self.conn.execute(sql, params)
            return cur
        except psycopg.OperationalError:
            self.conn.rollback()
            self.conn = psycopg.connect(
                self.dsn,
                row_factory=dict_row,
                autocommit=False,
                prepare_threshold=None,
            )
            return self.conn.execute(sql, params)

    def _init_schema(self) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS chats (
                chat_id BIGINT PRIMARY KEY,
                title TEXT,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS members (
                chat_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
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
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS messages (
                id BIGSERIAL PRIMARY KEY,
                chat_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                sent_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS birthday_sent (
                chat_id BIGINT NOT NULL,
                user_id BIGINT NOT NULL,
                year INTEGER NOT NULL,
                PRIMARY KEY (chat_id, user_id, year)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ranking_sent (
                chat_id BIGINT NOT NULL,
                week_start TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, week_start)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS daily_ranking_sent (
                chat_id BIGINT NOT NULL,
                day TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, day)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS milestone_sent (
                chat_id BIGINT NOT NULL,
                day TEXT NOT NULL,
                milestone INTEGER NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, day, milestone)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS admin_inbox (
                user_id BIGINT PRIMARY KEY,
                started_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS inactive_report_sent (
                chat_id BIGINT NOT NULL,
                week_start TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, week_start)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS inactivity_digest_sent (
                chat_id BIGINT NOT NULL,
                day TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, day)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS bot_settings (
                chat_id BIGINT NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                PRIMARY KEY (chat_id, key)
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_messages_chat_time
            ON messages (chat_id, sent_at)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_members_gender
            ON members (chat_id, gender, active)
            """,
        ]
        for sql in statements:
            self._execute(sql)
        self.conn.commit()
        self._migrate()
        self._backfill_activity()

    def _migrate(self) -> None:
        alter_statements = [
            "ALTER TABLE members ADD COLUMN IF NOT EXISTS first_seen TEXT",
            "ALTER TABLE members ADD COLUMN IF NOT EXISTS last_message_at TEXT",
            "ALTER TABLE members ADD COLUMN IF NOT EXISTS inactivity_notified INTEGER NOT NULL DEFAULT 0",
        ]
        for sql in alter_statements:
            self._execute(sql)
        self.conn.commit()

    def _backfill_activity(self) -> None:
        self._execute(
            """
            UPDATE members
            SET first_seen = COALESCE(first_seen, last_seen)
            WHERE first_seen IS NULL
            """
        )
        self._execute(
            """
            UPDATE members m
            SET last_message_at = sub.max_sent_at
            FROM (
                SELECT chat_id, user_id, MAX(sent_at) AS max_sent_at
                FROM messages
                GROUP BY chat_id, user_id
            ) sub
            WHERE m.chat_id = sub.chat_id
              AND m.user_id = sub.user_id
              AND m.last_message_at IS NULL
            """
        )
        self.conn.commit()

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def upsert_chat(self, chat_id: int, title: Optional[str]) -> None:
        self._execute(
            """
            INSERT INTO chats (chat_id, title, updated_at)
            VALUES (%s, %s, %s)
            ON CONFLICT(chat_id) DO UPDATE SET
                title = EXCLUDED.title,
                updated_at = EXCLUDED.updated_at
            """,
            (chat_id, title, self.now().isoformat()),
        )
        self.conn.commit()

    def list_chats(self) -> list[int]:
        rows = self._execute("SELECT chat_id FROM chats").fetchall()
        return [int(row["chat_id"]) for row in rows]

    def get_chat(self, chat_id: int) -> Optional[dict]:
        return self._execute(
            "SELECT chat_id, title FROM chats WHERE chat_id = %s",
            (chat_id,),
        ).fetchone()

    def register_admin_inbox(self, user_id: int) -> None:
        self._execute(
            """
            INSERT INTO admin_inbox (user_id, started_at)
            VALUES (%s, %s)
            ON CONFLICT(user_id) DO UPDATE SET started_at = EXCLUDED.started_at
            """,
            (user_id, self.now().isoformat()),
        )
        self.conn.commit()

    def list_admin_inbox(self) -> list[int]:
        rows = self._execute("SELECT user_id FROM admin_inbox").fetchall()
        return [int(row["user_id"]) for row in rows]

    def admin_has_inbox(self, user_id: int) -> bool:
        row = self._execute(
            "SELECT 1 FROM admin_inbox WHERE user_id = %s",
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
        now_iso = self.now().isoformat()
        self._execute(
            """
            INSERT INTO members (
                chat_id, user_id, username, first_name, last_name,
                is_bot, active, last_seen, first_seen
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET
                username = EXCLUDED.username,
                first_name = EXCLUDED.first_name,
                last_name = EXCLUDED.last_name,
                is_bot = EXCLUDED.is_bot,
                active = EXCLUDED.active,
                last_seen = EXCLUDED.last_seen,
                first_seen = COALESCE(members.first_seen, EXCLUDED.first_seen)
            """,
            (
                chat_id,
                user_id,
                username,
                first_name,
                last_name,
                1 if is_bot else 0,
                1 if active else 0,
                now_iso,
                now_iso,
            ),
        )
        self.conn.commit()

    def set_member_active(self, chat_id: int, user_id: int, active: bool) -> None:
        self._execute(
            """
            UPDATE members
            SET active = %s, last_seen = %s
            WHERE chat_id = %s AND user_id = %s
            """,
            (1 if active else 0, self.now().isoformat(), chat_id, user_id),
        )
        self.conn.commit()

    def get_member(self, chat_id: int, user_id: int) -> Optional[dict]:
        return self._execute(
            "SELECT * FROM members WHERE chat_id = %s AND user_id = %s",
            (chat_id, user_id),
        ).fetchone()

    def find_member_by_username(
        self, chat_id: int, username: str, include_inactive: bool = False
    ) -> Optional[dict]:
        clean = username.lstrip("@").lower()
        if include_inactive:
            return self._execute(
                """
                SELECT * FROM members
                WHERE chat_id = %s AND lower(username) = %s
                """,
                (chat_id, clean),
            ).fetchone()
        return self._execute(
            """
            SELECT * FROM members
            WHERE chat_id = %s AND lower(username) = %s AND active = 1
            """,
            (chat_id, clean),
        ).fetchone()

    def list_active_members(self, chat_id: int) -> list[dict]:
        return self._execute(
            """
            SELECT * FROM members
            WHERE chat_id = %s AND active = 1 AND is_bot = 0
            ORDER BY lower(COALESCE(first_name, username, ''))
            """,
            (chat_id,),
        ).fetchall()

    def list_by_gender(self, chat_id: int, gender: str) -> list[dict]:
        return self._execute(
            """
            SELECT * FROM members
            WHERE chat_id = %s AND active = 1 AND is_bot = 0 AND gender = %s
            ORDER BY lower(COALESCE(first_name, username, ''))
            """,
            (chat_id, gender),
        ).fetchall()

    def set_gender(self, chat_id: int, user_id: int, gender: Optional[str]) -> None:
        self._execute(
            "UPDATE members SET gender = %s WHERE chat_id = %s AND user_id = %s",
            (gender, chat_id, user_id),
        )
        self.conn.commit()

    def set_birthday(self, chat_id: int, user_id: int, birthday: Optional[str]) -> None:
        self._execute(
            "UPDATE members SET birthday = %s WHERE chat_id = %s AND user_id = %s",
            (birthday, chat_id, user_id),
        )
        self.conn.commit()

    def list_birthdays(self, chat_id: int) -> list[dict]:
        return self._execute(
            """
            SELECT * FROM members
            WHERE chat_id = %s AND active = 1 AND is_bot = 0
              AND birthday IS NOT NULL
            ORDER BY RIGHT(birthday, 5), lower(COALESCE(first_name, ''))
            """,
            (chat_id,),
        ).fetchall()

    def birthdays_on(self, chat_id: int, month_day: str) -> list[dict]:
        return self._execute(
            """
            SELECT * FROM members
            WHERE chat_id = %s AND active = 1 AND is_bot = 0
              AND birthday IS NOT NULL
              AND RIGHT(birthday, 5) = %s
            """,
            (chat_id, month_day),
        ).fetchall()

    def birthday_already_sent(self, chat_id: int, user_id: int, year: int) -> bool:
        row = self._execute(
            """
            SELECT 1 FROM birthday_sent
            WHERE chat_id = %s AND user_id = %s AND year = %s
            """,
            (chat_id, user_id, year),
        ).fetchone()
        return row is not None

    def mark_birthday_sent(self, chat_id: int, user_id: int, year: int) -> None:
        self._execute(
            """
            INSERT INTO birthday_sent (chat_id, user_id, year)
            VALUES (%s, %s, %s)
            ON CONFLICT(chat_id, user_id, year) DO NOTHING
            """,
            (chat_id, user_id, year),
        )
        self.conn.commit()

    def add_message(
        self, chat_id: int, user_id: int, sent_at: Optional[datetime] = None
    ) -> None:
        when = sent_at or self.now()
        if when.tzinfo is None:
            when = when.replace(tzinfo=self.tz)
        stored = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        self._execute(
            "INSERT INTO messages (chat_id, user_id, sent_at) VALUES (%s, %s, %s)",
            (chat_id, user_id, stored),
        )
        self._execute(
            """
            UPDATE members
            SET last_message_at = %s, inactivity_notified = 0, last_seen = %s
            WHERE chat_id = %s AND user_id = %s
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
    ) -> list[dict]:
        start_utc = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        end_utc = end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        return self._execute(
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
            WHERE m.chat_id = %s
              AND m.sent_at >= %s
              AND m.sent_at < %s
            GROUP BY m.user_id, mem.username, mem.first_name, mem.last_name, mem.last_message_at
            ORDER BY total DESC, lower(COALESCE(mem.first_name, mem.username, ''))
            LIMIT %s
            """,
            (chat_id, start_utc, end_utc, limit),
        ).fetchall()

    def weekly_ranking(
        self,
        chat_id: int,
        limit: int = 10,
        when: Optional[datetime] = None,
    ) -> list[dict]:
        start, end = self.week_bounds(when)
        return self.ranking_between(chat_id, start, end, limit)

    def top_weekly_authors(
        self,
        chat_id: int,
        limit: int = 10,
        when: Optional[datetime] = None,
    ) -> list[dict]:
        rows = self.weekly_ranking(chat_id, limit=limit, when=when)
        return [
            {
                **row,
                "count": int(row["total"]),
            }
            for row in rows
        ]

    def daily_ranking(
        self,
        chat_id: int,
        limit: int = 10,
        when: Optional[datetime] = None,
    ) -> list[dict]:
        start, end = self.day_bounds(when)
        return self.ranking_between(chat_id, start, end, limit)

    def top_daily_authors(
        self,
        chat_id: int,
        limit: int = 10,
        when: Optional[datetime] = None,
    ) -> list[dict]:
        rows = self.daily_ranking(chat_id, limit=limit, when=when)
        return [
            {
                **row,
                "count": int(row["total"]),
            }
            for row in rows
        ]

    def user_message_count(self, chat_id: int, user_id: int) -> int:
        row = self._execute(
            """
            SELECT COUNT(*) AS total
            FROM messages
            WHERE chat_id = %s AND user_id = %s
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
        row = self._execute(
            """
            SELECT COUNT(*) AS total
            FROM messages
            WHERE chat_id = %s AND sent_at >= %s AND sent_at < %s
            """,
            (chat_id, start_utc, end_utc),
        ).fetchone()
        return int(row["total"] if row else 0)

    def announced_milestones(
        self, chat_id: int, when: Optional[datetime] = None
    ) -> list[int]:
        day = (when or self.now()).astimezone(self.tz).strftime("%Y-%m-%d")
        rows = self._execute(
            """
            SELECT milestone
            FROM milestone_sent
            WHERE chat_id = %s AND day = %s
            """,
            (chat_id, day),
        ).fetchall()
        return [int(row["milestone"]) for row in rows]

    def mark_milestone_announced(
        self, chat_id: int, milestone: int, when: Optional[datetime] = None
    ) -> None:
        day = (when or self.now()).astimezone(self.tz).strftime("%Y-%m-%d")
        self.mark_milestone_sent(chat_id, day, milestone)

    def ranking_already_sent(self, chat_id: int, week_start: datetime) -> bool:
        key = week_start.astimezone(self.tz).strftime("%Y-%m-%d")
        row = self._execute(
            """
            SELECT 1 FROM ranking_sent
            WHERE chat_id = %s AND week_start = %s
            """,
            (chat_id, key),
        ).fetchone()
        return row is not None

    def mark_member_left(self, chat_id: int, user_id: int) -> Optional[dict]:
        member = self.get_member(chat_id, user_id)
        self._execute(
            """
            UPDATE members
            SET active = 0, gender = NULL, last_seen = %s
            WHERE chat_id = %s AND user_id = %s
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
        self,
        chat_id: int,
        days: int = 7,
        only_unnotified: bool = False,
        since: Optional[datetime] = None,
    ) -> list[dict]:
        cutoff = since.astimezone(self.tz) if since else (self.now() - timedelta(days=days))
        sql = """
            SELECT * FROM members
            WHERE chat_id = %s AND active = 1 AND is_bot = 0
        """
        if only_unnotified:
            sql += " AND inactivity_notified = 0"
        sql += " ORDER BY lower(COALESCE(first_name, username, ''))"
        rows = self._execute(sql, (chat_id,)).fetchall()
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
            self._execute(
                """
                UPDATE members
                SET inactivity_notified = 1
                WHERE chat_id = %s AND user_id = %s
                """,
                (chat_id, user_id),
            )
        self.conn.commit()

    def inactivity_digest_already_sent(self, chat_id: int, day: str) -> bool:
        row = self._execute(
            """
            SELECT 1 FROM inactivity_digest_sent
            WHERE chat_id = %s AND day = %s
            """,
            (chat_id, day),
        ).fetchone()
        return row is not None

    def mark_inactivity_digest_sent(self, chat_id: int, day: str) -> None:
        self._execute(
            """
            INSERT INTO inactivity_digest_sent (chat_id, day, sent_at)
            VALUES (%s, %s, %s)
            ON CONFLICT(chat_id, day) DO NOTHING
            """,
            (chat_id, day, self.now().isoformat()),
        )
        self.conn.commit()

    def daily_ranking_already_sent(self, chat_id: int, day: str) -> bool:
        row = self._execute(
            """
            SELECT 1 FROM daily_ranking_sent
            WHERE chat_id = %s AND day = %s
            """,
            (chat_id, day),
        ).fetchone()
        return row is not None

    def mark_daily_ranking_sent(self, chat_id: int, day: str) -> None:
        self._execute(
            """
            INSERT INTO daily_ranking_sent (chat_id, day, sent_at)
            VALUES (%s, %s, %s)
            ON CONFLICT(chat_id, day) DO NOTHING
            """,
            (chat_id, day, self.now().isoformat()),
        )
        self.conn.commit()

    def milestone_already_sent(self, chat_id: int, day: str, milestone: int) -> bool:
        row = self._execute(
            """
            SELECT 1 FROM milestone_sent
            WHERE chat_id = %s AND day = %s AND milestone = %s
            """,
            (chat_id, day, milestone),
        ).fetchone()
        return row is not None

    def mark_milestone_sent(self, chat_id: int, day: str, milestone: int) -> None:
        self._execute(
            """
            INSERT INTO milestone_sent (chat_id, day, milestone, sent_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT(chat_id, day, milestone) DO NOTHING
            """,
            (chat_id, day, milestone, self.now().isoformat()),
        )
        self.conn.commit()

    def inactive_report_already_sent(self, chat_id: int, week_start: datetime) -> bool:
        key = week_start.astimezone(self.tz).strftime("%Y-%m-%d")
        row = self._execute(
            """
            SELECT 1 FROM inactive_report_sent
            WHERE chat_id = %s AND week_start = %s
            """,
            (chat_id, key),
        ).fetchone()
        return row is not None

    def mark_inactive_report_sent(self, chat_id: int, week_start: datetime) -> None:
        key = week_start.astimezone(self.tz).strftime("%Y-%m-%d")
        self._execute(
            """
            INSERT INTO inactive_report_sent (chat_id, week_start, sent_at)
            VALUES (%s, %s, %s)
            ON CONFLICT(chat_id, week_start) DO NOTHING
            """,
            (chat_id, key, self.now().isoformat()),
        )
        self.conn.commit()

    def mark_ranking_sent(self, chat_id: int, week_start: datetime) -> None:
        key = week_start.astimezone(self.tz).strftime("%Y-%m-%d")
        self._execute(
            """
            INSERT INTO ranking_sent (chat_id, week_start, sent_at)
            VALUES (%s, %s, %s)
            ON CONFLICT(chat_id, week_start) DO NOTHING
            """,
            (chat_id, key, self.now().isoformat()),
        )
        self.conn.commit()

    def get_setting(self, chat_id: int, key: str) -> Optional[str]:
        row = self._execute(
            "SELECT value FROM bot_settings WHERE chat_id = %s AND key = %s",
            (chat_id, key),
        ).fetchone()
        return row["value"] if row else None

    def set_setting(self, chat_id: int, key: str, value: str) -> None:
        self._execute(
            """
            INSERT INTO bot_settings (chat_id, key, value)
            VALUES (%s, %s, %s)
            ON CONFLICT(chat_id, key) DO UPDATE SET value = EXCLUDED.value
            """,
            (chat_id, key, value),
        )
        self.conn.commit()

    def delete_setting(self, chat_id: int, key: str) -> None:
        self._execute(
            "DELETE FROM bot_settings WHERE chat_id = %s AND key = %s",
            (chat_id, key),
        )
        self.conn.commit()

    def close(self) -> None:
        if not self.conn.closed:
            self.conn.close()


def daily_milestones(count: int, first: int = 500) -> list[int]:
    reached = []
    milestone = first
    while milestone <= count:
        reached.append(milestone)
        milestone *= 2
    return reached


def display_name(row: dict) -> str:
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
