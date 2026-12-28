import html
import logging
import os
import re
from datetime import time, timedelta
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

TIMEZONE = os.getenv("TIMEZONE", "Europe/Rome")
BIRTHDAY_HOUR = int(os.getenv("BIRTHDAY_HOUR", "9"))
BIRTHDAY_MINUTE = int(os.getenv("BIRTHDAY_MINUTE", "0"))
RANKING_HOUR = int(os.getenv("RANKING_HOUR", "21"))
RANKING_MINUTE = int(os.getenv("RANKING_MINUTE", "0"))
DAILY_RANKING_HOUR = int(os.getenv("DAILY_RANKING_HOUR", "23"))
DAILY_RANKING_MINUTE = int(os.getenv("DAILY_RANKING_MINUTE", "0"))
INACTIVE_DAYS = int(os.getenv("INACTIVE_DAYS", "7"))
MILESTONE_FIRST = int(os.getenv("MILESTONE_FIRST", "500"))
MENTION_BATCH = 20
ALL_COOLDOWN_SECONDS = 20

ALL_RE = re.compile(r"(?<!\w)@(?:all|tutti)\b", re.IGNORECASE)
UNIVERSO_M_RE = re.compile(r"(?<!\w)@universo_m\b", re.IGNORECASE)
UNIVERSO_F_RE = re.compile(r"(?<!\w)@universo_f\b", re.IGNORECASE)

HELP_TEXT = """\
<b>Bot del gruppo</b>
I comandi di gestione si possono usare solo dagli admin.
<code>/compleanno</code> lo può usare ogni utente per sé.

<b>Richiami</b>
• <code>@all</code> oppure /all — richiama tutti
• <code>@Universo_M</code> oppure /universo_M — richiama la lista maschi
• <code>@Universo_F</code> oppure /universo_F — richiama la lista femmine

<b>Liste</b>
• /aggiungi_M — inserisce una persona in Universo_M
• /aggiungi_F — inserisce una persona in Universo_F
  Rispondi al messaggio, oppure scrivi /aggiungi_M @username
• /rimuovi — toglie una persona dalla lista in cui si trova
• /rimuovi_M — toglie una persona da Universo_M
• /rimuovi_F — toglie una persona da Universo_F
• /liste — mostra Universo_M e Universo_F

<b>Compleanni</b>
• /compleanno 15/03 — ogni utente salva il proprio compleanno
• /compleanno GG/MM/AAAA — salva anche l'anno
• /compleanno — mostra il proprio compleanno
• /compleanno rimuovi — cancella il proprio compleanno
• /compleanni — elenco dei compleanni del gruppo
• /setting_universeallbot — cambia i messaggi e le GIF di compleanno

<b>Classifiche automatiche</b>
• Ogni giorno alle 23:00: chi ha scritto di più oggi
• Ogni domenica alle 21:00 nel gruppo: i 10 più attivi della settimana
• Ogni domenica alle 21:00 in privato agli admin: gli utenti inattivi da 7 giorni o più
• Quando il gruppo arriva a 500, 1000, 2000 messaggi e così via nella giornata

Per ricevere gli inattivi in privato, ogni admin deve aprire la chat del bot e premere Avvia / scrivere /start.
"""

