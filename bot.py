import asyncio
import calendar
import html
import logging
import os
import re
import threading
from datetime import time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, User
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from database import (
    Database,
    chunked,
    daily_milestones,
    display_name,
    format_birthday,
    parse_birthday,
)
from gifs import gif_for_gender, load_birthday_gifs
from messages import (
    DEFAULT_MESSAGES,
    MEDIA_SETTING_KEYS,
    SETTING_LABELS,
    format_template_html,
    milestone_key,
    render_message,
)

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("universo-bot")

DEFAULT_MAIN_CHAT_ID = -1003814093156
DEFAULT_STAFF_CHAT_ID = -1004202657158
DEFAULT_TEST_CHAT_ID = -1003908731832


def parse_chat_ids(raw: str) -> set[int]:
    result: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            result.add(int(token))
        except ValueError:
            logger.warning("Chat ID non valido ignorato in ALLOWED_CHAT_IDS: %s", token)
    return result


def parse_optional_chat_id(raw: str, default: Optional[int]) -> Optional[int]:
    cleaned = (raw or "").strip()
    if not cleaned:
        return default
    try:
        return int(cleaned)
    except ValueError:
        logger.warning("ADMIN_LOG_CHAT_ID non valido (%s), uso default %s", cleaned, default)
        return default


TIMEZONE = os.getenv("TIMEZONE", "Europe/Rome")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
BIRTHDAY_HOUR = int(os.getenv("BIRTHDAY_HOUR", "9"))
BIRTHDAY_MINUTE = int(os.getenv("BIRTHDAY_MINUTE", "0"))
RANKING_HOUR = int(os.getenv("RANKING_HOUR", "21"))
RANKING_MINUTE = int(os.getenv("RANKING_MINUTE", "0"))
DAILY_RANKING_HOUR = int(os.getenv("DAILY_RANKING_HOUR", "0"))
DAILY_RANKING_MINUTE = int(os.getenv("DAILY_RANKING_MINUTE", "0"))
INACTIVE_DAYS = int(os.getenv("INACTIVE_DAYS", "7"))
MILESTONE_FIRST = int(os.getenv("MILESTONE_FIRST", "500"))
MENTION_BATCH = 20
ALL_COOLDOWN_SECONDS = 20

ADMIN_LOG_CHAT_ID: Optional[int] = parse_optional_chat_id(
    os.getenv("ADMIN_LOG_CHAT_ID", ""),
    default=DEFAULT_STAFF_CHAT_ID,
)

raw_allowed_chats = os.getenv("ALLOWED_CHAT_IDS", "").strip()
ALLOWED_CHAT_IDS: set[int] = (
    parse_chat_ids(raw_allowed_chats)
    if raw_allowed_chats
    else {DEFAULT_MAIN_CHAT_ID, DEFAULT_STAFF_CHAT_ID, DEFAULT_TEST_CHAT_ID}
)
if ADMIN_LOG_CHAT_ID is not None:
    ALLOWED_CHAT_IDS.add(ADMIN_LOG_CHAT_ID)

MONTH_NAMES = {
    1: "Gen",
    2: "Feb",
    3: "Mar",
    4: "Apr",
    5: "Mag",
    6: "Giu",
    7: "Lug",
    8: "Ago",
    9: "Set",
    10: "Ott",
    11: "Nov",
    12: "Dic",
}

ALL_RE = re.compile(r"(?<!\w)@(?:all|tutti)\b", re.IGNORECASE)
UNIVERSO_M_RE = re.compile(r"(?<!\w)@universo_m\b", re.IGNORECASE)
UNIVERSO_F_RE = re.compile(r"(?<!\w)@universo_f\b", re.IGNORECASE)

HELP_TEXT = """\
<b>Bot del gruppo</b>
I comandi di gestione si possono usare solo dagli admin.
<code>/universo</code> e <code>/compleanno</code> li può usare ogni utente per sé.

<b>Profilo utente</b>
- /universo — scegli Uomo/Donna e poi giorno e mese di nascita con i pulsanti

<b>Richiami</b>
- <code>@all</code> oppure /all — richiama tutti
- <code>@Universo_M</code> oppure /universo_M — richiama la lista maschi
- <code>@Universo_F</code> oppure /universo_F — richiama la lista femmine

<b>Liste</b>
- /aggiungi_M — inserisce una persona in Universo_M
- /aggiungi_F — inserisce una persona in Universo_F
  Rispondi al messaggio, oppure scrivi /aggiungi_M @username
- /rimuovi — toglie una persona dalla lista in cui si trova
- /rimuovi_M — toglie una persona da Universo_M
- /rimuovi_F — toglie una persona da Universo_F
- /liste — mostra Universo_M e Universo_F

<b>Compleanni</b>
- /compleanno 15/03 — ogni utente salva il proprio compleanno
- /compleanno GG/MM/AAAA — salva anche l'anno
- /compleanno — mostra il proprio compleanno
- /compleanno rimuovi — cancella il proprio compleanno
- /compleanni — elenco dei compleanni del gruppo
- /test_compleanno — prova l'invio degli auguri (solo admin)
- /setting_universeallbot — cambia i messaggi e le GIF di compleanno

<b>Classifiche automatiche</b>
- Ogni giorno alle 00:00: chi ha scritto di più nella giornata appena conclusa
- Ogni domenica alle 21:00 nel gruppo: i 10 più attivi della settimana
- Ogni domenica alle 21:00 sul gruppo staff: gli utenti inattivi da 7 giorni o più
- Quando il gruppo arriva a 500, 1000, 2000 messaggi e così via nella giornata

Per ricevere gli inattivi in privato, ogni admin deve aprire la chat del bot e premere Avvia / scrivere /start.
"""

