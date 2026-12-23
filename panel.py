"""Private-chat menus for channel owners: help, my channels, locks, toggles, admins, bans, cleanup."""

from __future__ import annotations

import asyncio
import html
import logging

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup, Update
from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError
from telegram.ext import ApplicationHandlerStop, ContextTypes

import db
from protection import FLAGS, LOCKS, RECOMMENDED

log = logging.getLogger("mo-helper.panel")

ADMIN_RIGHTS = "post_messages+edit_messages+delete_messages+restrict_members+invite_users+promote_members+change_info+pin_messages"

# Rights the owner can tick when promoting through the bot.
RIGHTS = {
    "can_post_messages": "نشر", "can_edit_messages": "تعديل",
    "can_delete_messages": "حذف", "can_invite_users": "دعوة",
    "can_restrict_members": "حظر", "can_change_info": "تغيير المعلومات",
    "can_pin_messages": "تثبيت", "can_promote_members": "رفع مشرفين",
}
CHANNEL_ONLY = ("can_post_messages", "can_edit_messages")

HELP = (
    "<b>~ مركز المساعدة ✅</b>\n\nشرح مختصر لأهم مزايا البوت :\n\n"
    "<b>❶ رفع البوت وتفعيل الحماية</b>\n<blockquote>اضغط \"رفع البوت مشرف\" وأعطه كامل الصلاحيات، ستصلك رسالة تفعيل تلقائياً .</blockquote>\n"
    "<b>❷ التفعيل والتعطيل</b>\n<blockquote>من \"قنواتي\" تفعّل أو تعطّل البوت وإشعاراته بضغطة واحدة .</blockquote>\n"
    "<b>❸ القفل والفتح</b>\n<blockquote>اقفل الصور، الفيديو، الروابط، التوجيه، الوسوم وغيرها . أو اكتب في القناة : قفل الصور</blockquote>\n"
    "<b>❹ إدارة المشرفين</b>\n<blockquote>رفع أو تنزيل مشرف بالصلاحيات التي تحددها .</blockquote>\n"
    "<b>❺ إدارة المحظورين</b>\n<blockquote>قائمة من تم حظرهم منذ إضافة البوت مع إلغاء الحظر عن الجميع .</blockquote>\n"
    "<b>❻ حماية +18</b>\n<blockquote>فحص الصور والملصقات والمتحركات وحذف المخالف تلقائياً .</blockquote>"
)


def mark(on: bool) -> str:
    return "✅" if on else "❌"


def back(data: str) -> list:
    return [Btn("رجوع ⊗", callback_data=data, style="danger")]


def source_row() -> list:
    return [Btn(db.cfg("source_label"), url=db.cfg("source_url"), style="primary")]


def home_keyboard(bot_username: str) -> Markup:
    return Markup([
        [Btn("- رفع البوت مشرف 📢", url=f"https://t.me/{bot_username}?startchannel&admin={ADMIN_RIGHTS}", style="primary")],
        [Btn("➕ إضافة لمجموعة", url=f"https://t.me/{bot_username}?startgroup&admin={ADMIN_RIGHTS}", style="success")],
        [Btn("قنواتي", callback_data="u:chats"), Btn("مساعدة", callback_data="u:help")],
        source_row(),
    ])


async def edit(query, text: str, keyboard: Markup) -> None:
    """Edit in place; the welcome is a photo, which can't become a long text, so send a new message."""
    try:
        if query.message.photo:
            await query.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard,
                                           disable_web_page_preview=True)
        else:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard,
                                          disable_web_page_preview=True)
    except TelegramError as exc:
        if "not modified" not in str(exc).lower():
            log.warning("Menu update failed: %s", exc)


async def is_creator(context, chat_id: int, user_id: int) -> bool:
    """Checked live on every action: only the chat's creator controls it."""
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
    except TelegramError:
        return False
    return member.status == "creator"


def chat_menu(chat_id: int):
    row = db.chat(chat_id)
    p = f"c:{chat_id}:"
    text = f"<b>~ قناتك المضافه : {html.escape(row['title'])}</b>\n\n~ ما الذي تريد التحكم به ؟ اختر القسم"
    keyboard = Markup([
        [Btn("القفل والفتح 🔒", callback_data=p + "locks", style="primary"),
         Btn("التفعيل والتعطيل", callback_data=p + "flags", style="primary")],
        [Btn("مسح رسائل", callback_data=p + "purge", style="primary"),
         Btn("تنظيف الاعضاء", callback_data=p + "clean", style="primary")],
        [Btn("اداره المشرفين 👥", callback_data=p + "admins", style="primary")],
        [Btn("الحماية الفائقة 🛡️", callback_data=p + "max", style="success")],
        [Btn(f"البوت : {'مفعّل ✅' if row['active'] else 'معطّل ❌'}", callback_data=p + "power")],
        [Btn("فصل القناة من البوت", callback_data=p + "unlink", style="danger")],
        back("u:chats"),
    ])
    return text, keyboard


