"""Protection inside channels and groups: content locks, text commands, joins and admin alerts."""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from collections import defaultdict, deque

from telegram import ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatType, ParseMode
from telegram.error import TelegramError
from telegram.ext import ApplicationHandlerStop, ContextTypes

import db

log = logging.getLogger("mo-helper.protect")

# key -> Arabic label. The order is the order of the buttons.
LOCKS = {
    "video": "الفيديو", "photo": "الصور",
    "sticker": "الملصقات", "animation": "المتحركه",
    "video_note": "السيلفي", "voice": "البصمات",
    "audio": "الصوت", "document": "الملفات",
    "forward": "التوجيه", "links": "الروابط",
    "mentions": "المعرفات", "text": "الدردشه",
    "edit": "التعديل", "hashtag": "الهاشتاك",
    "swear": "المسبات", "edit_media": "تعديل الميديا",
    "repeat": "تكرار الميديا", "blasphemy": "الكفر",
    "markdown": "الماركداون", "inline": "الانلاين",
    "service": "الاشعارات", "premium": "ملصقات مميزه",
    "flash": "التفليش", "long": "الكلايش",
}
RECOMMENDED = ("edit_media", "flash", "repeat")

FLAGS = {
    "commands": "اوامر القناة",
    "nsfw": "فحص محتوى +18",
    "n_ban": "اشعار حظر الاعضاء",
    "n_left": "اشعار مغادرة المشرف",
    "n_promote": "اشعار رفع مشرفين",
    "n_edit": "اشعار تعديل المنشورات",
    "verify": "التحقق من الاعضاء",
    "antiraid": "منع الرشق",
}

# Extend these from your own lists as needed.
SWEAR_WORDS = ("كسمك", "كس امك", "شرموط", "عرص", "متناك", "قحبه", "منيوك", "ابن الوسخه")
BLASPHEMY_WORDS = ("يلعن دينك", "سب الدين", "يلعن ربك", "كس دين")

LONG_TEXT = 800
REPEAT_WINDOW = 600
RAID_COUNT, RAID_WINDOW = 10, 30
FLASH_COUNT, FLASH_WINDOW = 5, 60
VERIFY_SECONDS = 600

_media_seen: dict[tuple[int, str], float] = {}
_joins: dict[int, deque] = defaultdict(deque)
_removals: dict[tuple[int, int], deque] = defaultdict(deque)


def normalize(text: str) -> str:
    text = re.sub(r"[\u064B-\u065F\u0640]", "", text or "")
    return text.translate(str.maketrans("أإآةى", "اااهي")).lower()


def contains(text: str, words) -> bool:
    norm = f" {normalize(text)} "
    return any(re.search(rf"(?<!\w)(?:ال|يا)?{re.escape(normalize(w))}", norm) for w in words)


def media_of(message):
    if message.photo:
        return message.photo[-1]
    for name in ("video", "animation", "sticker", "video_note", "voice", "audio", "document"):
        item = getattr(message, name, None)
        if item:
            return item
    return None


def detect(message, edited: bool, now: float | None = None) -> set[str]:
    """Every lock category the message falls in."""
    found: set[str] = set()
    for name in ("video", "video_note", "voice", "audio"):
        if getattr(message, name, None):
            found.add(name)
    if message.photo:
        found.add("photo")
    if message.animation:
        found.add("animation")  # Telegram also sets .document on GIFs
    elif message.document:
        found.add("document")
    if message.sticker:
        found.add("sticker")
        if message.sticker.premium_animation:
            found.add("premium")
    if message.forward_origin:
        found.add("forward")
    if message.via_bot or message.reply_markup:
        found.add("inline")

    text = message.text or message.caption or ""
    for e in list(message.entities or []) + list(message.caption_entities or []):
        if e.type in ("url", "text_link"):
            found.add("links")
        elif e.type in ("mention", "text_mention"):
            found.add("mentions")
        elif e.type == "hashtag":
            found.add("hashtag")
        elif e.type == "custom_emoji":
            found.add("premium")
        elif e.type in ("bold", "italic", "underline", "strikethrough", "spoiler", "code", "pre",
                        "blockquote", "expandable_blockquote"):
            found.add("markdown")
    if re.search(r"(t\.me/|https?://|www\.)", text, re.I):
        found.add("links")
    if message.text:
        found.add("text")
    if len(text) > LONG_TEXT:
        found.add("long")
    if contains(text, SWEAR_WORDS):
        found.add("swear")
    if contains(text, BLASPHEMY_WORDS):
        found.add("blasphemy")

    if any(getattr(message, a, None) for a in (
            "new_chat_members", "left_chat_member", "new_chat_title", "new_chat_photo",
            "pinned_message", "delete_chat_photo", "video_chat_started", "video_chat_ended")):
        found.add("service")

    item = media_of(message)
    if edited:
        found.add("edit")
        if item:
            found.add("edit_media")
    elif item:
        now = now or time.time()
        key = (message.chat_id, item.file_unique_id)
        if now - _media_seen.get(key, 0) < REPEAT_WINDOW:
            found.add("repeat")
        _media_seen[key] = now
        if len(_media_seen) > 20000:
            _media_seen.clear()
    return found


