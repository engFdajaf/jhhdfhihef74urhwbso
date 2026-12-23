"""Developer control panel (/admin). Only the ids in config.OWNER_ID can use it."""

from __future__ import annotations

import asyncio
import html
import io
import logging
import os
import platform
import sqlite3
import tempfile
import time

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup, Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import ApplicationHandlerStop, ContextTypes

import config
import db
from panel import back, edit, mark

log = logging.getLogger("mo-helper.owner")
STARTED = time.time()


def owners() -> set[int]:
    return set(config.OWNER_ID)


TOGGLES = {
    "nsfw_enabled": "فحص +18", "delete_suggestive": "حذف الموحي",
    "notice": "رسالة التحذير", "force_sub": "الاشتراك الإجباري",
    "maintenance": "وضع الصيانة", "notify_new_users": "إشعار المستخدم الجديد",
}
NUMBERS = {"ban_threshold": ("مخالفات قبل الطرد", [1, 2, 3, 5, 10]),
           "notice_seconds": ("ثواني التحذير", [5, 15, 30, 60])}
PROMPTS = {
    "bc_users": "ارسل رسالة الإذاعة للمستخدمين (أي نوع)",
    "bc_chats": "ارسل رسالة الإذاعة للقنوات والمجموعات (أي نوع)",
    "gban": "ارسل ايدي المستخدم لحظره من البوت",
    "gunban": "ارسل ايدي المستخدم لإلغاء حظره",
    "fs_add": "ارسل يوزر القناة مثل @channel (ارفع البوت مشرفاً فيها أولاً)",
    "source": "ارسل : اسم الزر | https://t.me/...",
    "welcome": "ارسل نصاً يضاف لرسالة الترحيب (أو - لمسحه)",
}


def main_menu():
    rows = [
        [Btn("📊 الإحصائيات", callback_data="o:stats", style="primary"),
         Btn("🖥 حالة النظام", callback_data="o:system", style="primary")],
        [Btn("📣 إذاعة للمستخدمين", callback_data="o:ask:bc_users"),
         Btn("📢 إذاعة للقنوات", callback_data="o:ask:bc_chats")],
        [Btn("⚙️ الأنظمة", callback_data="o:sys", style="success"),
         Btn("🔗 الاشتراك الإجباري", callback_data="o:fs", style="success")],
        [Btn("📋 القنوات", callback_data="o:chats:0"), Btn("👤 المستخدمين", callback_data="o:users")],
        [Btn("🚫 حظر", callback_data="o:ask:gban", style="danger"),
         Btn("♻️ إلغاء حظر", callback_data="o:ask:gunban")],
        [Btn("✏️ نص الترحيب", callback_data="o:ask:welcome"), Btn("🔘 زر القناة", callback_data="o:ask:source")],
        [Btn("💾 نسخة احتياطية", callback_data="o:backup", style="primary")],
    ]
    return "<b>~ لوحة تحكم المطوّر</b>", Markup(rows)


def systems_menu():
    rows = [[Btn(f"{label} {mark(db.cfg(key))}", callback_data=f"o:toggle:{key}")] for key, label in TOGGLES.items()]
    for key, (label, _) in NUMBERS.items():
        rows.append([Btn(f"{label} : {db.cfg(key)}", callback_data=f"o:cycle:{key}")])
    rows.append(back("o:menu"))
    return "<b>الأنظمة العامة</b>", Markup(rows)


def fs_menu():
    rows = [[Btn(f"❌ {c}", callback_data=f"o:fsdel:{c}")] for c in db.cfg("force_sub_channels")]
    rows.append([Btn("➕ إضافة قناة", callback_data="o:ask:fs_add", style="success")])
    rows.append(back("o:menu"))
    return "<b>قنوات الاشتراك الإجباري</b> (اضغط للحذف)", Markup(rows)