def locks_menu(chat_id: int):
    locked = set(db.settings(chat_id)["locks"])
    buttons = [Btn(f"{label} {mark(key not in locked)}", callback_data=f"c:{chat_id}:lock:{key}")
               for key, label in LOCKS.items()]
    rows = [buttons[i:i + 2][::-1] for i in range(0, len(buttons), 2)]
    rows.append([Btn("قفل الكل", callback_data=f"c:{chat_id}:lockall", style="danger"),
                 Btn("فتح الكل", callback_data=f"c:{chat_id}:openall", style="success")])
    rows.append(back(f"c:{chat_id}:menu"))
    tips = "\n".join(f"{i}- {LOCKS[k]}" for i, k in enumerate(RECOMMENDED, 1))
    text = f"<b>القفل والفتح</b>\n\n✅ = مفتوح\n❌ = مقفول\n\n<blockquote>للحماية القصوى اقفل :\n{tips}</blockquote>"
    return text, Markup(rows)


def flags_menu(chat_id: int):
    flags = db.settings(chat_id)["flags"]
    rows = [[Btn(f"{label} {mark(flags.get(key))}", callback_data=f"c:{chat_id}:flag:{key}")]
            for key, label in FLAGS.items()]
    rows.append(back(f"c:{chat_id}:menu"))
    text = ("<b>~ قسم التفعيل والتعطيل</b>\n\n✅ = مفعل\n❌ = معطل\n\n<blockquote expandable>"
            "منع الرشق : طرد المنضمين عند دخول أعداد كبيرة فجأة\n"
            "التحقق : في المجموعات زر تحقق للعضو الجديد، وفي القنوات يعمل مع روابط \"طلب الانضمام\""
            "</blockquote>")
    return text, Markup(rows)


def admins_menu(chat_id: int):
    p = f"c:{chat_id}:"
    text = ("<b>قسم اداره المشرفين</b>\n\n<blockquote>يمكنك رفع أو تنزيل مشرف بالصلاحيات التي تريدها .</blockquote>\n"
            "<blockquote>البوت يستطيع تنزيل المشرفين الذين رفعهم هو فقط .</blockquote>")
    return text, Markup([
        [Btn("رفع مشرف", callback_data=p + "promote", style="primary"),
         Btn("تنزيل مشرف", callback_data=p + "demotelist", style="primary")],
        [Btn("عرض المشرفين 👥", callback_data=p + "listadmins", style="primary"),
         Btn("عرض المحظورين 👥", callback_data=p + "bans", style="primary")],
        [Btn("طرد الحسابات المحذوفه", callback_data=p + "clean", style="danger")],
        back(p + "menu"),
    ])


def rights_menu(context, chat_id: int, user_id: int):
    chosen = context.user_data.setdefault("rights", {"can_delete_messages", "can_invite_users"})
    channel = db.chat(chat_id)["type"] == "channel"
    buttons = [Btn(f"{label} {mark(key in chosen)}", callback_data=f"c:{chat_id}:right:{user_id}:{key}")
               for key, label in RIGHTS.items() if channel or key not in CHANNEL_ONLY]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([Btn("تأكيد الرفع", callback_data=f"c:{chat_id}:dopromote:{user_id}", style="success")])
    rows.append(back(f"c:{chat_id}:admins"))
    return f"<b>اختر صلاحيات المشرف</b> <code>{user_id}</code>", Markup(rows)


# ---------------------------------------------------------------- long jobs

async def clean_deleted(context, chat_id: int, user_id: int) -> None:
    """The Bot API can't list members, so only members seen joining since the bot was added are checked."""
    removed = 0
    ids = [r["user_id"] for r in db.q("SELECT user_id FROM members WHERE chat_id=?", chat_id)]
    for member_id in ids:
        try:
            member = await context.bot.get_chat_member(chat_id, member_id)
            if member.status == "member" and not member.user.first_name:
                await context.bot.ban_chat_member(chat_id, member_id)
                await context.bot.unban_chat_member(chat_id, member_id, only_if_banned=True)
                removed += 1
        except RetryAfter as exc:
            await asyncio.sleep(float(getattr(exc.retry_after, "total_seconds", lambda: exc.retry_after)()))
        except TelegramError:
            pass
        await asyncio.sleep(0.1)
    await context.bot.send_message(user_id, f"تم طرد {{ {removed} }} حساب محذوف (من أصل {len(ids)} عضو معروف للبوت) .")


