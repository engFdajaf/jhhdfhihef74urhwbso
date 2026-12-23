"""Mo Helper - Telegram anti-+18 bot powered by Blue-Eye.

Scans photos posted in groups/channels where the bot is an admin and deletes
explicit content automatically, in under a second on a GPU.
"""

from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
import torch
from PIL import Image
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatType, ParseMode
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    ChatJoinRequestHandler,
    ChatMemberHandler,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

from modeling import BlueEyeClassifier, normalize, preprocess_uint8

# --------------------------------------------------------------------------- config

import config
import db
import owner
import panel
import protection

BOT_TOKEN = config.BOT_TOKEN
HF_TOKEN = config.HF_TOKEN
MODEL_ID = config.MODEL_ID
FORCE_SUB_THROTTLE = config.FORCE_SUB_THROTTLE
SCAN_SIZE = config.SCAN_SIZE
MAX_FRAMES = config.MAX_FRAMES
MAX_CUSTOM_EMOJI = config.MAX_CUSTOM_EMOJI
PRECISION = config.PRECISION.lower()

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
    stream=sys.stdout,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("mo-helper")

# --------------------------------------------------------------------------- Blue-Eye model

MODEL: BlueEyeClassifier | None = None
AUTOCAST: torch.dtype | None = None
EXECUTOR = ThreadPoolExecutor(max_workers=config.SCAN_WORKERS)


def default_device() -> str:
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def load_model() -> None:
    global MODEL, AUTOCAST
    device = default_device()
    if HF_TOKEN:
        os.environ.setdefault("HUGGING_FACE_HUB_TOKEN", HF_TOKEN)
    torch.set_num_threads(int(os.environ.get("TORCH_THREADS", str(os.cpu_count() or 4))))
    log.info("Loading Blue-Eye model (%s) on %s ...", MODEL_ID, device)
    t0 = time.perf_counter()
    MODEL = BlueEyeClassifier.from_pretrained(MODEL_ID, device=device, token=HF_TOKEN or None)
    if PRECISION == "auto":
        AUTOCAST = torch.bfloat16 if device == "cuda" else None
    else:
        AUTOCAST = torch.bfloat16 if PRECISION == "bf16" else None
    if SCAN_SIZE and SCAN_SIZE != 512:
        p = MODEL.config["preprocessing"]
        p["crop_size"] = SCAN_SIZE
        p["resize_shortest_edge"] = round(SCAN_SIZE * 537 / 512)
        log.info("Scan resolution set to %dx%d for sub-second scanning", SCAN_SIZE, SCAN_SIZE)
    log.info("Model ready in %.1fs", time.perf_counter() - t0)


def classify_images(images: list[Image.Image]) -> tuple[str, dict[str, float]]:
    assert MODEL is not None
    dev = next(MODEL.parameters()).device
    arrs = np.stack([preprocess_uint8(img, MODEL.config) for img in images])
    x = normalize(torch.from_numpy(arrs).to(dev), MODEL.config)
    probs = MODEL.predict_proba(x, autocast_dtype=AUTOCAST).cpu().numpy()
    labels = MODEL.labels
    worst = int(probs[:, labels.index("explicit")].argmax())
    return labels[int(probs[worst].argmax())], {c: float(p) for c, p in zip(labels, probs[worst])}


def warmup() -> None:
    t0 = time.perf_counter()
    classify_images([Image.new("RGB", (800, 600), (128, 128, 128))])
    log.info("Warmup scan done in %.3fs", time.perf_counter() - t0)


# --------------------------------------------------------------------------- messages

WELCOME = (
    "<b>~ اهلا بك ، انا بوت لحماية قناتك ✅\n\n"
    "~ استطيع حمايه قناتك من المخربين\n"
    "~ قفل وفتح الوسائط ، وحذف محتوى +18\n\n"
    "~ لتفعيل القناة اضغط الزر في الأسفل</b>\n"
    "<blockquote>ملاحظة : يرجى اعطاء البوت كامل الصلاحيات لضمان عمله بشكل صحيح</blockquote>\n"
    f'<b>Developed by <a href="{config.DEVELOPER_URL}">{config.DEVELOPER_NAME}</a></b>'
)