PRIVATE_START_TEXT = """\
<b>Ciao! Sono il bot del gruppo.</b>

Se sei admin, da qui riceverai in privato l'elenco degli utenti inattivi.
Nel gruppo, <code>/universo</code> e <code>/compleanno</code> li può usare ogni utente. Gli altri comandi sono solo per gli admin.
"""


def db_of(context: ContextTypes.DEFAULT_TYPE) -> Database:
    return context.application.bot_data["db"]


def gifs_of(context: ContextTypes.DEFAULT_TYPE) -> dict[str, Optional[Path]]:
    return context.application.bot_data["gifs"]


def mention_html(user_id: int, name: str) -> str:
    return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'


def is_group(update: Update) -> bool:
    chat = update.effective_chat
    return bool(chat and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP))


def is_allowed_chat(chat_id: Optional[int]) -> bool:
    if chat_id is None:
        return False
    if not ALLOWED_CHAT_IDS:
        return True
    return chat_id in ALLOWED_CHAT_IDS


def is_staff_chat(chat_id: Optional[int]) -> bool:
    return ADMIN_LOG_CHAT_ID is not None and chat_id == ADMIN_LOG_CHAT_ID


def is_public_broadcast_chat(chat_id: int) -> bool:
    return is_allowed_chat(chat_id) and not is_staff_chat(chat_id)


def broadcast_chat_ids(db: Database) -> list[int]:
    ids = set(db.list_chats())
    for cid in ALLOWED_CHAT_IDS:
        if is_public_broadcast_chat(cid):
            ids.add(cid)
    return [cid for cid in ids if is_public_broadcast_chat(cid)]


async def ensure_allowed_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    if not chat or not is_group(update):
        return False
    if is_allowed_chat(chat.id):
        return True
    logger.warning("Bloccato accesso da gruppo non autorizzato %s (%s)", chat.title, chat.id)
    try:
        await context.bot.leave_chat(chat.id)
    except Exception:
        logger.info("Impossibile eseguire leave_chat su %s", chat.id)
    return False


async def require_group(
    update: Update, context: Optional[ContextTypes.DEFAULT_TYPE] = None
) -> bool:
    if not is_group(update):
        if update.effective_message:
            await update.effective_message.reply_text(
                "Questo comando funziona solo nel gruppo."
            )
        return False
    if context is not None:
        return await ensure_allowed_group(update, context)
    return is_allowed_chat(update.effective_chat.id if update.effective_chat else None)


async def is_group_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    message = update.effective_message
    if chat is None or not is_group(update) or not is_allowed_chat(chat.id):
        return False
    if message and message.sender_chat and message.sender_chat.id == chat.id:
        return True
    if user is None:
        return False
    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
    except Exception:
        logger.exception("Controllo admin fallito per %s nel gruppo %s", user.id, chat.id)
        return False
    return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)


async def require_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not await ensure_allowed_group(update, context):
        return False
    return await is_group_admin(update, context)


def remember_user(db: Database, chat_id: int, user: Optional[User], active: bool = True) -> None:
    if user is None or not is_allowed_chat(chat_id):
        return
    db.upsert_member(
        chat_id=chat_id,
        user_id=user.id,
        username=user.username,
        first_name=user.first_name,
        last_name=user.last_name,
        is_bot=user.is_bot,
        active=active,
    )


def universo_gender_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Uomo", callback_data=f"uni:g:{user_id}:M"),
                InlineKeyboardButton("Donna", callback_data=f"uni:g:{user_id}:F"),
            ],
            [
                InlineKeyboardButton("Annulla", callback_data=f"uni:x:{user_id}"),
            ],
        ]
    )