async def purge(context, chat_id: int, user_id: int, count: int) -> None:
    last = db.chat(chat_id)["last_msg"]
    ids = list(range(max(1, last - count + 1), last + 1))
    failed = 0
    for i in range(0, len(ids), 100):
        try:
            await context.bot.delete_messages(chat_id, ids[i:i + 100])
        except TelegramError as exc:
            failed += 1
            log.warning("Purge batch failed: %s", exc)
    note = f" (تعذر حذف {failed} دفعة)" if failed else ""
    await context.bot.send_message(user_id, f"✅ انتهى مسح آخر {len(ids)} رسالة{note}")


async def unban_all(context, chat_id: int, user_id: int) -> None:
    done = 0
    for row in db.q("SELECT user_id FROM bans WHERE chat_id=?", chat_id):
        try:
            await context.bot.unban_chat_member(chat_id, row["user_id"], only_if_banned=True)
            db.q("DELETE FROM bans WHERE chat_id=? AND user_id=?", chat_id, row["user_id"])
            done += 1
        except TelegramError as exc:
            log.warning("Unban failed: %s", exc)
        await asyncio.sleep(0.1)
    await context.bot.send_message(user_id, f"✅ تم إلغاء حظر {done} مستخدم")


# ---------------------------------------------------------------- callbacks

async def on_user_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    action = query.data.split(":")[1]
    context.user_data.pop("await", None)
    if action == "help":
        await edit(query, HELP, Markup([source_row(), back("u:home")]))
    elif action == "chats":
        rows = db.chats_of(query.from_user.id)
        if not rows:
            await query.answer("ليس لديك قنوات مضافه .", show_alert=True)
            return
        buttons = [[Btn(r["title"], callback_data=f"c:{r['id']}:menu")] for r in rows]
        await edit(query, "<b>اختر القناة التي تريد التحكم بها</b>", Markup(buttons + [back("u:home")]))
    elif action == "home":
        await edit(query, "<b>~ اهلا بك ، انا بوت لحماية قناتك ✅</b>",
                   home_keyboard(context.bot_data.get("username", "")))
    await query.answer()