BANNER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "start_banner.png")


# --------------------------------------------------------------------------- forced subscription

FORCE_SUB_FANCY = (
    '<b>'
    'عذراً {name} <tg-emoji emoji-id="5818856855518061086">😔</tg-emoji>\n'
    'عليـك الإشتـراك فـي القـنوات التالـية أولاً <tg-emoji emoji-id="5818895819461370516">📢</tg-emoji>'
    '</b>'
)

FORCE_SUB_PLAIN = (
    '<b>'
    'عذراً {name} 😔\n'
    'عليـك الإشتـراك فـي القـنوات التالـية أولاً 📢'
    '</b>'
)

FORCE_SUB_OK = '<b>✅ تـم التـحـقـق بـنـجـاح\nأهلاً بك! أرسل /start للبدء</b>'


async def is_subscribed(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    if not db.cfg("force_sub") or user_id in owner.owners():
        return True
    for channel in db.cfg("force_sub_channels"):
        try:
            member = await context.bot.get_chat_member(channel, user_id)
            if member.status not in ("member", "administrator", "creator") and not (
                member.status == "restricted" and getattr(member, "is_member", False)
            ):
                return False
        except TelegramError as exc:
            log.warning("Force-sub check failed for %s: %s", channel, exc)
            return False
    return True


async def channel_title(context: ContextTypes.DEFAULT_TYPE, channel: str) -> str:
    titles = context.bot_data.setdefault("fs_titles", {})
    stamps = context.bot_data.setdefault("fs_title_ts", {})
    now = time.monotonic()
    if channel not in titles or now - stamps.get(channel, 0) > 300:
        try:
            chat = await context.bot.get_chat(channel)
            titles[channel] = chat.title or channel
        except TelegramError as exc:
            log.warning("Could not fetch title for %s: %s", channel, exc)
            titles.setdefault(channel, channel.lstrip("@"))
        stamps[channel] = now
    return titles[channel]


async def force_sub_keyboard(context: ContextTypes.DEFAULT_TYPE) -> InlineKeyboardMarkup:
    rows = []
    for channel in db.cfg("force_sub_channels"):
        title = await channel_title(context, channel)
        rows.append([InlineKeyboardButton(title, url=f"https://t.me/{channel.lstrip('@')}", style="danger")])
    rows.append([InlineKeyboardButton("verification", callback_data="force_sub_check", style="success")])
    return InlineKeyboardMarkup(rows)


async def force_sub_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or message.chat.type != ChatType.PRIVATE:
        return
    user = message.from_user
    if user is None or user.is_bot:
        return
    if await is_subscribed(context, user.id):
        return
    now = time.monotonic()
    stamps = context.bot_data.setdefault("fs_notice_ts", {})
    if now - stamps.get(user.id, 0) >= FORCE_SUB_THROTTLE:
        stamps[user.id] = now
        name = user.full_name or ("@" + user.username if user.username else "صديقي")
        keyboard = await force_sub_keyboard(context)
        for text in (FORCE_SUB_FANCY, FORCE_SUB_PLAIN):
            try:
                await message.reply_text(
                    text.format(name=html.escape(name)),
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboard,
                )
                break
            except BadRequest as exc:
                log.warning("Force-sub notice rejected (%s), trying fallback", exc)
    raise ApplicationHandlerStop


async def on_force_sub_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if await is_subscribed(context, query.from_user.id):
        try:
            await query.edit_message_text(FORCE_SUB_OK, parse_mode=ParseMode.HTML)
        except TelegramError:
            pass
        await query.answer("✅ تم التحقق من الاشتراك بنجاح")
        await send_welcome(update, context)
    else:
        await query.answer("⚠️ لم يتم العثور على اشتراكك، اشترك في القناة أولاً ثم اضغط verification", show_alert=True)


async def send_welcome(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    keyboard = panel.home_keyboard(context.bot_data.get("username", ""))
    extra = db.cfg("welcome_extra")
    welcome = WELCOME + ("\n\n" + html.escape(extra) if extra else "")
    for text in (welcome,):
        if os.path.isfile(BANNER_PATH):
            try:
                with open(BANNER_PATH, "rb") as photo:
                    await message.reply_photo(
                        photo,
                        caption=text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=keyboard,
                        has_spoiler=True,
                    )
                return
            except BadRequest as exc:
                log.warning("Welcome photo rejected (%s), trying fallback", exc)
            except TelegramError:
                log.exception("Failed to send welcome photo")
        try:
            await message.reply_text(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
                disable_web_page_preview=True,
            )
            return
        except BadRequest as exc:
            log.warning("Welcome message rejected (%s), trying fallback", exc)


async def private_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Runs first: global ban, maintenance mode and the user registry."""
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None or chat.type != ChatType.PRIVATE or user.id in owner.owners():
        return
    if user.id in db.cfg("banned_users"):
        raise ApplicationHandlerStop
    if db.cfg("maintenance"):
        if update.callback_query:
            await update.callback_query.answer("🛠 البوت في الصيانة حالياً", show_alert=True)
        elif update.message:
            await update.message.reply_text("🛠 البوت في الصيانة حالياً ، حاول لاحقاً")
        raise ApplicationHandlerStop


async def track_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None or chat.type != ChatType.PRIVATE or user.is_bot:
        return
    if db.touch_user(user.id, user.full_name, user.username) and db.cfg("notify_new_users"):
        for admin in owner.owners():
            try:
                await context.bot.send_message(admin, f"👤 مستخدم جديد : {user.full_name} ({user.id})")
            except TelegramError:
                pass


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("await", None)
    await send_welcome(update, context)


# --------------------------------------------------------------------------- scanning

NOTICE_FANCY = (
    '<b>'
    '<tg-emoji emoji-id="5818795828327751384">⚠️</tg-emoji> تـم اكتشاف محتوى +18\n\n'
    '<tg-emoji emoji-id="5819175718185082847">👤</tg-emoji> المرسل ⇜ <a href="{link}">{name}</a>\n'
    '<tg-emoji emoji-id="5819175718185082847">🆔</tg-emoji> أيديه ⇜ {uid}\n\n'
    '<tg-emoji emoji-id="5818703606789971323">🗑️</tg-emoji> تـم حـذف الرسـالة'
    '</b>'
)

NOTICE_PLAIN = (
    '<b>'
    '⚠️ تـم اكتشاف محتوى +18\n\n'
    '👤 المرسل ⇜ <a href="{link}">{name}</a>\n'
    '🆔 أيديه ⇜ {uid}\n\n'
    '🗑️ تـم حـذف الرسـالة'
    '</b>'
)


BAN_SUCCESS_FANCY = (
    '<b>'
    '<tg-emoji emoji-id="5818856855518061086">🚫</tg-emoji> نـظراً لـ تكـرار المخـالفة\n'
    '<tg-emoji emoji-id="5818856855518061086">🚫</tg-emoji> تـم طرد المسـتخـدم <a href="{link}">{name}</a> بـنجـاح\n\n'
    '<a href="https://t.me/{bot_user}">{bot_name}</a> • <a href="{channel_url}">{channel_name}</a>'
    ' <tg-emoji emoji-id="5819142320519390200">✨</tg-emoji>'
    '</b>'
)

BAN_SUCCESS_PLAIN = (
    '<b>'
    '🚫 نـظراً لـ تكـرار المخـالفة\n'
    '🚫 تـم طرد المسـتخـدم <a href="{link}">{name}</a> بـنجـاح\n\n'
    '<a href="https://t.me/{bot_user}">{bot_name}</a> • <a href="{channel_url}">{channel_name}</a> ✨'
    '</b>'
)

BAN_FAIL_FANCY = (
    '<b>'
    '<tg-emoji emoji-id="5818856855518061086">🚫</tg-emoji> لـم أستـطع طـرد هـذا المستـخدم\n'
    '<tg-emoji emoji-id="5818745362462023511">❗</tg-emoji> السبـب ⇜ {reason}'
    '</b>'
)

BAN_FAIL_PLAIN = (
    '<b>'
    '🚫 لـم أستـطع طـرد هـذا المستـخدم\n'
    '❗ السبـب ⇜ {reason}'
    '</b>'
)

VIOLATIONS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "violations.json")
VIOLATIONS: dict[str, dict[str, int]] = {}


def load_violations() -> None:
    global VIOLATIONS
    try:
        with open(VIOLATIONS_PATH, encoding="utf-8") as f:
            VIOLATIONS = json.load(f)
    except (OSError, ValueError):
        VIOLATIONS = {}


def save_violations() -> None:
    try:
        with open(VIOLATIONS_PATH, "w", encoding="utf-8") as f:
            json.dump(VIOLATIONS, f)
    except OSError:
        log.exception("Could not save violations")


def record_violation(chat_id: int, user_id: int) -> int:
    chat = VIOLATIONS.setdefault(str(chat_id), {})
    key = str(user_id)
    chat[key] = chat.get(key, 0) + 1
    save_violations()
    return chat[key]


def clear_violations(chat_id: int, user_id: int) -> None:
    if VIOLATIONS.get(str(chat_id), {}).pop(str(user_id), None) is not None:
        save_violations()


def ban_failure_reason(exc: TelegramError) -> str:
    text = str(exc).lower()
    if "administrator" in text or "creator" in text or "owner" in text:
        return "المستخدم مالك أو مشرف ولا يمكن طرد المدراء"
    if "rights" in text or "permission" in text or "not enough" in text or "admin_required" in text:
        return "ليس لدي صلاحية حظر المستخدمين في هذه المحادثة"
    return "ليس لدي صلاحية طرد هذا المستخدم"


async def send_notice(chat_id: int, context: ContextTypes.DEFAULT_TYPE, sender_name: str, sender_id) -> None:
    if not db.cfg("notice"):
        return
    fields = {
        "name": html.escape(sender_name or "Unknown"),
        "uid": sender_id,
        "link": f"tg://user?id={sender_id}",
    }
    notice = None
    for text in (NOTICE_FANCY, NOTICE_PLAIN):
        try:
            notice = await context.bot.send_message(chat_id, text.format(**fields), parse_mode=ParseMode.HTML)
            break
        except BadRequest as exc:
            log.warning("Notice rejected (%s), trying fallback", exc)
        except TelegramError:
            return
    if notice is None:
        return
    try:
        await asyncio.sleep(db.cfg("notice_seconds"))
        await notice.delete()
    except TelegramError:
        pass


async def download_bytes(file_id: str, context: ContextTypes.DEFAULT_TYPE) -> bytes:
    tg_file = await context.bot.get_file(file_id)
    buf = io.BytesIO()
    await tg_file.download_to_memory(buf)
    return buf.getvalue()


def video_frames(data: bytes, suffix: str, count: int) -> list[Image.Image]:
    fd, path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            return []
        try:
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
            targets = sorted({min(total - 1, int(total * (i + 0.5) / count)) for i in range(count)})
            frames = []
            for target in targets:
                cap.set(cv2.CAP_PROP_POS_FRAMES, target)
                ok, frame = cap.read()
                if ok and frame is not None:
                    frames.append(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
            return frames
        finally:
            cap.release()
    finally:
        os.remove(path)


async def sticker_images(sticker, context: ContextTypes.DEFAULT_TYPE) -> list[Image.Image]:
    if sticker.is_video:
        data = await download_bytes(sticker.file_id, context)
        return video_frames(data, ".webm", MAX_FRAMES)
    if sticker.is_animated:
        if sticker.thumbnail is None:
            return []
        data = await download_bytes(sticker.thumbnail.file_id, context)
        return [Image.open(io.BytesIO(data)).convert("RGB")]
    data = await download_bytes(sticker.file_id, context)
    return [Image.open(io.BytesIO(data)).convert("RGB")]


def custom_emoji_ids(message) -> list[str]:
    entities = list(message.entities or []) + list(message.caption_entities or [])
    return [e.custom_emoji_id for e in entities if e.type == "custom_emoji" and e.custom_emoji_id]


async def collect_images(message, context: ContextTypes.DEFAULT_TYPE) -> list[Image.Image]:
    if message.photo:
        photo = max(message.photo, key=lambda p: (p.width or 0) * (p.height or 0))
        data = await download_bytes(photo.file_id, context)
        return [Image.open(io.BytesIO(data)).convert("RGB")]
    if message.sticker:
        return await sticker_images(message.sticker, context)
    if message.animation:
        data = await download_bytes(message.animation.file_id, context)
        return video_frames(data, ".mp4", MAX_FRAMES)
    emoji_ids = custom_emoji_ids(message)
    if emoji_ids:
        stickers = await context.bot.get_custom_emoji_stickers(emoji_ids[:MAX_CUSTOM_EMOJI])
        images = []
        for sticker in stickers:
            images += await sticker_images(sticker, context)
        return images[:MAX_FRAMES]
    return []


async def send_ban_messages(chat_id: int, context: ContextTypes.DEFAULT_TYPE,
                            fancy: str, plain: str, fields: dict) -> None:
    for text in (fancy, plain):
        try:
            await context.bot.send_message(chat_id, text.format(**fields), parse_mode=ParseMode.HTML)
            return
        except BadRequest as exc:
            log.warning("Ban message rejected (%s), trying fallback", exc)
        except TelegramError:
            return


async def handle_ban(chat_id: int, context: ContextTypes.DEFAULT_TYPE, sender_name: str, sender_id: int) -> None:
    try:
        await context.bot.ban_chat_member(chat_id, sender_id)
    except TelegramError as exc:
        reason = ban_failure_reason(exc)
        log.warning("Could not ban user %s in %s: %s", sender_id, chat_id, exc)
        fields = {"reason": html.escape(reason)}
        await send_ban_messages(chat_id, context, BAN_FAIL_FANCY, BAN_FAIL_PLAIN, fields)
        return
    clear_violations(chat_id, sender_id)
    log.info("Banned user %s in chat %s after repeated violations", sender_id, chat_id)
    fields = {
        "name": html.escape(sender_name),
        "link": f"tg://user?id={sender_id}",
        "bot_user": context.bot_data.get("username", "MoHelper_1Bot"),
        "bot_name": config.BOT_NAME,
        "channel_name": config.CHANNEL_NAME,
        "channel_url": config.CHANNEL_URL,
    }
    await send_ban_messages(chat_id, context, BAN_SUCCESS_FANCY, BAN_SUCCESS_PLAIN, fields)


async def on_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or MODEL is None:
        return
    if not (message.photo or message.sticker or message.animation or custom_emoji_ids(message)):
        return
    if not db.cfg("nsfw_enabled") or not db.settings(message.chat_id)["flags"].get("nsfw", True):
        return
    t0 = time.perf_counter()
    try:
        images = await collect_images(message, context)
    except TelegramError:
        log.exception("Failed to download media")
        return
    if not images:
        log.info("chat=%s media type not scannable, skipped", message.chat_id)
        return
    loop = asyncio.get_running_loop()
    try:
        label, probs = await loop.run_in_executor(EXECUTOR, classify_images, images)
    except Exception:
        log.exception("Classification failed")
        return
    log.info(
        "chat=%s scan=%.3fs frames=%d label=%s (explicit=%.3f suggestive=%.3f safe=%.3f)",
        message.chat_id, time.perf_counter() - t0, len(images), label,
        probs["explicit"], probs["suggestive"], probs["safe"],
    )
    db.bump("scanned")
    should_delete = label == "explicit" or (db.cfg("delete_suggestive") and label == "suggestive")
    if not should_delete:
        return
    try:
        await message.delete()
    except (Forbidden, BadRequest) as exc:
        log.warning("Could not delete message in %s: %s", message.chat_id, exc)
        return
    db.bump("nsfw_deleted")
    user = message.from_user
    if user is None:
        sender_name = message.chat.title or "Unknown"
        sender_id = message.chat.id
        asyncio.create_task(send_notice(message.chat_id, context, sender_name, sender_id))
        return
    sender_name = user.full_name or ("@" + user.username if user.username else "Unknown")
    sender_id = user.id
    count = record_violation(message.chat_id, sender_id)
    log.info("chat=%s user=%s violation #%d", message.chat_id, sender_id, count)
    if count >= db.cfg("ban_threshold"):
        asyncio.create_task(handle_ban(message.chat_id, context, sender_name, sender_id))
    else:
        asyncio.create_task(send_notice(message.chat_id, context, sender_name, sender_id))


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Unhandled error while processing update", exc_info=context.error)


# --------------------------------------------------------------------------- startup

async def post_init(app: Application) -> None:
    me = await app.bot.get_me()
    app.bot_data["username"] = me.username
    await app.bot.set_my_commands([BotCommand("start", "Start")])
    log.info("Bot @%s is ready", me.username)


def register_handlers(app: Application) -> None:
    private = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE
    # group -3: bans and maintenance (messages and buttons), -2: user registry, -1: forced subscription
    app.add_handler(MessageHandler(private, private_gate), group=-3)
    app.add_handler(CallbackQueryHandler(private_gate), group=-3)
    app.add_handler(MessageHandler(private, track_user), group=-2)
    app.add_handler(MessageHandler(private, force_sub_gate), group=-1)

    # group 0: menus and pending input
    app.add_handler(CommandHandler("start", cmd_start, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("admin", owner.cmd_admin, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_force_sub_check, pattern="^force_sub_check$"))
    app.add_handler(CallbackQueryHandler(panel.on_user_callback, pattern="^u:"))
    app.add_handler(CallbackQueryHandler(panel.on_chat_callback, pattern=r"^c:-?\d+:"))
    app.add_handler(CallbackQueryHandler(owner.on_owner_callback, pattern="^o:"))
    app.add_handler(CallbackQueryHandler(protection.on_verify, pattern="^verify:"))
    app.add_handler(ChatMemberHandler(protection.on_my_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(protection.on_member, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(ChatJoinRequestHandler(protection.on_join_request))

    # groups 1-2: owner input, then promote input (each acts only when it is waiting)
    app.add_handler(MessageHandler(private & ~filters.COMMAND, owner.on_owner_input), group=1)
    app.add_handler(MessageHandler(private & ~filters.COMMAND, panel.on_promote_input), group=2)

    # group 3: locks in channels/groups, group 4: +18 scan
    app.add_handler(MessageHandler(~filters.ChatType.PRIVATE, protection.on_guard), group=3)
    app.add_handler(MessageHandler(filters.PHOTO | filters.ANIMATION | filters.Sticker.ALL
                                   | (filters.TEXT & ~filters.COMMAND), on_media), group=4)


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing: put it in config.py")
    load_violations()
    load_model()
    warmup()
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )
    register_handlers(app)
    app.add_error_handler(on_error)
    log.info("Mo Helper is polling...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