def chats_menu(page: int):
    rows = db.q("SELECT * FROM chats ORDER BY title LIMIT 9 OFFSET ?", page * 8)
    buttons = [[Btn(f"🚪 {r['title']}", callback_data=f"o:askleave:{r['id']}")] for r in rows[:8]]
    nav = []
    if page:
        nav.append(Btn("السابق", callback_data=f"o:chats:{page - 1}"))
    if len(rows) > 8:
        nav.append(Btn("التالي", callback_data=f"o:chats:{page + 1}"))
    return "<b>القنوات</b> (اضغط لمغادرة قناة)", Markup(buttons + ([nav] if nav else []) + [back("o:menu")])


def stats_text() -> str:
    count = lambda sql: db.one(sql)[0]
    return (
        "<b>📊 الإحصائيات</b>\n\n"
        f"المستخدمين : {count('SELECT COUNT(*) FROM users')}\n"
        f"حظروا البوت : {count('SELECT COUNT(*) FROM users WHERE blocked=1')}\n"
        f"القنوات : {count("SELECT COUNT(*) FROM chats WHERE type='channel'")}\n"
        f"المجموعات : {count("SELECT COUNT(*) FROM chats WHERE type<>'channel'")}\n"
        f"صور مفحوصة : {db.stat('scanned')}\n"
        f"محذوف +18 : {db.stat('nsfw_deleted')}\n"
        f"محذوف بالقفل : {db.stat('locked_deleted')}\n"
        f"رشق تم صده : {db.stat('raid_blocked')}\n"
        f"محظورين من البوت : {len(db.cfg('banned_users'))}"
    )


def system_text() -> str:
    up = int(time.time() - STARTED)
    size = os.path.getsize(db.PATH) / 1024 if os.path.exists(db.PATH) else 0
    return (f"<b>🖥 حالة النظام</b>\n\nمدة التشغيل : {up // 3600}س {up % 3600 // 60}د\n"
            f"Python : {platform.python_version()}\nالنظام : {platform.system()}\n"
            f"الأنوية : {os.cpu_count()}\nقاعدة البيانات : {size:.0f} KB")


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user.id not in owners():
        return
    context.user_data.pop("await", None)
    text, keyboard = main_menu()
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def send_backup(bot, user_id: int) -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "mohelper-backup.db")
        target = sqlite3.connect(path)
        db.conn().backup(target)
        target.close()
        with open(path, "rb") as f:
            await bot.send_document(user_id, io.BytesIO(f.read()), filename="mohelper-backup.db")


async def broadcast(context, admin_id: int, targets: list[int], from_chat: int, message_id: int) -> None:
    sent = failed = 0
    for target in targets:
        for _ in range(2):
            try:
                await context.bot.copy_message(target, from_chat, message_id)
                sent += 1
                break
            except RetryAfter as exc:
                await asyncio.sleep(float(getattr(exc.retry_after, "total_seconds", lambda: exc.retry_after)()) + 1)
            except Forbidden:
                db.q("UPDATE users SET blocked=1 WHERE id=?", target)
                failed += 1
                break
            except TelegramError:
                failed += 1
                break
        else:
            failed += 1
        await asyncio.sleep(0.05)
    await context.bot.send_message(admin_id, f"📣 انتهت الإذاعة\nنجح : {sent}\nفشل : {failed}")