def universo_day_keyboard(user_id: int) -> InlineKeyboardMarkup:
    rows = []
    for start in range(1, 32, 7):
        row = [
            InlineKeyboardButton(f"{d:02d}", callback_data=f"uni:d:{user_id}:{d}")
            for d in range(start, min(start + 7, 32))
        ]
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton("Salta compleanno", callback_data=f"uni:s:{user_id}"),
            InlineKeyboardButton("Annulla", callback_data=f"uni:x:{user_id}"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def universo_month_keyboard(user_id: int, day: int) -> InlineKeyboardMarkup:
    rows = []
    for start in (1, 5, 9):
        row = [
            InlineKeyboardButton(
                MONTH_NAMES[m], callback_data=f"uni:m:{user_id}:{day}:{m}"
            )
            for m in range(start, start + 4)
        ]
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton("Cambia giorno", callback_data=f"uni:b:{user_id}"),
            InlineKeyboardButton("Salta", callback_data=f"uni:s:{user_id}"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def max_day_for_month(month: int) -> int:
    return calendar.monthrange(2024, month)[1]


async def cmd_universo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group(update, context):
        return
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None or chat is None or user.is_bot:
        return
    if is_staff_chat(chat.id):
        return

    db = db_of(context)
    db.upsert_chat(chat.id, chat.title)
    remember_user(db, chat.id, user, active=True)

    await message.reply_html(
        f"Ciao {mention_html(user.id, user.full_name or str(user.id))}! "
        "Questo comando serve per alimentare il database del gruppo:\n"
        "1. Ti inserisce nella lista <b>Universo_M</b> o <b>Universo_F</b> "
        "(per i richiami mirati e i messaggi dedicati).\n"
        "2. Subito dopo ti chiederà <b>giorno e mese</b> del tuo compleanno "
        "(senza anno) per farti gli auguri automatici con GIF.\n\n"
        "Inizia scegliendo <b>Uomo</b> o <b>Donna</b>:",
        reply_markup=universo_gender_keyboard(user.id),
    )


async def on_universo_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    chat = update.effective_chat
    if query is None or user is None or chat is None or query.message is None:
        return
    if is_group(update) and not await ensure_allowed_group(update, context):
        await query.answer("Gruppo non autorizzato.", show_alert=True)
        return

    parts = (query.data or "").split(":")
    if len(parts) < 3 or parts[0] != "uni":
        await query.answer()
        return

    action = parts[1]
    try:
        owner_id = int(parts[2])
    except ValueError:
        await query.answer()
        return

    if user.id != owner_id:
        await query.answer("Questo menu è solo per chi ha inviato /universo.", show_alert=True)
        return

    db = db_of(context)
    db.upsert_chat(chat.id, chat.title)
    remember_user(db, chat.id, user, active=True)
    name = user.full_name or user.username or str(user.id)

    if action == "x":
        await query.answer("Operazione annullata.")
        await query.message.edit_text("Operazione annullata.")
        return

    if action == "s":
        await query.answer("Compleanno saltato.")
        member = db.get_member(chat.id, user.id)
        gender = member["gender"] if member else None
        lista_label = "Universo_M" if gender == "M" else "Universo_F" if gender == "F" else "nessuna lista"
        await query.message.edit_text(
            f"Perfetto {mention_html(user.id, name)}: sei registrato in <b>{lista_label}</b>.\n"
            "Compleanno non salvato (potrai aggiungerlo in qualsiasi momento con /universo o /compleanno).",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "g" and len(parts) == 4:
        gender = parts[3]
        if gender not in ("M", "F"):
            await query.answer()
            return
        db.set_gender(chat.id, user.id, gender)
        label = "Universo_M" if gender == "M" else "Universo_F"
        await query.answer(f"Salvato in {label}")
        await query.message.edit_text(
            f"{mention_html(user.id, name)} inserito in <b>{label}</b>.\n"
            "Ora passiamo ai compleanni: scegli prima il <b>giorno</b> di nascita "
            "(l'anno non serve). Servirà per inviarti gli auguri automatici nel gruppo.",
            parse_mode=ParseMode.HTML,
            reply_markup=universo_day_keyboard(user.id),
        )
        return

    if action == "b":
        await query.answer()
        await query.message.edit_text(
            f"{mention_html(user.id, name)}, scegli il <b>giorno</b> del tuo compleanno "
            "(senza anno):",
            parse_mode=ParseMode.HTML,
            reply_markup=universo_day_keyboard(user.id),
        )
        return

    if action == "d" and len(parts) == 4:
        try:
            day = int(parts[3])
        except ValueError:
            await query.answer()
            return
        if not 1 <= day <= 31:
            await query.answer()
            return
        await query.answer(f"Giorno {day:02d}")
        await query.message.edit_text(
            f"{mention_html(user.id, name)}, giorno selezionato: <b>{day:02d}</b>.\n"
            "Ora scegli il <b>mese</b> per completare il salvataggio del compleanno:",
            parse_mode=ParseMode.HTML,
            reply_markup=universo_month_keyboard(user.id, day),
        )
        return

    if action == "m" and len(parts) == 5:
        try:
            day = int(parts[3])
            month = int(parts[4])
        except ValueError:
            await query.answer()
            return
        if not (1 <= month <= 12 and 1 <= day <= 31):
            await query.answer()
            return
        max_day = max_day_for_month(month)
        if day > max_day:
            await query.answer(
                f"{MONTH_NAMES[month]} ha solo {max_day} giorni. Scegli un altro mese o cambia giorno.",
                show_alert=True,
            )
            return
        stored = f"{month:02d}-{day:02d}"
        db.set_birthday(chat.id, user.id, stored)
        member = db.get_member(chat.id, user.id)
        gender = member["gender"] if member else None
        lista_label = "Universo_M" if gender == "M" else "Universo_F" if gender == "F" else "nessuna lista"
        await query.answer("Compleanno salvato!")
        await query.message.edit_text(
            f"Fatto {mention_html(user.id, name)}! Database aggiornato:\n"
            f"• Lista: <b>{lista_label}</b>\n"
            f"• Compleanno: <b>{day:02d}/{month:02d}</b>",
            parse_mode=ParseMode.HTML,
        )
        return

    await query.answer()


async def handle_member_left(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user: Optional[User]
) -> None:
    if user is None or not is_allowed_chat(chat_id):
        return
    remember_user(db_of(context), chat_id, user, active=False)


async def announce_daily_milestones(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int
) -> None:
    if not is_public_broadcast_chat(chat_id):
        return
    db = db_of(context)
    count = db.daily_message_count(chat_id)
    announced = set(db.announced_milestones(chat_id))
    for target in daily_milestones(count, first=MILESTONE_FIRST):
        if target in announced:
            continue
        key = milestone_key(target)
        template = message_for(db, chat_id, key)
        text = render_message(template, {"count": str(target)})
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
            )
            db.mark_milestone_announced(chat_id, target)
            announced.add(target)
        except Exception:
            logger.exception(
                "Errore invio milestone %s nel gruppo %s", target, chat_id
            )


async def track_activity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update) or not update.effective_user or not update.effective_chat:
        return
    if update.effective_user.is_bot:
        return
    if not await ensure_allowed_group(update, context):
        return

    chat = update.effective_chat
    if is_staff_chat(chat.id):
        return

    db = db_of(context)
    db.upsert_chat(chat.id, chat.title)
    remember_user(db, chat.id, update.effective_user, active=True)

    message = update.effective_message
    if message is None:
        return
    if message.new_chat_members or message.left_chat_member:
        return
    db.add_message(chat.id, update.effective_user.id)
    await announce_daily_milestones(context, chat.id)


async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    result = update.my_chat_member
    if result is None:
        return
    chat = result.chat
    if chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    db = db_of(context)
    status = result.new_chat_member.status
    if status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR):
        if not is_allowed_chat(chat.id):
            logger.warning(
                "Bot aggiunto a gruppo non autorizzato %s (%s) -> leave_chat",
                chat.title,
                chat.id,
            )
            try:
                await context.bot.send_message(
                    chat_id=chat.id,
                    text="Questo bot è riservato a una community autorizzata.",
                )
            except Exception:
                pass
            try:
                await context.bot.leave_chat(chat.id)
            except Exception:
                logger.info("Impossibile eseguire leave_chat su %s", chat.id)
            return
        db.upsert_chat(chat.id, chat.title)
        logger.info("Bot attivo nel gruppo %s (%s)", chat.title, chat.id)
    elif status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        logger.info("Bot rimosso dal gruppo %s (%s)", chat.title, chat.id)


