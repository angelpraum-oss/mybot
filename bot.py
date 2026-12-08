# bot.py — Telegram-бот: подписка на каналы -> приз. Полная админ-панель.
# Переменные Railway: BOT_TOKEN (обязательно), OWNER_USERNAME (по умолчанию zmvmn)
# Для сохранения данных между деплоями: добавьте Volume к сервису.

import os, re, json, time, html, asyncio, logging

from telegram import Update, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb
from telegram.constants import ParseMode, ChatMemberStatus as CMS
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ContextTypes, filters,
)

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("bot")

TOKEN = os.environ.get("BOT_TOKEN")
if not TOKEN:
    raise SystemExit("BOT_TOKEN не задан")

OWNER_USERNAME = os.environ.get("OWNER_USERNAME", "zmvmn").lstrip("@").lower()
ENV_ADMINS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x.isdigit()}

DATA_DIR = os.environ.get("DATA_DIR") or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or "."
DATA_FILE = os.path.join(DATA_DIR, "data.json")
HTML = ParseMode.HTML

DEFAULT_WELCOME = (
    "👋 <b>Привет!</b>\n\n"
    "Чтобы получить приз, подпишись на каналы ниже "
    "и нажми кнопку <b>«Я подписался»</b>."
)
DEFAULT = {
    "channels": [],
    "reward": {"type": "text", "text": "🎉 <b>Спасибо за подписку!</b>\nТвой приз: <code>PROMO-2026</code>"},
    "welcome": DEFAULT_WELCOME,
    "require_sub": True,
    "once": False,
    "admins": [],
    "owner_id": None,
    "users": {},
}

# ------------------------------------------------------------ ХРАНИЛИЩЕ
def load():
    data = json.loads(json.dumps(DEFAULT))
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data.update(json.load(f))
        except Exception as e:
            log.error("Не удалось прочитать %s: %s", DATA_FILE, e)
    return data

DB = load()

def save():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(DB, f, ensure_ascii=False, indent=1)
        os.replace(tmp, DATA_FILE)
    except Exception as e:
        log.error("Ошибка сохранения: %s", e)

def esc(s): return html.escape(str(s))

# ------------------------------------------------------------ ПРАВА
def is_owner(u):
    if not u: return False
    if u.id in ENV_ADMINS or u.id == DB.get("owner_id"): return True
    if u.username and u.username.lower() == OWNER_USERNAME:
        DB["owner_id"] = u.id
        if u.id not in DB["admins"]: DB["admins"].append(u.id)
        save()
        return True
    return False

def is_admin(u):
    return bool(u) and (is_owner(u) or u.id in DB["admins"])

# ------------------------------------------------------------ ПОЛЬЗОВАТЕЛИ
def reg_user(u):
    k = str(u.id)
    rec = DB["users"].get(k)
    if not rec:
        DB["users"][k] = {"name": u.full_name, "un": u.username, "ts": time.time(),
                          "rewarded": None, "blocked": False}
    else:
        rec["blocked"] = False
        rec["name"], rec["un"] = u.full_name, u.username
    save()

# ------------------------------------------------------------ ПОДПИСКА И ПРИЗ
async def check_subs(bot, uid):
    res = []
    for ch in DB["channels"]:
        ok = False
        try:
            m = await bot.get_chat_member(ch["chat"], uid)
            ok = m.status in (CMS.OWNER, CMS.ADMINISTRATOR, CMS.MEMBER) or \
                 (m.status == CMS.RESTRICTED and getattr(m, "is_member", False))
        except TelegramError as e:
            log.warning("check %s: %s", ch["title"], e)
        res.append((ch, ok))
    return res

def sub_kb(states):
    rows = [[Btn(("✅ " if ok else "📢 ") + ch["title"][:40], url=ch["link"])] for ch, ok in states]
    rows.append([Btn("✅ Я подписался", callback_data="chk")])
    return Kb(rows)

async def send_reward(bot, chat_id, r):
    t, txt = r.get("type", "text"), r.get("text") or ""
    senders = {"document": bot.send_document, "photo": bot.send_photo, "video": bot.send_video,
               "audio": bot.send_audio, "animation": bot.send_animation, "voice": bot.send_voice}
    async def go(pm):
        if t == "text":
            await bot.send_message(chat_id, txt or "🎁", parse_mode=pm)
        else:
            await senders[t](chat_id, r["file_id"], caption=txt or None, parse_mode=pm)
    try:
        await go(HTML)
    except BadRequest as e:
        if "parse" in str(e).lower():
            await go(None)
        else:
            raise