PRIVATE_START_TEXT = """\
<b>Ciao! Sono il bot del gruppo.</b>

Se sei admin, da qui riceverai in privato l'elenco degli utenti inattivi.
Nel gruppo, <code>/compleanno</code> lo può usare ogni utente. Gli altri comandi sono solo per gli admin.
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


async def require_group(update: Update) -> bool:
    if is_group(update):
        return True
    if update.effective_message:
        await update.effective_message.reply_text(
            "Questo comando funziona solo nel gruppo."
        )
    return False


async def is_group_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    message = update.effective_message
    if chat is None or not is_group(update):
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
    if not is_group(update):
        return False
    return await is_group_admin(update, context)


def remember_user(db: Database, chat_id: int, user: Optional[User], active: bool = True) -> None:
    if user is None:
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


async def track_activity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update) or not update.effective_user or not update.effective_chat:
        return
    if update.effective_user.is_bot:
        return

    db = db_of(context)
    chat = update.effective_chat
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
        db.upsert_chat(chat.id, chat.title)
        logger.info("Bot attivo nel gruppo %s (%s)", chat.title, chat.id)
    elif status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        logger.info("Bot rimosso dal gruppo %s (%s)", chat.title, chat.id)


async def on_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    result = update.chat_member
    if result is None:
        return
    chat = result.chat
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


async def mention_all(update: Update, context: ContextTypes.DEFAULT_TYPE, extra_text: str = "") -> None:
    if not await require_admin(update, context):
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
    if not await require_admin(update, context):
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
    if not message.text:
        return False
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
        f"<b>Ho aggiornato la GIF:</b> {SETTING_LABELS[key]}."
    )
    remember_setting_message(context, chat.id, user.id, reply)
    return True


async def handle_group_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update):
        return
    await maybe_save_setting_media(update, context)


async def handle_group_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not is_group(update) or message is None or not message.text:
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
    if message is None:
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
            update.effective_chat.id, username, include_inactive=include_inactive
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
    if not await require_admin(update, context):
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
    if not await require_admin(update, context):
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
    if not await require_admin(update, context):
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
    if not await require_group(update):
        return
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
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
                update.effective_chat.id, username_arg, include_inactive=True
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
    chat_id = update.effective_chat.id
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
    if not await require_admin(update, context):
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


def message_for(db: Database, chat_id: int, key: str) -> str:
    return db.get_setting(chat_id, key) or DEFAULT_MESSAGES[key]


def birthday_caption(db: Database, chat_id: int, row) -> str:
    name = mention_html(row["user_id"], display_name(row))
    if row["gender"] == "M":
        template = message_for(db, chat_id, "compleanno_m")
    elif row["gender"] == "F":
        template = message_for(db, chat_id, "compleanno_f")
    else:
        return f"<b>Buon compleanno, {name}!</b>"
    return render_message(template, {"tag": name})


def stored_birthday_media(db: Database, chat_id: int, gender: Optional[str]) -> Optional[tuple[str, str]]:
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
    stored = stored_birthday_media(db_of(context), chat_id, row["gender"])
    if stored:
        kind, file_id = stored
        await send_media_message(context, chat_id, kind, file_id, caption)
        return
    gif_path = gif_for_gender(gifs_of(context), row["gender"])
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


async def birthday_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    db = db_of(context)
    today = db.now()
    month_day = today.strftime("%m-%d")
    year = today.year
    for chat in db.list_chats():
        chat_id = chat["chat_id"]
        people = db.birthdays_on(chat_id, month_day)
        for row in people:
            if db.birthday_already_sent(chat_id, row["user_id"], year):
                continue
            try:
                await send_birthday_greeting(context, chat_id, row)
                db.mark_birthday_sent(chat_id, row["user_id"], year)
            except Exception:
                logger.exception(
                    "Invio compleanno fallito per %s nel gruppo %s",
                    row["user_id"],
                    chat_id,
                )


async def cmd_prova_compleanno(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Anteprima del messaggio di compleanno, utile per verificare GIF e testo."""
    if not await require_admin(update, context):
        return
    user = update.effective_user
    if user is None:
        return
    db = db_of(context)
    remember_user(db, update.effective_chat.id, user, active=True)
    row = db.get_member(update.effective_chat.id, user.id)
    if row is None:
        return
    await send_birthday_greeting(context, update.effective_chat.id, row)


def format_ranking_lines(ranking: list) -> str:
    lines = []
    for row in ranking:
        name = (
            display_name(row)
            if row["first_name"] or row["username"]
            else f"utente {row['user_id']}"
        )
        lines.append(
            f"{mention_html(row['user_id'], name)} - <b>{row['total']} messaggi</b>"
        )
    return "\n".join(lines)


def format_weekly_ranking_text(db: Database, chat_id: int, week_when) -> str:
    ranking = db.weekly_ranking(chat_id, limit=10, when=week_when)
    lista = (
        format_ranking_lines(ranking)
        if ranking
        else "<b>Nessun messaggio conteggiato in questa settimana.</b>"
    )
    return render_message(message_for(db, chat_id, "classifica"), {"lista": lista})


def format_daily_ranking_text(db: Database, chat_id: int, day_when) -> str:
    ranking = db.daily_ranking(chat_id, limit=10, when=day_when)
    start, _end = db.day_bounds(day_when)
    header = f"<b>Chi ha scritto di più oggi</b>\n<b>{start.strftime('%d/%m')}</b>"
    if not ranking:
        return header + "\n\nOggi nessuno ha ancora scritto."
    return header + "\n\n" + format_ranking_lines(ranking)


def format_inactive_text(db: Database, chat_id: int) -> Optional[str]:
    inactive = db.inactive_members(chat_id, days=INACTIVE_DAYS)
    if not inactive:
        return None
    chat = db.get_chat(chat_id)
    title = chat["title"] if chat and chat["title"] else "gruppo"
    lines = []
    for row in inactive:
        last = db._parse_stored_time(
            row["last_message_at"] or row["first_seen"] or row["last_seen"]
        )
        day = last.strftime("%d/%m/%Y") if last else "data sconosciuta"
        count = db.user_message_count(chat_id, row["user_id"])
        lines.append(
            f"{mention_html(row['user_id'], display_name(row))} - <b>{count} messaggi</b> - <b>{day}</b>"
        )
    text = render_message(
        message_for(db, chat_id, "inattivi"),
        {"lista": "\n".join(lines)},
    )
    return f"<b>Gruppo:</b> {html.escape(title)}\n\n{text}"