async def on_chat_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    parts = query.data.split(":")
    chat_id, action, args = int(parts[1]), parts[2], parts[3:]
    user_id = query.from_user.id
    if not db.chat(chat_id) or not await is_creator(context, chat_id, user_id):
        await query.answer("هذا الأمر لمالك القناة فقط", show_alert=True)
        return
    context.user_data.pop("await", None)
    p = f"c:{chat_id}:"
    data = db.settings(chat_id)
    view = None

    if action == "menu":
        view = chat_menu(chat_id)
    elif action in ("locks", "lock", "lockall", "openall"):
        if action == "lock" and args[0] in LOCKS:
            data["locks"] = sorted(set(data["locks"]) ^ {args[0]})
        elif action == "lockall":
            data["locks"] = list(LOCKS)
        elif action == "openall":
            data["locks"] = []
        db.save_settings(chat_id, data)
        view = locks_menu(chat_id)
    elif action in ("flags", "flag"):
        if action == "flag" and args[0] in FLAGS:
            data["flags"][args[0]] = not data["flags"].get(args[0])
            db.save_settings(chat_id, data)
        view = flags_menu(chat_id)
    elif action == "max":
        data["locks"] = sorted(set(data["locks"]) | set(RECOMMENDED) | {"links", "forward", "inline"})
        for key in ("n_ban", "n_left", "n_promote", "n_edit", "antiraid", "nsfw"):
            data["flags"][key] = True
        db.save_settings(chat_id, data)
        await query.answer("✅ تم تفعيل الحماية الفائقة", show_alert=True)
        return
    elif action == "power":
        db.q("UPDATE chats SET active=1-active WHERE id=?", chat_id)
        view = chat_menu(chat_id)
    elif action == "unlink":
        view = ("<b>هل انت متأكد من فصل القناة من البوت ؟</b>\n\n<blockquote>سيخرج البوت ويمسح إعداداتها ولا يمكن التراجع .</blockquote>",
                Markup([[Btn("تأكيد الحذف", callback_data=p + "dounlink", style="danger"),
                         Btn("الغاء", callback_data=p + "menu")]]))
    elif action == "dounlink":
        db.drop_chat(chat_id)
        try:
            await context.bot.leave_chat(chat_id)
        except TelegramError as exc:
            log.warning("Leave failed: %s", exc)
        view = ("تم حذف القناة من البوت بنجاح .", Markup([back("u:home")]))
    elif action == "admins":
        view = admins_menu(chat_id)
    elif action == "promote":
        context.user_data["await"] = ("promote", chat_id)
        view = ("ارسل ايدي المشرف أو وجّه رسالة منه لرفعه", Markup([back(p + "admins")]))
    elif action == "right" and args[1] in RIGHTS:
        context.user_data.setdefault("rights", set()).symmetric_difference_update({args[1]})
        view = rights_menu(context, chat_id, int(args[0]))
    elif action == "dopromote":
        chosen = context.user_data.pop("rights", set())
        try:
            await context.bot.promote_chat_member(
                chat_id, int(args[0]), can_manage_chat=True, **{k: True for k in chosen})
            db.q("INSERT OR REPLACE INTO promoted VALUES(?,?,?)", chat_id, int(args[0]), args[0])
            view = ("✅ تم رفع المشرف", Markup([back(p + "admins")]))
        except TelegramError as exc:
            view = (f"❗ تعذر الرفع : {html.escape(str(exc))}", Markup([back(p + "admins")]))
    elif action == "demotelist":
        rows = db.q("SELECT * FROM promoted WHERE chat_id=?", chat_id)
        if not rows:
            await query.answer("لا يوجد مشرفين مرفوعين في البوت .", show_alert=True)
            return
        view = ("اختر المشرف لتنزيله", Markup(
            [[Btn(r["name"], callback_data=f"{p}demote:{r['user_id']}")] for r in rows] + [back(p + "admins")]))
    elif action == "demote":
        try:
            await context.bot.promote_chat_member(chat_id, int(args[0]), can_manage_chat=False)
            db.q("DELETE FROM promoted WHERE chat_id=? AND user_id=?", chat_id, int(args[0]))
            await query.answer("✅ تم تنزيل المشرف", show_alert=True)
        except TelegramError:
            await query.answer("تعذر تنزيله: البوت ينزّل من رفعهم هو فقط", show_alert=True)
        return
    elif action == "listadmins":
        try:
            admins = await context.bot.get_chat_administrators(chat_id)
        except TelegramError:
            await query.answer("تعذر جلب المشرفين", show_alert=True)
            return
        lines = [f"{i}- <a href='tg://user?id={a.user.id}'>{html.escape(a.user.full_name)}</a>"
                 f"{' 👑' if a.status == 'creator' else ''}" for i, a in enumerate(admins, 1)]
        view = ("<b>مشرفين القناة</b>\n\n" + "\n".join(lines), Markup([back(p + "admins")]))
    elif action == "bans":
        rows = db.q("SELECT * FROM bans WHERE chat_id=? ORDER BY ts DESC", chat_id)
        lines = [f"{i}- <code>{r['user_id']}</code> {html.escape(r['name'])}" for i, r in enumerate(rows[:20], 1)]
        text = (f"<b>محظورين القناة</b>\n\nالعدد : {len(rows)}\n" + "\n".join(lines) +
                "\n\n<blockquote>تظهر حالات الحظر منذ إضافة البوت فقط .</blockquote>")
        view = (text, Markup([[Btn("إلغاء حظر الجميع ⊗", callback_data=p + "unbanall", style="danger")],
                              [Btn("تحديث القائمة", callback_data=p + "bans", style="primary")],
                              back(p + "admins")]))
    elif action == "unbanall":
        context.application.create_task(unban_all(context, chat_id, user_id))
        await query.answer("جاري إلغاء الحظر ..", show_alert=True)
        return
    elif action == "clean":
        context.application.create_task(clean_deleted(context, chat_id, user_id))
        await query.answer("جاري فحص الحسابات المحذوفة، سيتم إعلامك عند الانتهاء", show_alert=True)
        return
    elif action == "purge":
        view = ("<b>مسح رسائل</b>\nاختر عدد آخر الرسائل (لا يمكن التراجع)", Markup(
            [[Btn(str(n), callback_data=f"{p}askpurge:{n}") for n in (10, 50, 100, 500)], back(p + "menu")]))
    elif action == "askpurge":
        view = (f"تأكيد مسح آخر {int(args[0])} رسالة ؟", Markup(
            [[Btn("تأكيد", callback_data=f"{p}dopurge:{int(args[0])}", style="danger"),
              Btn("الغاء", callback_data=p + "menu")]]))
    elif action == "dopurge":
        context.application.create_task(purge(context, chat_id, user_id, min(int(args[0]), 500)))
        await query.answer("جاري المسح ..", show_alert=True)
        return

    if view:
        await edit(query, *view)
    await query.answer()


async def on_promote_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """The message that follows 'رفع مشرف': a numeric id or a forwarded message."""
    waiting = context.user_data.get("await")
    if not waiting or waiting[0] != "promote":
        return
    message, chat_id = update.effective_message, waiting[1]
    origin = message.forward_origin
    target = getattr(getattr(origin, "sender_user", None), "id", None)
    if target is None and (message.text or "").strip().isdigit():
        target = int(message.text.strip())
    if target is None:
        await message.reply_text("ارسل ايدي رقمي أو وجّه رسالة من الشخص (مع السماح بالتوجيه)")
    elif await is_creator(context, chat_id, message.from_user.id):
        context.user_data.pop("await")
        context.user_data.pop("rights", None)
        text, keyboard = rights_menu(context, chat_id, target)
        await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
    raise ApplicationHandlerStop