async def notify_owner(context, chat_id: int, text: str, keyboard=None) -> None:
    row = db.chat(chat_id)
    if not row:
        return
    try:
        await context.bot.send_message(
            row["owner"], f"<b>~ قناة : {html.escape(row['title'] or '')}</b>\n\n{text}",
            parse_mode=ParseMode.HTML, reply_markup=keyboard, disable_web_page_preview=True)
    except TelegramError as exc:
        log.warning("Could not notify owner of %s: %s", chat_id, exc)


def mention(user) -> str:
    return f'<a href="tg://user?id={user.id}">{html.escape(user.full_name)}</a> (<code>{user.id}</code>)'


def demote_button(chat_id: int, user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(
        "تنزيل المشرف", callback_data=f"c:{chat_id}:demote:{user_id}", style="danger")]])


# ---------------------------------------------------------------- channel text commands

def parse_command(text: str) -> tuple[bool, str] | None:
    match = re.fullmatch(r"\s*(قفل|فتح)\s+(.+?)\s*", text or "")
    if not match:
        return None
    wanted = normalize(match.group(2))
    if wanted == normalize("الكل"):
        return match.group(1) == "قفل", "*"
    for key, label in LOCKS.items():
        if normalize(label) == wanted:
            return match.group(1) == "قفل", key
    return None


async def is_admin(context, message) -> bool:
    if message.chat.type == ChatType.CHANNEL:
        return True  # only admins can post in a channel
    if message.sender_chat and message.sender_chat.id == message.chat_id:
        return True  # anonymous group admin
    if not message.from_user:
        return False
    try:
        member = await context.bot.get_chat_member(message.chat_id, message.from_user.id)
    except TelegramError:
        return False
    return member.status in ("administrator", "creator")


async def register_unknown(context, chat) -> None:
    """Chats where the bot was already admin before this version: link them to their creator."""
    tried = context.bot_data.setdefault("register_tried", {})
    if time.monotonic() - tried.get(chat.id, -3600) < 600:
        return
    tried[chat.id] = time.monotonic()
    try:
        for member in await context.bot.get_chat_administrators(chat.id):
            if member.status == "creator":
                db.add_chat(chat.id, chat.title or str(chat.id), chat.type, member.user.id)
                return
    except TelegramError as exc:
        log.warning("Could not register %s: %s", chat.id, exc)