async def on_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    result = update.chat_member
    if result is None:
        return
    chat = result.chat
    if not is_allowed_chat(chat.id):
        return
    user = result.new_chat_member.user
    db = db_of(context)
    db.upsert_chat(chat.id, chat.title)
    status = result.new_chat_member.status
    if status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        await handle_member_left(context, chat.id, user)
        return
    active = status in (
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.OWNER,
        ChatMemberStatus.RESTRICTED,
    )
    remember_user(db, chat.id, user, active=active)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if message is None:
        return
    if not is_group(update):
        if user is not None:
            db_of(context).register_admin_inbox(user.id)
        await message.reply_html(PRIVATE_START_TEXT)
        return
    if not await require_admin(update, context):
        return
    await message.reply_html(HELP_TEXT)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_start(update, context)


async def send_mention_batches(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    members: list,
    title: str,
    extra_text: str = "",
) -> None:
    message = update.effective_message
    if message is None:
        return
    if not members:
        await message.reply_text(
            f"{title}: al momento non ho nessuno in elenco. "
            "Il bot registra le persone quando scrivono nel gruppo."
        )
        return

    batches = list(chunked(members, MENTION_BATCH))
    for index, batch in enumerate(batches, start=1):
        mentions = " ".join(
            mention_html(row["user_id"], display_name(row)) for row in batch
        )
        header = title if len(batches) == 1 else f"{title} ({index}/{len(batches)})"
        text = f"<b>{html.escape(header)}</b>\n{mentions}"
        if extra_text and index == 1:
            text += f"\n\n{html.escape(extra_text)}"
        await message.reply_html(text, disable_web_page_preview=True)


def strip_triggers(text: str) -> str:
    cleaned = ALL_RE.sub("", text)
    cleaned = UNIVERSO_M_RE.sub("", cleaned)
    cleaned = UNIVERSO_F_RE.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


async def mention_all(
    update: Update, context: ContextTypes.DEFAULT_TYPE, extra_text: str = ""
) -> None:
    if not await require_admin(update, context) or update.effective_chat is None:
        return
    chat_id = update.effective_chat.id
    cooldown_key = f"all:{chat_id}"
    now = db_of(context).now().timestamp()
    last = context.chat_data.get(cooldown_key, 0)
    if now - last < ALL_COOLDOWN_SECONDS:
        if update.effective_message:
            await update.effective_message.reply_text(
                "Aspetta qualche secondo prima di richiamare di nuovo tutti."
            )
        return
    context.chat_data[cooldown_key] = now
    members = db_of(context).list_active_members(chat_id)
    await send_mention_batches(update, context, members, "Richiamo generale", extra_text)


async def mention_gender(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    gender: str,
    extra_text: str = "",
) -> None:
    if not await require_admin(update, context) or update.effective_chat is None:
        return
    label = "Universo_M" if gender == "M" else "Universo_F"
    members = db_of(context).list_by_gender(update.effective_chat.id, gender)
    await send_mention_batches(update, context, members, label, extra_text)