def week_to_publish(db: Database):
    now = db.now()
    this_monday, _end = db.week_bounds(now)
    sunday = this_monday + timedelta(days=6)
    publish_at = sunday.replace(
        hour=RANKING_HOUR, minute=RANKING_MINUTE, second=0, microsecond=0
    )
    if now >= publish_at:
        return this_monday
    return this_monday - timedelta(days=7)


async def announce_daily_milestones(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int
) -> None:
    db = db_of(context)
    day = db.now().strftime("%Y-%m-%d")
    count = db.daily_message_count(chat_id)
    for milestone in daily_milestones(count, first=MILESTONE_FIRST):
        if db.milestone_already_sent(chat_id, day, milestone):
            continue
        try:
            template = message_for(db, chat_id, milestone_key(milestone))
            await context.bot.send_message(
                chat_id=chat_id,
                text=render_message(template, {"count": f"{milestone:,}".replace(",", ".")}),
                parse_mode=ParseMode.HTML,
            )
            db.mark_milestone_sent(chat_id, day, milestone)
        except Exception:
            logger.exception(
                "Invio traguardo %s fallito nel gruppo %s", milestone, chat_id
            )
            break


async def send_inactive_report_to_admins(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str
) -> bool:
    try:
        admins = await context.bot.get_chat_administrators(chat_id)
    except Exception:
        logger.exception("Lettura admin fallita nel gruppo %s", chat_id)
        return False

    delivered = 0
    for admin in admins:
        user = admin.user
        if user.is_bot:
            continue
        try:
            await context.bot.send_message(
                chat_id=user.id,
                text=text,
                parse_mode=ParseMode.HTML,
            )
            delivered += 1
        except Exception:
            logger.warning(
                "Impossibile scrivere in privato all'admin %s. Deve aprire il bot e premere /start.",
                user.id,
            )
    return delivered > 0


async def publish_weekly_report(context: ContextTypes.DEFAULT_TYPE) -> None:
    db = db_of(context)
    week_start = week_to_publish(db)
    for chat in db.list_chats():
        chat_id = chat["chat_id"]
        ranking = db.weekly_ranking(chat_id, limit=10, when=week_start)
        inactive_text = format_inactive_text(db, chat_id)

        if not db.ranking_already_sent(chat_id, week_start):
            if not ranking:
                db.mark_ranking_sent(chat_id, week_start)
            else:
                try:
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=format_weekly_ranking_text(db, chat_id, week_start),
                        parse_mode=ParseMode.HTML,
                    )
                    db.mark_ranking_sent(chat_id, week_start)
                except Exception:
                    logger.exception(
                        "Invio classifica settimanale fallito nel gruppo %s", chat_id
                    )

        if db.inactive_report_already_sent(chat_id, week_start):
            continue
        if not inactive_text:
            db.mark_inactive_report_sent(chat_id, week_start)
            continue
        delivered = await send_inactive_report_to_admins(context, chat_id, inactive_text)
        if delivered:
            db.mark_inactive_report_sent(chat_id, week_start)
        else:
            logger.warning(
                "Report inattivi non consegnato per il gruppo %s: nessun admin ha avviato il bot in privato.",
                chat_id,
            )


def daily_ranking_target(db: Database):
    now = db.now()
    today_publish = now.replace(
        hour=DAILY_RANKING_HOUR,
        minute=DAILY_RANKING_MINUTE,
        second=0,
        microsecond=0,
    )
    if now >= today_publish:
        return now
    return now - timedelta(days=1)


async def publish_daily_ranking(context: ContextTypes.DEFAULT_TYPE) -> None:
    db = db_of(context)
    target = daily_ranking_target(db)
    day = target.strftime("%Y-%m-%d")
    for chat in db.list_chats():
        chat_id = chat["chat_id"]
        if db.daily_ranking_already_sent(chat_id, day):
            continue
        ranking = db.daily_ranking(chat_id, limit=10, when=target)
        if not ranking:
            db.mark_daily_ranking_sent(chat_id, day)
            continue
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=format_daily_ranking_text(db, chat_id, target),
                parse_mode=ParseMode.HTML,
            )
            db.mark_daily_ranking_sent(chat_id, day)
        except Exception:
            logger.exception("Invio classifica giornaliera fallito nel gruppo %s", chat_id)


async def on_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not is_group(update) or message is None:
        return
    db = db_of(context)
    chat = update.effective_chat
    db.upsert_chat(chat.id, chat.title)
    for user in message.new_chat_members or []:
        remember_user(db, chat.id, user, active=True)