async def deliver(bot, chat_id, uid):
    rec = DB["users"].get(str(uid))
    if DB["once"] and rec and rec.get("rewarded"):
        await bot.send_message(chat_id, "🎁 Ты уже получил свой приз.")
        return
    await send_reward(bot, chat_id, DB["reward"])
    if rec:
        rec["rewarded"] = time.time(); save()

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u, chat = update.effective_user, update.effective_chat
    reg_user(u)
    if not DB["require_sub"] or not DB["channels"]:
        return await deliver(ctx.bot, chat.id, u.id)
    states = await check_subs(ctx.bot, u.id)
    if all(ok for _, ok in states):
        return await deliver(ctx.bot, chat.id, u.id)
    await ctx.bot.send_message(chat.id, DB["welcome"], parse_mode=HTML, reply_markup=sub_kb(states))

async def cb_check(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    states = await check_subs(ctx.bot, q.from_user.id)
    missing = [c for c, ok in states if not ok]
    if missing:
        await q.answer(f"❌ Ты не подписан на каналов: {len(missing)}", show_alert=True)
        try:
            await q.edit_message_reply_markup(sub_kb(states))
        except BadRequest:
            pass
        return
    await q.answer("✅ Подписка подтверждена!")
    try:
        await q.edit_message_text("✅ <b>Подписка подтверждена!</b>", parse_mode=HTML)
    except BadRequest:
        pass
    reg_user(q.from_user)
    await deliver(ctx.bot, q.message.chat_id, q.from_user.id)

async def cmd_help(update, ctx):
    t = "/start — получить приз\n/id — узнать свой ID"
    if is_admin(update.effective_user): t += "\n/admin — админ-панель"
    await update.message.reply_text(t)

async def cmd_id(update, ctx):
    await update.message.reply_text(f"Твой ID: {update.effective_user.id}")

# ------------------------------------------------------------ СТРАНИЦЫ ПАНЕЛИ
TYPE_NAMES = {"text": "📝 Текст", "document": "📎 Файл", "photo": "🖼 Фото", "video": "🎬 Видео",
              "audio": "🎵 Аудио", "animation": "🎞 GIF", "voice": "🎤 Голосовое"}

def onoff(v): return "ВКЛ ✅" if v else "ВЫКЛ ❌"

def render(name):
    us = DB["users"]
    if name == "home":
        rewarded = sum(1 for x in us.values() if x.get("rewarded"))
        text = (f"<b>⚙️ Админ-панель</b>\n\n"
                f"👥 Пользователей: <b>{len(us)}</b>\n"
                f"🎁 Получили приз: <b>{rewarded}</b>\n"
                f"📢 Каналов: <b>{len(DB['channels'])}</b>\n"
                f"🔒 Обязательная подписка: <b>{onoff(DB['require_sub'])}</b>\n"
                f"1️⃣ Приз один раз: <b>{onoff(DB['once'])}</b>")
        kb = Kb([
            [Btn("📢 Каналы", callback_data="a:ch"), Btn("🎁 Приз", callback_data="a:rw")],
            [Btn("👋 Приветствие", callback_data="a:wel"), Btn("📣 Рассылка", callback_data="a:bc")],
            [Btn("📊 Статистика", callback_data="a:st"), Btn("👮 Админы", callback_data="a:ad")],
            [Btn(f"🔒 Подписка: {onoff(DB['require_sub'])}", callback_data="a:t_sub")],
            [Btn(f"1️⃣ Один раз: {onoff(DB['once'])}", callback_data="a:t_once")],
        ])
    elif name == "ch":
        lines = [f"{i+1}. {esc(c['title'])}" for i, c in enumerate(DB["channels"])]
        text = ("<b>📢 Каналы для подписки</b>\n\n" + ("\n".join(lines) or "Пока пусто.") +
                "\n\n<i>Нажми на канал, чтобы удалить.</i>")
        rows = [[Btn(f"🗑 {c['title'][:35]}", callback_data=f"a:chd:{i}")] for i, c in enumerate(DB["channels"])]
        rows += [[Btn("➕ Добавить канал", callback_data="a:cha")], [Btn("⬅️ Назад", callback_data="a:home")]]
        kb = Kb(rows)
    elif name == "rw":
        r = DB["reward"]
        text = (f"<b>🎁 Приз</b>\n\nТип: <b>{TYPE_NAMES.get(r['type'], r['type'])}</b>\n"
                f"Текст/подпись: {'есть' if r.get('text') else 'нет'}")
        kb = Kb([
            [Btn("✏️ Изменить приз", callback_data="a:rws")],
            [Btn("👁 Предпросмотр", callback_data="a:rwp")],
            [Btn("⬅️ Назад", callback_data="a:home")],
        ])
    elif name == "wel":
        text = "<b>👋 Приветствие</b> (то, что видит человек до подписки)\n\n" + DB["welcome"]
        kb = Kb([
            [Btn("✏️ Изменить", callback_data="a:wels"), Btn("♻️ Сбросить", callback_data="a:welr")],
            [Btn("⬅️ Назад", callback_data="a:home")],
        ])
    elif name == "st":
        now = time.time(); L = list(us.values())
        c = lambda f: sum(1 for x in L if f(x))
        text = (f"<b>📊 Статистика</b>\n\n"
                f"👥 Всего: <b>{len(L)}</b>\n"
                f"🆕 За 24 часа: <b>{c(lambda x: now - x['ts'] < 86400)}</b>\n"
                f"🆕 За 7 дней: <b>{c(lambda x: now - x['ts'] < 604800)}</b>\n"
                f"🎁 Получили приз: <b>{c(lambda x: x.get('rewarded'))}</b>\n"
                f"🎁 За 24 часа: <b>{c(lambda x: x.get('rewarded') and now - x['rewarded'] < 86400)}</b>\n"
                f"🚫 Заблокировали бота: <b>{c(lambda x: x.get('blocked'))}</b>\n"
                f"📢 Каналов: <b>{len(DB['channels'])}</b>")
        kb = Kb([[Btn("🔄 Обновить", callback_data="a:st")], [Btn("⬅️ Назад", callback_data="a:home")]])
    else:  # ad
        oid = DB.get("owner_id")
        lines, rows = [], []
        for aid in DB["admins"]:
            lines.append(f"• <code>{aid}</code>{' 👑' if aid == oid else ''}")
            if aid != oid:
                rows.append([Btn(f"🗑 Удалить {aid}", callback_data=f"a:adx:{aid}")])
        text = "<b>👮 Админы</b>\n\n" + ("\n".join(lines) or "—") + "\n\n<i>Добавлять и удалять может только владелец.</i>"
        rows += [[Btn("➕ Добавить админа", callback_data="a:ada")], [Btn("⬅️ Назад", callback_data="a:home")]]
        kb = Kb(rows)
    return text, kb

async def show(q, text, kb):
    try:
        await q.edit_message_text(text, reply_markup=kb, parse_mode=HTML, disable_web_page_preview=True)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise

async def send_page(bot, chat_id, name):
    text, kb = render(name)
    await bot.send_message(chat_id, text, reply_markup=kb, parse_mode=HTML, disable_web_page_preview=True)

CANCEL_KB = Kb([[Btn("↩️ Отмена", callback_data="a:cancel")]])

async def prompt(q, ctx, mode, text):
    ctx.user_data["mode"] = mode
    await show(q, text, CANCEL_KB)

# ------------------------------------------------------------ КОМАНДЫ АДМИНА
async def cmd_admin(update, ctx):
    u = update.effective_user
    if not is_admin(u):
        return await update.message.reply_text(f"⛔ Нет доступа.\nТвой ID: {u.id}")
    ctx.user_data.pop("mode", None)
    await send_page(ctx.bot, update.effective_chat.id, "home")

async def cmd_cancel(update, ctx):
    ctx.user_data.pop("mode", None); ctx.user_data.pop("bc", None)
    await update.message.reply_text("Отменено. /admin — панель")

# ------------------------------------------------------------ КНОПКИ ПАНЕЛИ
async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q, u = update.callback_query, update.callback_query.from_user
    if not is_admin(u):
        return await q.answer("⛔ Нет доступа", show_alert=True)
    p = q.data.split(":")
    act, arg = p[1], (p[2] if len(p) > 2 else None)
    if act in ("ada", "adx") and not is_owner(u):
        return await q.answer("Только владелец", show_alert=True)
    await q.answer()

    if act in ("home", "ch", "rw", "wel", "st", "ad"):
        ctx.user_data.pop("mode", None)
        await show(q, *render(act))
    elif act == "cancel":
        ctx.user_data.pop("mode", None); ctx.user_data.pop("bc", None)
        await show(q, *render("home"))
    elif act == "cha":
        await prompt(q, ctx, "add_ch",
            "<b>➕ Добавить канал</b>\n\nОтправь одно из:\n"
            "• <code>@username</code> канала\n• ссылку <code>t.me/username</code>\n"
            "• <b>пересланный пост</b> из канала (для приватных)\n\n"
            "⚠️ Бот должен быть <b>администратором</b> канала.")
    elif act == "chd":
        i = int(arg)
        if 0 <= i < len(DB["channels"]):
            DB["channels"].pop(i); save()
        await show(q, *render("ch"))
    elif act == "rws":
        await prompt(q, ctx, "set_reward",
            "<b>✏️ Новый приз</b>\n\nОтправь то, что получит человек:\n"
            "• <b>текст</b> (форматирование сохранится)\n• <b>файл</b>, фото, видео, аудио, GIF\n"
            "Подпись к файлу тоже сохранится.")
    elif act == "rwp":
        try:
            await send_reward(ctx.bot, q.message.chat_id, DB["reward"])
        except TelegramError as e:
            await ctx.bot.send_message(q.message.chat_id, f"⚠️ Ошибка предпросмотра: {e}")
    elif act == "wels":
        await prompt(q, ctx, "set_welcome", "<b>✏️ Новое приветствие</b>\n\nОтправь текст (форматирование сохранится).")
    elif act == "welr":
        DB["welcome"] = DEFAULT_WELCOME; save()
        await show(q, *render("wel"))
    elif act == "bc":
        await prompt(q, ctx, "bc",
            "<b>📣 Рассылка</b>\n\nОтправь сообщение для рассылки (текст, фото, видео, файл — что угодно). "
            "Перед отправкой я попрошу подтверждение.")
    elif act == "bcgo":
        src = ctx.user_data.pop("bc", None)
        if not src:
            return await show(q, "Нет сообщения для рассылки.", Kb([[Btn("⬅️ Назад", callback_data="a:home")]]))
        await show(q, "📣 Рассылка запущена…", Kb([[Btn("⬅️ В панель", callback_data="a:home")]]))
        ctx.application.create_task(do_broadcast(ctx.bot, q.message.chat_id, *src))
    elif act in ("t_sub", "t_once"):
        key = "require_sub" if act == "t_sub" else "once"
        DB[key] = not DB[key]; save()
        await show(q, *render("home"))
    elif act == "ada":
        await prompt(q, ctx, "add_admin",
            "<b>➕ Новый админ</b>\n\nОтправь его числовой ID или перешли любое его сообщение.\n"
            "<i>ID человек узнает командой /id у бота.</i>")
    elif act == "adx":
        aid = int(arg)
        if aid in DB["admins"] and aid != DB.get("owner_id"):
            DB["admins"].remove(aid); save()
        await show(q, *render("ad"))

async def do_broadcast(bot, admin_chat, src_chat, src_mid):
    ids = [int(k) for k, v in DB["users"].items() if not v.get("blocked")]
    ok = fail = 0
    for uid in ids:
        for _ in range(2):
            try:
                await bot.copy_message(uid, src_chat, src_mid); ok += 1; break
            except RetryAfter as e:
                await asyncio.sleep(int(e.retry_after) + 1)
            except Forbidden:
                DB["users"][str(uid)]["blocked"] = True; fail += 1; break
            except TelegramError:
                fail += 1; break
        else:
            fail += 1
        await asyncio.sleep(0.05)
    save()
    await bot.send_message(admin_chat, f"✅ <b>Рассылка завершена</b>\n📬 Доставлено: {ok}\n❌ Ошибок: {fail}", parse_mode=HTML)

# ------------------------------------------------------------ ВВОД АДМИНА
def parse_chat(msg):
    fo = getattr(msg, "forward_origin", None)
    if fo is not None and getattr(fo, "chat", None):
        return fo.chat.id
    t = (msg.text or "").strip()
    if re.fullmatch(r"@[A-Za-z0-9_]{4,}", t): return t
    m = re.search(r"t\.me/([A-Za-z0-9_]{4,})/?$", t)
    if m: return "@" + m.group(1)
    if re.fullmatch(r"-100\d+", t): return int(t)
    return None

def extract_reward(m):
    if m.text: return {"type": "text", "text": m.text_html}
    cap = m.caption_html or ""
    if m.document:  return {"type": "document", "file_id": m.document.file_id, "text": cap}
    if m.photo:     return {"type": "photo", "file_id": m.photo[-1].file_id, "text": cap}
    if m.video:     return {"type": "video", "file_id": m.video.file_id, "text": cap}
    if m.audio:     return {"type": "audio", "file_id": m.audio.file_id, "text": cap}
    if m.animation: return {"type": "animation", "file_id": m.animation.file_id, "text": cap}
    if m.voice:     return {"type": "voice", "file_id": m.voice.file_id, "text": cap}
    return None

async def on_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u, msg = update.effective_user, update.message
    if not is_admin(u): return
    mode = ctx.user_data.get("mode")
    if not mode: return
    bot, cid = ctx.bot, update.effective_chat.id

    if mode == "add_ch":
        ident = parse_chat(msg)
        if ident is None:
            return await msg.reply_text("Не понял. Отправь @username, ссылку t.me/... или пересланный пост. /cancel — отмена")
        try:
            chat = await bot.get_chat(ident)
            me = await bot.get_chat_member(chat.id, bot.id)
        except TelegramError as e:
            return await msg.reply_text(f"⚠️ Не получилось: {e}\nДобавь бота админом в канал и попробуй снова.")
        if me.status not in (CMS.ADMINISTRATOR, CMS.OWNER):
            return await msg.reply_text("⚠️ Бот не админ в этом канале. Сделай его админом и отправь снова.")
        if any(c["chat"] == chat.id for c in DB["channels"]):
            return await msg.reply_text("Этот канал уже добавлен.")
        link = f"https://t.me/{chat.username}" if chat.username else (chat.invite_link or None)
        if not link:
            try: link = await bot.export_chat_invite_link(chat.id)
            except TelegramError:
                return await msg.reply_text("⚠️ Нет прав создать пригласительную ссылку. Дай боту право приглашать пользователей.")
        DB["channels"].append({"chat": chat.id, "title": chat.title or str(chat.id), "link": link}); save()
        ctx.user_data.pop("mode", None)
        await msg.reply_text(f"✅ Канал «{chat.title}» добавлен")
        return await send_page(bot, cid, "ch")

    if mode == "set_reward":
        r = extract_reward(msg)
        if not r:
            return await msg.reply_text("Этот тип не поддерживается. Отправь текст, файл, фото, видео, аудио или GIF.")
        DB["reward"] = r; save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Приз обновлён")
        return await send_page(bot, cid, "rw")

    if mode == "set_welcome":
        if not msg.text:
            return await msg.reply_text("Нужен текст.")
        DB["welcome"] = msg.text_html; save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Приветствие обновлено")
        return await send_page(bot, cid, "wel")

    if mode == "bc":
        ctx.user_data["bc"] = (cid, msg.message_id); ctx.user_data.pop("mode", None)
        n = sum(1 for v in DB["users"].values() if not v.get("blocked"))
        return await msg.reply_text(
            f"Отправить это сообщение <b>{n}</b> пользователям?", parse_mode=HTML,
            reply_markup=Kb([[Btn("✅ Отправить", callback_data="a:bcgo"), Btn("❌ Отмена", callback_data="a:cancel")]]))

    if mode == "add_admin":
        if not is_owner(u):
            return await msg.reply_text("Только владелец.")
        fo = getattr(msg, "forward_origin", None)
        su = getattr(fo, "sender_user", None)
        aid = su.id if su else (int(msg.text.strip()) if msg.text and msg.text.strip().isdigit() else None)
        if not aid:
            return await msg.reply_text("Нужен числовой ID или пересланное сообщение.")
        if aid not in DB["admins"]:
            DB["admins"].append(aid); save()
        ctx.user_data.pop("mode", None)
        await msg.reply_text(f"✅ Админ {aid} добавлен")
        return await send_page(bot, cid, "ad")

async def on_error(update, ctx):
    log.error("Ошибка: %s", ctx.error, exc_info=ctx.error)

# ------------------------------------------------------------ ЗАПУСК
def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(cb_check, pattern="^chk$"))
    app.add_handler(CallbackQueryHandler(on_cb, pattern="^a:"))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, on_input))
    app.add_error_handler(on_error)
    log.info("✅ Бот запущен | владелец: @%s | данные: %s", OWNER_USERNAME, DATA_FILE)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()