async def cmd_all(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    extra = " ".join(context.args) if context.args else ""
    await mention_all(update, context, extra)


async def cmd_universo_m(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    extra = " ".join(context.args) if context.args else ""
    await mention_gender(update, context, "M", extra)


async def cmd_universo_f(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    extra = " ".join(context.args) if context.args else ""
    await mention_gender(update, context, "F", extra)


def setting_keyboard() -> InlineKeyboardMarkup:
    rows = []
    items = list(SETTING_LABELS.items())
    for index in range(0, len(items), 2):
        chunk = items[index : index + 2]
        rows.append(
            [
                InlineKeyboardButton(label, callback_data=f"setting:{key}")
                for key, label in chunk
            ]
        )
    rows.append([InlineKeyboardButton("Chiudi", callback_data="setting:close")])
    return InlineKeyboardMarkup(rows)


def setting_wait_key(chat_id: int, user_id: int) -> tuple[int, int]:
    return (chat_id, user_id)


def remember_setting_message(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int, message
) -> None:
    if message is None:
        return
    sessions = context.application.bot_data.setdefault("setting_session", {})
    ids = sessions.setdefault(setting_wait_key(chat_id, user_id), [])
    if message.message_id not in ids:
        ids.append(message.message_id)


async def delete_setting_session(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> None:
    sessions = context.application.bot_data.setdefault("setting_session", {})
    message_ids = sessions.pop(setting_wait_key(chat_id, user_id), [])
    waiting = context.application.bot_data.get("setting_wait", {})
    waiting.pop(setting_wait_key(chat_id, user_id), None)
    for message_id in message_ids:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception:
            logger.info(
                "Non ho potuto cancellare il messaggio %s delle impostazioni nel gruppo %s",
                message_id,
                chat_id,
            )


async def cmd_setting(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context):
        return
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if message is None or chat is None or user is None:
        return
    await delete_setting_session(context, chat.id, user.id)
    sent = await message.reply_html(
        "<b>Scegli il messaggio da cambiare.</b>",
        reply_markup=setting_keyboard(),
    )
    remember_setting_message(context, chat.id, user.id, message)
    remember_setting_message(context, chat.id, user.id, sent)


async def on_setting_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or update.effective_chat is None or update.effective_user is None:
        return
    if not await is_group_admin(update, context):
        await query.answer()
        return
    key = (query.data or "").split(":", 1)[-1]
    chat_id = update.effective_chat.id
    if key == "close":
        await query.answer()
        remember_setting_message(
            context, chat_id, update.effective_user.id, query.message
        )
        await delete_setting_session(context, chat_id, update.effective_user.id)
        return
    if key not in SETTING_LABELS:
        await query.answer()
        return
    context.application.bot_data.setdefault("setting_wait", {})[
        setting_wait_key(chat_id, update.effective_user.id)
    ] = key
    await query.answer()
    if key in MEDIA_SETTING_KEYS:
        prompt = await query.message.reply_html(
            f"Mandami ora la <b>GIF</b>, l'immagine o il video per <b>{SETTING_LABELS[key]}</b>."
        )
        remember_setting_message(context, chat_id, update.effective_user.id, prompt)
        preview = await send_current_birthday_media(context, chat_id, key)
        remember_setting_message(context, chat_id, update.effective_user.id, preview)
        return
    current = format_template_html(message_for(db_of(context), chat_id, key))
    hint = "Puoi usare {tag} per il nome e {lista} per l'elenco. Per il grassetto scrivi &lt;b&gt;testo&lt;/b&gt;."
    prompt = await query.message.reply_html(
        f"<b>Messaggio attuale per {SETTING_LABELS[key]}</b>\n\n{current}\n\n"
        f"Mandami ora il nuovo testo.\n{hint}"
    )
    remember_setting_message(context, chat_id, update.effective_user.id, prompt)


async def maybe_save_setting(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if message is None or chat is None or user is None or not message.text:
        return False
    waiting = context.application.bot_data.get("setting_wait", {})
    key = waiting.get(setting_wait_key(chat.id, user.id))
    if not key:
        return False
    if not await is_group_admin(update, context):
        return False
    remember_setting_message(context, chat.id, user.id, message)
    if key in MEDIA_SETTING_KEYS:
        reply = await message.reply_html(
            f"Per <b>{SETTING_LABELS[key]}</b> mandami una GIF, un'immagine o un video."
        )
        remember_setting_message(context, chat.id, user.id, reply)
        return True
    db_of(context).set_setting(chat.id, key, message.text.strip())
    waiting.pop(setting_wait_key(chat.id, user.id), None)
    reply = await message.reply_html(
        f"<b>Ho aggiornato il messaggio:</b> {SETTING_LABELS[key]}."
    )
    remember_setting_message(context, chat.id, user.id, reply)
    return True


def extract_setting_media(message) -> Optional[tuple[str, str]]:
    if message.animation:
        return "animation", message.animation.file_id
    if message.video:
        return "video", message.video.file_id
    if message.photo:
        return "photo", message.photo[-1].file_id
    document = message.document
    if document is None:
        return None
    mime = (document.mime_type or "").lower()
    name = (document.file_name or "").lower()
    if mime == "image/gif" or name.endswith(".gif"):
        return "animation", document.file_id
    if mime.startswith("video/") or name.endswith(".mp4"):
        return "video", document.file_id
    if mime.startswith("image/") or name.endswith((".jpg", ".jpeg", ".png", ".webp")):
        return "photo", document.file_id
    return None


async def maybe_save_setting_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if message is None or chat is None or user is None:
        return False
    waiting = context.application.bot_data.get("setting_wait", {})
    key = waiting.get(setting_wait_key(chat.id, user.id))
    if not key:
        return False
    if not await is_group_admin(update, context):
        return False
    remember_setting_message(context, chat.id, user.id, message)
    if key not in MEDIA_SETTING_KEYS:
        reply = await message.reply_html("<b>Mandami il nuovo testo del messaggio.</b>")
        remember_setting_message(context, chat.id, user.id, reply)
        return True
    media = extract_setting_media(message)
    if media is None:
        reply = await message.reply_html(
            f"Per <b>{SETTING_LABELS[key]}</b> mandami una GIF, un'immagine o un video."
        )
        remember_setting_message(context, chat.id, user.id, reply)
        return True
    kind, file_id = media
    db_of(context).set_setting(chat.id, key, f"{kind}:{file_id}")
    waiting.pop(setting_wait_key(chat.id, user.id), None)
    reply = await message.reply_html(
        f"<b>Ho aggiornato il media:</b> {SETTING_LABELS[key]}."
    )
    remember_setting_message(context, chat.id, user.id, reply)
    return True


async def handle_group_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update) or not await ensure_allowed_group(update, context):
        return
    await maybe_save_setting_media(update, context)


async def handle_group_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not is_group(update) or message is None or not message.text:
        return
    if not await ensure_allowed_group(update, context):
        return
    if message.text.startswith("/"):
        return
    if await maybe_save_setting(update, context):
        return
    text = message.text
    extra = strip_triggers(text)
    triggered = ALL_RE.search(text) or UNIVERSO_M_RE.search(text) or UNIVERSO_F_RE.search(text)
    if not triggered:
        return
    if not await is_group_admin(update, context):
        return
    if ALL_RE.search(text):
        await mention_all(update, context, extra)
        return
    if UNIVERSO_M_RE.search(text):
        await mention_gender(update, context, "M", extra)
        return
    if UNIVERSO_F_RE.search(text):
        await mention_gender(update, context, "F", extra)


async def resolve_target(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    include_inactive: bool = False,
) -> Optional[User]:
    message = update.effective_message
    chat = update.effective_chat
    if message is None or chat is None:
        return None
    if message.reply_to_message and message.reply_to_message.from_user:
        target = message.reply_to_message.from_user
        if target.is_bot:
            await message.reply_text("Non posso inserire un bot nelle liste.")
            return None
        return target
    if context.args:
        username = context.args[0]
        row = db_of(context).find_member_by_username(
            chat.id, username, include_inactive=include_inactive
        )
        if row is None:
            await message.reply_text(
                f"Non conosco ancora {username}. Quella persona deve scrivere almeno un messaggio nel gruppo."
            )
            return None
        return User(
            id=row["user_id"],
            first_name=row["first_name"] or username.lstrip("@"),
            is_bot=False,
            last_name=row["last_name"],
            username=row["username"],
        )
    return update.effective_user


async def add_to_list(update: Update, context: ContextTypes.DEFAULT_TYPE, gender: str) -> None:
    if not await require_admin(update, context) or update.effective_chat is None:
        return
    message = update.effective_message
    target = await resolve_target(update, context)
    if target is None or message is None:
        return

    db = db_of(context)
    chat_id = update.effective_chat.id
    remember_user(db, chat_id, target, active=True)
    db.set_gender(chat_id, target.id, gender)
    label = "Universo_M" if gender == "M" else "Universo_F"
    name = target.full_name or target.username or str(target.id)
    await message.reply_html(
        f"{mention_html(target.id, name)} è ora nella lista <b>{label}</b>."
    )


async def cmd_aggiungi_m(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await add_to_list(update, context, "M")


async def cmd_aggiungi_f(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await add_to_list(update, context, "F")


async def remove_from_list(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    gender: Optional[str] = None,
) -> None:
    if not await require_admin(update, context) or update.effective_chat is None:
        return
    message = update.effective_message
    target = await resolve_target(update, context, include_inactive=True)
    if target is None or message is None:
        return
    db = db_of(context)
    chat_id = update.effective_chat.id
    member = db.get_member(chat_id, target.id)
    if member is None:
        remember_user(db, chat_id, target, active=True)
        member = db.get_member(chat_id, target.id)
    name = target.full_name or target.username or str(target.id)
    current = member["gender"] if member else None

    if gender and current != gender:
        label = "Universo_M" if gender == "M" else "Universo_F"
        await message.reply_html(
            f"{mention_html(target.id, name)} non è nella lista <b>{label}</b>."
        )
        return

    if current not in ("M", "F"):
        await message.reply_html(
            f"{mention_html(target.id, name)} non è in nessuna lista."
        )
        return

    db.set_gender(chat_id, target.id, None)
    label = "Universo_M" if current == "M" else "Universo_F"
    await message.reply_html(
        f"{mention_html(target.id, name)} è stato tolto dalla lista <b>{label}</b>."
    )


async def cmd_rimuovi(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await remove_from_list(update, context)


async def cmd_rimuovi_m(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await remove_from_list(update, context, "M")


async def cmd_rimuovi_f(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await remove_from_list(update, context, "F")


async def cmd_liste(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context) or update.effective_chat is None:
        return
    db = db_of(context)
    chat_id = update.effective_chat.id
    males = db.list_by_gender(chat_id, "M")
    females = db.list_by_gender(chat_id, "F")

    def block(title: str, rows: list) -> str:
        if not rows:
            return f"<b>{title}</b>\n— nessuno —"
        lines = "\n".join(
            f"• {mention_html(row['user_id'], display_name(row))}" for row in rows
        )
        return f"<b>{title}</b> ({len(rows)})\n{lines}"

    text = block("Universo_M", males) + "\n\n" + block("Universo_F", females)
    if update.effective_message:
        await update.effective_message.reply_html(text)


async def cmd_compleanno(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group(update, context):
        return
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None or chat is None or is_staff_chat(chat.id):
        return

    args = list(context.args or [])
    reply_user = (
        message.reply_to_message.from_user
        if message.reply_to_message and message.reply_to_message.from_user
        else None
    )
    username_target = args[0] if args and args[0].startswith("@") else None
    targeting_other = bool(
        (reply_user and reply_user.id != user.id)
        or (
            username_target
            and username_target.lstrip("@").lower() != (user.username or "").lower()
        )
    )
    if targeting_other and not await is_group_admin(update, context):
        return

    username_arg = None
    if args and args[0].startswith("@"):
        username_arg = args.pop(0)

    target = user
    if targeting_other:
        if message.reply_to_message and message.reply_to_message.from_user:
            target = message.reply_to_message.from_user
            if target.is_bot:
                await message.reply_text("Non posso salvare il compleanno di un bot.")
                return
        elif username_arg:
            row = db_of(context).find_member_by_username(
                chat.id, username_arg, include_inactive=True
            )
            if row is None:
                await message.reply_text(
                    f"Non conosco ancora {username_arg}. Quella persona deve scrivere almeno un messaggio nel gruppo."
                )
                return
            target = User(
                id=row["user_id"],
                first_name=row["first_name"] or username_arg.lstrip("@"),
                is_bot=False,
                last_name=row["last_name"],
                username=row["username"],
            )

    db = db_of(context)
    chat_id = chat.id
    remember_user(db, chat_id, target, active=True)
    member = db.get_member(chat_id, target.id)
    name = target.full_name or target.username or str(target.id)
    own = target.id == user.id

    if not args:
        if member and member["birthday"]:
            saved = format_birthday(member["birthday"])
            text = (
                f"Il tuo compleanno è salvato: <b>{saved}</b>."
                if own
                else f"Compleanno di {mention_html(target.id, name)}: <b>{saved}</b>."
            )
            await message.reply_html(text)
        else:
            await message.reply_text(
                "Non ho ancora questo compleanno. Scrivi ad esempio: /compleanno 15/03"
            )
        return

    raw = " ".join(args).strip()
    if raw.lower() in {"rimuovi", "cancella", "reset"}:
        db.set_birthday(chat_id, target.id, None)
        if own:
            await message.reply_html("<b>Ho cancellato il tuo compleanno.</b>")
        else:
            await message.reply_html(
                f"Ho cancellato il compleanno di {mention_html(target.id, name)}."
            )
        return

    try:
        stored = parse_birthday(raw)
    except ValueError as exc:
        await message.reply_text(str(exc))
        return

    db.set_birthday(chat_id, target.id, stored)
    saved = format_birthday(stored)
    if own:
        await message.reply_html(
            f"<b>Compleanno salvato:</b> {saved}. "
            "Quel giorno ti taggo nel gruppo con un messaggio e una GIF."
        )
    else:
        await message.reply_html(
            f"Compleanno di {mention_html(target.id, name)} salvato: <b>{saved}</b>."
        )


async def cmd_compleanni(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context) or update.effective_chat is None:
        return
    rows = db_of(context).list_birthdays(update.effective_chat.id)
    if not rows:
        if update.effective_message:
            await update.effective_message.reply_text(
                "Nessun compleanno salvato. Ognuno può inserirlo con /compleanno GG/MM"
            )
        return
    lines = [
        f"• <b>{format_birthday(row['birthday'])}</b> — {mention_html(row['user_id'], display_name(row))}"
        for row in rows
    ]
    if update.effective_message:
        await update.effective_message.reply_html(
            "<b>Compleanni del gruppo</b>\n" + "\n".join(lines)
        )


async def cmd_test_compleanno(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, context) or update.effective_chat is None:
        return
    message = update.effective_message
    chat = update.effective_chat
    if message is None:
        return

    target_user = await resolve_target(update, context, include_inactive=True)
    if target_user is None:
        return

    db = db_of(context)
    remember_user(db, chat.id, target_user, active=True)
    row = db.get_member(chat.id, target_user.id) or {
        "user_id": target_user.id,
        "username": target_user.username,
        "first_name": target_user.first_name,
        "last_name": target_user.last_name,
        "gender": None,
        "birthday": db.now().strftime("%m-%d"),
    }

    await message.reply_text("Invio test compleanno in corso (non segna l'invio reale)...")
    await send_birthday_greeting(context, chat.id, row)


def message_for(db: Database, chat_id: int, key: str) -> str:
    return db.get_setting(chat_id, key) or DEFAULT_MESSAGES[key]


def birthday_caption(db: Database, chat_id: int, row) -> str:
    name = mention_html(row["user_id"], display_name(row))
    gender = row["gender"] if "gender" in row else None
    if gender == "M":
        template = message_for(db, chat_id, "compleanno_m")
    elif gender == "F":
        template = message_for(db, chat_id, "compleanno_f")
    else:
        return f"<b>Buon compleanno, {name}!</b>"
    return render_message(template, {"tag": name})


def stored_birthday_media(
    db: Database, chat_id: int, gender: Optional[str]
) -> Optional[tuple[str, str]]:
    key = {"M": "gif_m", "F": "gif_f"}.get(gender or "")
    if not key:
        return None
    value = db.get_setting(chat_id, key)
    if not value or ":" not in value:
        return None
    kind, file_id = value.split(":", 1)
    if kind not in {"animation", "video", "photo"} or not file_id:
        return None
    return kind, file_id


async def send_media_message(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    kind: str,
    media,
    caption: Optional[str] = None,
):
    kwargs = {"chat_id": chat_id}
    if caption:
        kwargs["caption"] = caption
        kwargs["parse_mode"] = ParseMode.HTML
    if kind == "photo":
        return await context.bot.send_photo(photo=media, **kwargs)
    if kind == "video":
        return await context.bot.send_video(video=media, **kwargs)
    return await context.bot.send_animation(animation=media, **kwargs)


async def send_current_birthday_media(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, key: str
):
    gender = "M" if key == "gif_m" else "F"
    stored = stored_birthday_media(db_of(context), chat_id, gender)
    if stored:
        kind, file_id = stored
        return await send_media_message(context, chat_id, kind, file_id)
    gif_path = gifs_of(context).get(gender)
    if gif_path is None:
        return await context.bot.send_message(
            chat_id=chat_id,
            text=f"Per <b>{SETTING_LABELS[key]}</b> non c'è ancora una GIF salvata.",
            parse_mode=ParseMode.HTML,
        )
    suffix = gif_path.suffix.lower()
    kind = "photo" if suffix in {".jpg", ".jpeg", ".png", ".webp"} else "animation"
    with gif_path.open("rb") as media:
        return await send_media_message(context, chat_id, kind, media)


async def send_birthday_greeting(context: ContextTypes.DEFAULT_TYPE, chat_id: int, row) -> None:
    caption = birthday_caption(db_of(context), chat_id, row)
    gender = row["gender"] if "gender" in row else None
    stored = stored_birthday_media(db_of(context), chat_id, gender)
    if stored:
        kind, file_id = stored
        await send_media_message(context, chat_id, kind, file_id, caption)
        return
    gif_path = gif_for_gender(gifs_of(context), gender)
    if gif_path is None:
        await context.bot.send_message(
            chat_id=chat_id,
            text=caption,
            parse_mode=ParseMode.HTML,
        )
        return
    suffix = gif_path.suffix.lower()
    kind = "photo" if suffix in {".jpg", ".jpeg", ".png", ".webp"} else "animation"
    with gif_path.open("rb") as media:
        await send_media_message(context, chat_id, kind, media, caption)


async def job_birthdays(context: ContextTypes.DEFAULT_TYPE) -> None:
    db = db_of(context)
    today = db.now().strftime("%m-%d")
    for chat_id in broadcast_chat_ids(db):
        for row in db.birthdays_on(chat_id, today):
            try:
                await send_birthday_greeting(context, chat_id, row)
            except Exception:
                logger.exception(
                    "Errore invio auguri nel gruppo %s per utente %s",
                    chat_id,
                    row["user_id"],
                )


async def job_daily_ranking(context: ContextTypes.DEFAULT_TYPE) -> None:
    db = db_of(context)
    now_local = db.now()
    # Alle 00:00 la classifica giornaliera si riferisce alla giornata appena conclusa.
    ref_when = now_local - timedelta(days=1) if now_local.hour < 6 else now_local
    day_label = ref_when.strftime("%d/%m/%Y")

    for chat_id in broadcast_chat_ids(db):
        top = db.top_daily_authors(chat_id, limit=10, when=ref_when)
        if not top:
            continue
        lines = [
            f"{i}. {mention_html(row['user_id'], display_name(row))} — <b>{row['count']}</b>"
            for i, row in enumerate(top, start=1)
        ]
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"📊 <b>CLASSIFICA DEL {day_label}</b>\n\n" + "\n".join(lines),
            parse_mode=ParseMode.HTML,
        )


async def job_weekly_ranking_and_inactive(context: ContextTypes.DEFAULT_TYPE) -> None:
    db = db_of(context)
    since = db.now() - timedelta(days=INACTIVE_DAYS)
    for chat_id in broadcast_chat_ids(db):
        top = db.top_weekly_authors(chat_id, limit=10)
        if top:
            lista = "\n".join(
                f"{i}. {mention_html(row['user_id'], display_name(row))} — <b>{row['count']}</b>"
                for i, row in enumerate(top, start=1)
            )
            template = message_for(db, chat_id, "classifica")
            await context.bot.send_message(
                chat_id=chat_id,
                text=render_message(template, {"lista": lista}),
                parse_mode=ParseMode.HTML,
            )

        inactive = db.inactive_members(chat_id, since=since)
        if inactive:
            lista_inattivi = "\n".join(
                f"• {mention_html(row['user_id'], display_name(row))}"
                for row in inactive
            )
            template_inattivi = message_for(db, chat_id, "inattivi")
            msg_inattivi = render_message(template_inattivi, {"lista": lista_inattivi})

            recipients = set(db.list_admin_inbox())
            if ADMIN_LOG_CHAT_ID is not None:
                recipients.add(ADMIN_LOG_CHAT_ID)

            for dest_id in recipients:
                try:
                    await context.bot.send_message(
                        chat_id=dest_id,
                        text=msg_inattivi,
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    logger.info("Impossibile inviare inattivi a %s", dest_id)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = (
        update.effective_chat.id
        if isinstance(update, Update) and update.effective_chat
        else None
    )
    logger.exception("Errore non gestito (chat_id=%s): %s", chat_id, context.error)


async def post_init(application: Application) -> None:
    if not DATABASE_URL:
        raise RuntimeError(
            "Manca DATABASE_URL. Imposta la stringa PostgreSQL di Neon nelle variabili d'ambiente."
        )
    db = Database(DATABASE_URL, timezone=TIMEZONE)
    if hasattr(db, "init"):
        db.init()
    application.bot_data["db"] = db
    application.bot_data["gifs"] = load_birthday_gifs()
    logger.info(
        "Database PostgreSQL inizializzato (timezone=%s, allowed=%s, staff=%s)",
        TIMEZONE,
        sorted(ALLOWED_CHAT_IDS),
        ADMIN_LOG_CHAT_ID,
    )

    if ALLOWED_CHAT_IDS:
        for cid in list(db.list_chats()):
            if not is_allowed_chat(cid):
                try:
                    await application.bot.leave_chat(cid)
                    logger.info("Uscito da chat non autorizzata all'avvio: %s", cid)
                except Exception:
                    pass

    if application.job_queue is not None:
        tz = ZoneInfo(TIMEZONE)
        application.job_queue.run_daily(
            job_birthdays,
            time=time(hour=BIRTHDAY_HOUR, minute=BIRTHDAY_MINUTE, tzinfo=tz),
        )
        application.job_queue.run_daily(
            job_daily_ranking,
            time=time(hour=DAILY_RANKING_HOUR, minute=DAILY_RANKING_MINUTE, tzinfo=tz),
        )
        application.job_queue.run_daily(
            job_weekly_ranking_and_inactive,
            time=time(hour=RANKING_HOUR, minute=RANKING_MINUTE, tzinfo=tz),
            days=(6,),
        )


def build_application(token: str) -> Application:
    app = Application.builder().token(token).post_init(post_init).build()
    app.add_error_handler(on_error)

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("universo", cmd_universo))
    app.add_handler(CommandHandler("all", cmd_all))
    app.add_handler(CommandHandler("universo_m", cmd_universo_m))
    app.add_handler(CommandHandler("universo_f", cmd_universo_f))
    app.add_handler(CommandHandler("aggiungi_m", cmd_aggiungi_m))
    app.add_handler(CommandHandler("aggiungi_f", cmd_aggiungi_f))
    app.add_handler(CommandHandler("rimuovi", cmd_rimuovi))
    app.add_handler(CommandHandler("rimuovi_m", cmd_rimuovi_m))
    app.add_handler(CommandHandler("rimuovi_f", cmd_rimuovi_f))
    app.add_handler(CommandHandler("liste", cmd_liste))
    app.add_handler(CommandHandler("compleanno", cmd_compleanno))
    app.add_handler(CommandHandler("compleanni", cmd_compleanni))
    app.add_handler(CommandHandler("test_compleanno", cmd_test_compleanno))
    app.add_handler(CommandHandler("setting_universeallbot", cmd_setting))

    app.add_handler(CallbackQueryHandler(on_universo_button, pattern=r"^uni:"))
    app.add_handler(CallbackQueryHandler(on_setting_button, pattern=r"^setting:"))
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(on_chat_member, ChatMemberHandler.CHAT_MEMBER))

    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS
            & ~filters.COMMAND
            & (filters.ANIMATION | filters.VIDEO | filters.PHOTO | filters.Document.ALL),
            handle_group_media,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & filters.TEXT & ~filters.COMMAND,
            handle_group_text,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & ~filters.COMMAND,
            track_activity,
        ),
        group=1,
    )

    return app


def start_health_server() -> None:
    port = int(os.getenv("PORT", "10000"))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"OK")

        def do_HEAD(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()

        def log_message(self, format: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("Health server attivo su 0.0.0.0:%s", port)


def main() -> None:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "Manca BOT_TOKEN. Copia .env.example in .env e inserisci il token di @BotFather."
        )

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    start_health_server()
    app = build_application(token)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