async def handle_member_left(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user: User
) -> None:
    if user.is_bot:
        return
    db = db_of(context)
    previous = db.get_member(chat_id, user.id)
    if previous is not None and previous["active"] == 0:
        return
    if previous is None:
        remember_user(db, chat_id, user, active=False)
        previous = db.get_member(chat_id, user.id)
    db.mark_member_left(chat_id, user.id)
    name = user.full_name or user.username or str(user.id)
    if previous and previous["gender"] in ("M", "F"):
        label = "Universo_M" if previous["gender"] == "M" else "Universo_F"
        text = (
            f"{mention_html(user.id, name)} è uscito dal gruppo "
            f"ed è stato tolto dalla lista <b>{label}</b>."
        )
    else:
        text = (
            f"{mention_html(user.id, name)} è uscito dal gruppo "
            "e non verrà più richiamato con @all."
        )
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        logger.exception("Avviso uscita fallito per %s nel gruppo %s", user.id, chat_id)


async def on_left_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not is_group(update) or message is None or message.left_chat_member is None:
        return
    await handle_member_left(
        context, update.effective_chat.id, message.left_chat_member
    )


def main() -> None:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token or token == "inserisci_qui_il_token":
        raise SystemExit(
            "Manca BOT_TOKEN. Copia .env.example in .env e inserisci il token di @BotFather."
        )

    data_dir = Path(os.getenv("DATA_DIR", str(ROOT / "data")))
    db = Database(data_dir / "bot.db", timezone=TIMEZONE)
    gifs = load_birthday_gifs()
    if not any(gifs.values()):
        logger.warning(
            "Nessuna GIF di compleanno in assets/. "
            "Puoi impostarla dal gruppo con /setting_universeallbot."
        )

    application = (
        Application.builder()
        .token(token)
        .build()
    )
    application.bot_data["db"] = db
    application.bot_data["gifs"] = gifs

    application.add_handler(MessageHandler(filters.ChatType.GROUPS, track_activity), group=-1)
    application.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    application.add_handler(ChatMemberHandler(on_chat_member, ChatMemberHandler.CHAT_MEMBER))
    application.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, on_new_members))
    application.add_handler(MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, on_left_member))

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("all", cmd_all))
    application.add_handler(CommandHandler(["universo_M", "universo_m"], cmd_universo_m))
    application.add_handler(CommandHandler(["universo_F", "universo_f"], cmd_universo_f))
    application.add_handler(CommandHandler(["aggiungi_M", "aggiungi_m"], cmd_aggiungi_m))
    application.add_handler(CommandHandler(["aggiungi_F", "aggiungi_f"], cmd_aggiungi_f))
    application.add_handler(CommandHandler("rimuovi", cmd_rimuovi))
    application.add_handler(CommandHandler(["rimuovi_M", "rimuovi_m"], cmd_rimuovi_m))
    application.add_handler(CommandHandler(["rimuovi_F", "rimuovi_f"], cmd_rimuovi_f))
    application.add_handler(CommandHandler("liste", cmd_liste))
    application.add_handler(CommandHandler("compleanno", cmd_compleanno))
    application.add_handler(CommandHandler("compleanni", cmd_compleanni))
    application.add_handler(CommandHandler("prova_compleanno", cmd_prova_compleanno))
    application.add_handler(CommandHandler("setting_universeallbot", cmd_setting))
    application.add_handler(CallbackQueryHandler(on_setting_button, pattern=r"^setting:"))
    application.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & filters.TEXT & ~filters.COMMAND,
            handle_group_text,
        )
    )
    application.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS
            & (
                filters.ANIMATION
                | filters.VIDEO
                | filters.PHOTO
                | filters.Document.ALL
                | filters.Sticker.ALL
            ),
            handle_group_media,
        )
    )

    tz = ZoneInfo(TIMEZONE)
    application.job_queue.run_daily(
        birthday_job,
        time=time(BIRTHDAY_HOUR, BIRTHDAY_MINUTE, tzinfo=tz),
        name="compleanni",
    )
    # In PTB 20+ i giorni sono 0=domenica ... 1=lunedì.
    application.job_queue.run_daily(
        publish_weekly_report,
        time=time(RANKING_HOUR, RANKING_MINUTE, tzinfo=tz),
        days=(0,),
        name="classifica_settimanale",
    )
    application.job_queue.run_once(
        publish_weekly_report,
        when=15,
        name="classifica_settimanale_recupero",
    )
    application.job_queue.run_daily(
        publish_daily_ranking,
        time=time(DAILY_RANKING_HOUR, DAILY_RANKING_MINUTE, tzinfo=tz),
        name="classifica_giornaliera",
    )
    application.job_queue.run_once(
        publish_daily_ranking,
        when=20,
        name="classifica_giornaliera_recupero",
    )

    logger.info("Bot avviato. In attesa di messaggi...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