async def on_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Runs before the +18 scan. Raising ApplicationHandlerStop means the post is already dealt with."""
    message = update.effective_message
    if message is None or message.chat.type == ChatType.PRIVATE:
        return
    chat_id = message.chat_id
    row = db.chat(chat_id)
    if row is None:
        await register_unknown(context, message.chat)
        row = db.chat(chat_id)
        if row is None:
            return
    db.q("UPDATE chats SET last_msg=MAX(last_msg, ?) WHERE id=?", message.message_id, chat_id)
    if not row["active"]:
        raise ApplicationHandlerStop

    edited = bool(update.edited_message or update.edited_channel_post)
    data = db.settings(chat_id)

    command = parse_command(message.text) if not edited else None
    if command and data["flags"].get("commands") and await is_admin(context, message):
        lock, key = command
        keys = list(LOCKS) if key == "*" else [key]
        current = set(data["locks"])
        data["locks"] = sorted(current | set(keys) if lock else current - set(keys))
        db.save_settings(chat_id, data)
        label = "الكل" if key == "*" else LOCKS[key]
        try:
            await message.reply_text(f"<b>✅ تم {'قفل' if lock else 'فتح'} {label}</b>", parse_mode=ParseMode.HTML)
        except TelegramError:
            pass
        raise ApplicationHandlerStop

    if edited and data["flags"].get("n_edit"):
        link = message.link
        who = f"\nالتوقيع : {html.escape(message.author_signature)}" if message.author_signature else ""
        await notify_owner(context, chat_id, "✏️ تم تعديل منشور" + who +
                           (f'\n<a href="{link}">رابط المنشور</a>' if link else ""))

    if not data["locks"]:
        return
    # In groups admins and the linked channel are exempt; in channels every post is checked.
    if message.chat.type != ChatType.CHANNEL:
        if message.is_automatic_forward or await is_admin(context, message):
            return
    hit = detect(message, edited) & set(data["locks"])
    if not hit:
        return
    try:
        await message.delete()
        db.bump("locked_deleted")
    except TelegramError as exc:
        log.warning("Lock delete failed in %s: %s", chat_id, exc)
    raise ApplicationHandlerStop


# ---------------------------------------------------------------- joins, bans, admins

async def expire_verification(bot, chat_id: int, user_id: int, pending: dict, join_request: bool) -> None:
    await asyncio.sleep(VERIFY_SECONDS)
    if pending.pop((chat_id, user_id), None) is None:
        return
    try:
        if join_request:
            await bot.decline_chat_join_request(chat_id, user_id)
        else:  # kick, but allow joining again
            await bot.ban_chat_member(chat_id, user_id)
            await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
    except TelegramError as exc:
        log.warning("Verification expiry failed: %s", exc)


def verify_keyboard(chat_id: int, user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(
        "✅ أنا لست روبوت", callback_data=f"verify:{chat_id}:{user_id}", style="success")]])


async def on_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Channel verification works through invite links that require approval."""
    request = update.chat_join_request
    row = db.chat(request.chat.id)
    if not row or not row["active"] or not db.settings(request.chat.id)["flags"].get("verify"):
        return
    pending = context.bot_data.setdefault("pending", {})
    pending[(request.chat.id, request.from_user.id)] = "request"
    try:
        await context.bot.send_message(
            request.user_chat_id,
            f"<b>للانضمام إلى {html.escape(request.chat.title or '')} اضغط الزر خلال 10 دقائق</b>",
            parse_mode=ParseMode.HTML, reply_markup=verify_keyboard(request.chat.id, request.from_user.id))
    except TelegramError as exc:
        log.warning("Could not send verification: %s", exc)
    context.application.create_task(
        expire_verification(context.bot, request.chat.id, request.from_user.id, pending, True))