async def on_owner_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id not in owners():
        await query.answer("غير مسموح", show_alert=True)
        return
    _, action, *args = query.data.split(":")
    arg = args[0] if args else ""
    context.user_data.pop("await", None)
    view = None
    if action == "menu":
        view = main_menu()
    elif action == "stats":
        view = (stats_text(), Markup([back("o:menu")]))
    elif action == "system":
        view = (system_text(), Markup([back("o:menu")]))
    elif action == "sys":
        view = systems_menu()
    elif action == "toggle" and arg in TOGGLES:
        db.set_cfg(arg, not db.cfg(arg))
        view = systems_menu()
    elif action == "cycle" and arg in NUMBERS:
        choices = NUMBERS[arg][1]
        current = db.cfg(arg)
        db.set_cfg(arg, choices[(choices.index(current) + 1) % len(choices)] if current in choices else choices[0])
        view = systems_menu()
    elif action == "fs":
        view = fs_menu()
    elif action == "fsdel":
        db.set_cfg("force_sub_channels", [c for c in db.cfg("force_sub_channels") if c != arg])
        view = fs_menu()
    elif action == "chats":
        view = chats_menu(int(arg or 0))
    elif action == "users":
        rows = db.q("SELECT * FROM users ORDER BY seen DESC LIMIT 20")
        lines = [f"<code>{r['id']}</code> {html.escape(r['name'] or '')}" for r in rows]
        view = ("<b>آخر 20 مستخدم</b>\n\n" + "\n".join(lines), Markup([back("o:menu")]))
    elif action == "askleave":
        view = ("تأكيد مغادرة البوت للقناة ومسح إعداداتها ؟", Markup(
            [[Btn("تأكيد", callback_data=f"o:leave:{int(arg)}", style="danger"),
              Btn("الغاء", callback_data="o:chats:0")]]))
    elif action == "leave":
        try:
            await context.bot.leave_chat(int(arg))
        except TelegramError as exc:
            log.warning("Leave failed: %s", exc)
        db.drop_chat(int(arg))
        view = chats_menu(0)
    elif action == "backup":
        await send_backup(context.bot, query.from_user.id)
    elif action == "ask" and arg in PROMPTS:
        context.user_data["await"] = ("owner", arg)
        view = (PROMPTS[arg], Markup([back("o:menu")]))
    elif action == "send":
        pending = context.user_data.pop("broadcast", None)
        if not pending:
            await query.answer("لا توجد إذاعة معلقة", show_alert=True)
            return
        kind, from_chat, message_id = pending
        sql = "SELECT id FROM users WHERE blocked=0" if kind == "bc_users" else "SELECT id FROM chats WHERE active=1"
        targets = [r[0] for r in db.q(sql)]
        context.application.create_task(
            broadcast(context, query.from_user.id, targets, from_chat, message_id))
        view = (f"جاري الإرسال إلى {len(targets)} ..", Markup([back("o:menu")]))
    if view:
        await edit(query, *view)
    await query.answer()


async def on_owner_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    waiting = context.user_data.get("await")
    message = update.effective_message
    if not waiting or waiting[0] != "owner" or message.from_user.id not in owners():
        return
    kind = waiting[1]
    text = (message.text or "").strip()
    reply, keyboard = "✅ تم", Markup([back("o:menu")])
    if kind in ("bc_users", "bc_chats"):
        context.user_data["broadcast"] = (kind, message.chat_id, message.message_id)
        reply = "تأكيد إرسال هذه الرسالة ؟"
        keyboard = Markup([[Btn("إرسال", callback_data="o:send", style="success"),
                            Btn("الغاء", callback_data="o:menu", style="danger")]])
    elif kind in ("gban", "gunban"):
        if not text.isdigit():
            reply = "❗ ارسل ايدي رقمي"
        elif int(text) in owners():
            reply = "❗ لا يمكن حظر المطوّر"
        else:
            banned = set(db.cfg("banned_users"))
            banned = banned | {int(text)} if kind == "gban" else banned - {int(text)}
            db.set_cfg("banned_users", sorted(banned))
    elif kind == "fs_add":
        if not text.startswith("@") or ":" in text or len(text) > 33:
            reply = "❗ ارسل يوزر يبدأ بـ @"
        else:
            db.set_cfg("force_sub_channels", sorted(set(db.cfg("force_sub_channels")) | {text}))
    elif kind == "source":
        label, _, url = text.partition("|")
        if not label.strip() or not url.strip().startswith("https://"):
            reply = "❗ الصيغة : اسم الزر | https://..."
        else:
            db.set_cfg("source_label", label.strip())
            db.set_cfg("source_url", url.strip())
    elif kind == "welcome":
        db.set_cfg("welcome_extra", "" if text == "-" else text[:300])
    context.user_data.pop("await", None)
    await message.reply_text(reply, reply_markup=keyboard)
    raise ApplicationHandlerStop