async def on_verify(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, chat_id, user_id = query.data.split(":")
    chat_id, user_id = int(chat_id), int(user_id)
    if query.from_user.id != user_id:
        await query.answer("هذا الزر ليس لك", show_alert=True)
        return
    kind = context.bot_data.setdefault("pending", {}).pop((chat_id, user_id), None)
    if kind is None:
        await query.answer("انتهت المهلة", show_alert=True)
        return
    try:
        if kind == "request":
            await context.bot.approve_chat_join_request(chat_id, user_id)
            await query.edit_message_text("✅ تم التحقق، أهلاً بك")
        else:
            chat = await context.bot.get_chat(chat_id)
            await context.bot.restrict_chat_member(chat_id, user_id, chat.permissions or ChatPermissions.all_permissions())
            await query.message.delete()
        await query.answer("✅ تم التحقق")
    except TelegramError as exc:
        log.warning("Verification failed: %s", exc)
        await query.answer("تعذر إكمال التحقق", show_alert=True)


async def on_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    change = update.chat_member
    chat_id = change.chat.id
    row = db.chat(chat_id)
    if not row or not row["active"]:
        return
    old, new = change.old_chat_member, change.new_chat_member
    user, actor = new.user, change.from_user
    flags = db.settings(chat_id)["flags"]
    by_other = actor.id not in (user.id, context.bot.id)
    was_in = old.status in ("member", "administrator", "creator", "restricted")

    if new.status == "kicked":
        db.q("INSERT OR REPLACE INTO bans VALUES(?,?,?,?)", chat_id, user.id, user.full_name, time.time())
    elif old.status == "kicked":
        db.q("DELETE FROM bans WHERE chat_id=? AND user_id=?", chat_id, user.id)

    if new.status in ("left", "kicked"):
        db.q("DELETE FROM members WHERE chat_id=? AND user_id=?", chat_id, user.id)
        db.q("DELETE FROM promoted WHERE chat_id=? AND user_id=?", chat_id, user.id)
    else:
        db.q("INSERT OR IGNORE INTO members VALUES(?,?)", chat_id, user.id)

    # join
    if not was_in and new.status == "member":
        if flags.get("antiraid"):
            now = time.monotonic()
            window = _joins[chat_id]
            window.append(now)
            while window and now - window[0] > RAID_WINDOW:
                window.popleft()
            if len(window) > RAID_COUNT:
                try:
                    await context.bot.ban_chat_member(chat_id, user.id)
                    db.bump("raid_blocked")
                except TelegramError as exc:
                    log.warning("Anti-raid ban failed: %s", exc)
                if len(window) == RAID_COUNT + 1:
                    await notify_owner(context, chat_id, "🛡️ تم رصد رشق أعضاء وجاري طرد المنضمين")
                return
        if flags.get("verify") and change.chat.type == ChatType.SUPERGROUP and not user.is_bot:
            try:
                await context.bot.restrict_chat_member(chat_id, user.id, ChatPermissions.no_permissions())
                context.bot_data.setdefault("pending", {})[(chat_id, user.id)] = "group"
                await context.bot.send_message(
                    chat_id, f"{mention(user)}\nاضغط الزر خلال 10 دقائق للتحقق",
                    parse_mode=ParseMode.HTML, reply_markup=verify_keyboard(chat_id, user.id))
                context.application.create_task(expire_verification(
                    context.bot, chat_id, user.id, context.bot_data["pending"], False))
            except TelegramError as exc:
                log.warning("Group verification failed: %s", exc)

    # removals made by an admin
    removed = by_other and was_in and new.status in ("kicked", "left")
    if removed and actor.id != row["owner"] and "flash" in db.settings(chat_id)["locks"]:
        now = time.monotonic()
        window = _removals[(chat_id, actor.id)]
        window.append(now)
        while window and now - window[0] > FLASH_WINDOW:
            window.popleft()
        if len(window) >= FLASH_COUNT:
            window.clear()
            try:
                await context.bot.promote_chat_member(chat_id, actor.id, can_manage_chat=False)
                result = "وتم تنزيله ✅"
            except TelegramError:
                result = "ولم أستطع تنزيله (لم يُرفع عبر البوت) ❗ قم بتنزيله فوراً"
            await notify_owner(context, chat_id, f"🚨 محاولة تفليش من {mention(actor)} {result}")

    if flags.get("n_ban") and new.status == "kicked" and by_other:
        await notify_owner(context, chat_id, f"🚫 {mention(actor)} حظر العضو {mention(user)}",
                           demote_button(chat_id, actor.id))
    if flags.get("n_left") and old.status == "administrator" and new.status in ("left", "kicked"):
        await notify_owner(context, chat_id, f"🚪 غادر المشرف {mention(user)}")
    if flags.get("n_promote") and new.status == "administrator" and old.status != "administrator" and by_other:
        await notify_owner(context, chat_id, f"⭐ {mention(actor)} رفع {mention(user)} مشرفاً",
                           demote_button(chat_id, user.id))


async def on_my_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """The bot itself was added, promoted or removed."""
    change = update.my_chat_member
    chat, new, actor = change.chat, change.new_chat_member, change.from_user
    if chat.type == ChatType.PRIVATE:
        db.q("UPDATE users SET blocked=? WHERE id=?", int(new.status == "kicked"), chat.id)
        return
    if new.status in ("left", "kicked"):
        row = db.chat(chat.id)
        if row:
            db.drop_chat(chat.id)
            try:
                await context.bot.send_message(row["owner"], "عزيزي ، تم طرد البوت من قناتك ومسح بياناتها .")
            except TelegramError:
                pass
        return
    if new.status != "administrator":
        return
    owner = actor.id
    try:
        for member in await context.bot.get_chat_administrators(chat.id):
            if member.status == "creator":
                owner = member.user.id
    except TelegramError:
        pass
    existed = db.chat(chat.id) is not None
    db.add_chat(chat.id, chat.title or str(chat.id), chat.type, owner)
    if not existed:
        try:
            await context.bot.send_message(
                owner, f"<b>✅ تم تفعيل الحماية في {html.escape(chat.title or '')}\nافتح /start ثم قنواتي</b>",
                parse_mode=ParseMode.HTML)
        except TelegramError:
            pass
