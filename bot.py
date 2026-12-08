# bot.py — Telegram-бот: подписка на каналы -> приз. Полная админ-панель.
# Переменные Railway: BOT_TOKEN (обязательно), OWNER_USERNAME (по умолчанию zmvmn)
# Для сохранения данных между деплоями: добавьте Volume к сервису.

import os, re, io, csv, json, time, html, asyncio, logging, random, string
from urllib.parse import quote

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
BOT_USERNAME = "bot"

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
    "links": {},
    "ref": {"on": False, "need": 3, "bonus": {"type": "text", "text": "🎁 <b>Бонус за друзей!</b>\nТвой бонус: <code>BONUS-2026</code>"}},
    "notify": False,
    "maint": False,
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

def fmt_ts(t):
    return (time.strftime("%d.%m.%Y %H:%M", time.gmtime(t)) + " UTC") if t else "—"

_last_hit = {}
def flood(uid):
    """True, если человек шлёт запросы слишком часто (чаще раза в секунду)"""
    now = time.time()
    if now - _last_hit.get(uid, 0) < 1.0:
        return True
    _last_hit[uid] = now
    return False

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
def reg_user(u, ref_by=None):
    k = str(u.id)
    rec = DB["users"].get(k)
    if not rec:
        ok_ref = ref_by and ref_by != u.id and str(ref_by) in DB["users"]
        DB["users"][k] = {"name": u.full_name, "un": u.username, "ts": time.time(),
                          "rewarded": None, "blocked": False, "banned": False, "refs": 0,
                          "ref_by": ref_by if ok_ref else None, "got": {}, "codes": {}}
    else:
        rec["blocked"] = False
        rec["name"], rec["un"] = u.full_name, u.username
    save()

# ------------------------------------------------------------ ПОДПИСКА И ПРИЗ
async def check_subs(bot, uid, channels):
    res = []
    for ch in channels:
        ok = False
        try:
            m = await bot.get_chat_member(ch["chat"], uid)
            ok = m.status in (CMS.OWNER, CMS.ADMINISTRATOR, CMS.MEMBER) or \
                 (m.status == CMS.RESTRICTED and getattr(m, "is_member", False))
        except TelegramError as e:
            log.warning("check %s: %s", ch["title"], e)
        res.append((ch, ok))
    return res

def sub_kb(states, code=None):
    rows = [[Btn(("✅ " if ok else "📢 ") + ch["title"][:40], url=ch["link"])] for ch, ok in states]
    rows.append([Btn("✅ Я подписался", callback_data=f"chk:{code}" if code else "chk")])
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

def resolve(code):
    """-> (reward, channels, link) или None, если ссылка недействительна"""
    if not code:
        return DB["reward"], DB["channels"], None
    l = DB["links"].get(code)
    if not l or not l.get("on", True):
        return None
    if l.get("expires") and time.time() > l["expires"]:
        return None
    chs = [c for c in DB["channels"] if c["chat"] in l["channels"]]
    return l["reward"], chs, l

async def credit_ref(bot, rec):
    """Засчитываем приглашение, когда друг получил основной приз"""
    rid = rec.get("ref_by")
    if not rid or rec.get("ref_credited") or not DB["ref"]["on"]:
        return
    rec["ref_credited"] = True
    ref = DB["users"].get(str(rid))
    if not ref:
        return
    ref["refs"] = ref.get("refs", 0) + 1
    need = DB["ref"]["need"]
    save()
    try:
        tail = f" из {need}" if need and not ref.get("ref_paid") else ""
        await bot.send_message(rid, f"👥 По твоей ссылке пришёл друг! Приглашено: <b>{ref['refs']}</b>{tail}", parse_mode=HTML)
        if need and ref["refs"] >= need and not ref.get("ref_paid"):
            await bot.send_message(rid, "🎉 Ты пригласил достаточно друзей! Вот твой бонус:")
            await send_reward(bot, rid, DB["ref"]["bonus"])
            ref["ref_paid"] = True; save()
    except TelegramError as e:
        log.warning("ref notify: %s", e)

async def notify_admins(bot, uid, rec, l):
    who = esc(rec.get("name") or uid) + (f" (@{esc(rec['un'])})" if rec.get("un") else "")
    what = esc(l["name"]) if l else "Основной приз"
    for a in set(DB["admins"]) | ENV_ADMINS:
        try:
            await bot.send_message(a, f"🔔 {who} · <code>{uid}</code>\n🎁 Получил приз: <b>{what}</b>", parse_mode=HTML)
        except TelegramError:
            pass

def exhausted(code, l, uid):
    """Приз закончился (лимит или коды)? Тем, кто уже получил, не мешаем."""
    if not l:
        return False
    rec = DB["users"].get(str(uid)) or {}
    if (code or "_") in rec.get("got", {}):
        return False
    if l.get("limit") and l["got"] >= l["limit"]:
        return True
    if l.get("codes_total") and not l.get("codes"):
        return True
    return False

EXHAUSTED_TEXT = "😔 К сожалению, призы по этой ссылке уже закончились."

async def deliver(bot, chat_id, uid, code=None):
    res = resolve(code)
    if res is None:
        return await bot.send_message(chat_id, "⚠️ Ссылка недействительна, отключена или истекла.")
    reward, _, l = res
    key = code or "_"
    rec = DB["users"].get(str(uid))
    got = rec.setdefault("got", {}) if rec else {}
    if DB["once"] and key in got:
        return await bot.send_message(chat_id, "🎁 Ты уже получил этот приз.")
    if exhausted(code, l, uid):
        return await bot.send_message(chat_id, EXHAUSTED_TEXT)

    r, popped = dict(reward), False
    if l and l.get("codes_total"):
        saved = rec.setdefault("codes", {}) if rec else {}
        if key in saved:
            val = saved[key]
        else:
            val = l["codes"][0]; popped = True
        token = f"<code>{esc(val)}</code>"
        txt = r.get("text") or ""
        r["text"] = txt.replace("{code}", token) if "{code}" in txt else \
            (txt + ("\n\n" if txt else "") + "🔑 Твой код: " + token)
        if rec: saved[key] = val
    await send_reward(bot, chat_id, r)
    if popped:
        l["codes"].pop(0)
    first = key not in got
    if l and first:
        l["got"] += 1
    if rec:
        got[key] = time.time(); rec["rewarded"] = time.time()
    save()
    if first and rec:
        if key == "_":
            await credit_ref(bot, rec)
        if DB["notify"]:
            await notify_admins(bot, uid, rec, l)

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u, chat = update.effective_user, update.effective_chat
    admin = is_admin(u)
    rec0 = DB["users"].get(str(u.id))
    if rec0 and rec0.get("banned"):
        return
    if DB["maint"] and not admin:
        return await ctx.bot.send_message(chat.id, "🛠 Бот на техобслуживании. Загляни чуть позже.")
    if flood(u.id) and not admin:
        return
    code = ctx.args[0] if ctx.args else None
    ref_by = None
    if code and code.startswith("ref_"):
        m = re.fullmatch(r"ref_(\d+)", code)
        if m and DB["ref"]["on"]:
            ref_by = int(m.group(1))
        code = None
    reg_user(u, ref_by)
    res = resolve(code)
    if res is None:
        return await ctx.bot.send_message(chat.id, "⚠️ Ссылка недействительна, отключена или истекла.")
    _, chs, l = res
    if l:
        l["clicks"] += 1; save()
        if exhausted(code, l, u.id):
            return await ctx.bot.send_message(chat.id, EXHAUSTED_TEXT)
    if not DB["require_sub"] or not chs:
        return await deliver(ctx.bot, chat.id, u.id, code)
    states = await check_subs(ctx.bot, u.id, chs)
    if all(ok for _, ok in states):
        return await deliver(ctx.bot, chat.id, u.id, code)
    text = (l.get("welcome") if l else None) or DB["welcome"]
    await ctx.bot.send_message(chat.id, text, parse_mode=HTML, reply_markup=sub_kb(states, code))

async def cb_check(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    u = q.from_user
    rec0 = DB["users"].get(str(u.id))
    if rec0 and rec0.get("banned"):
        return await q.answer("⛔ Доступ закрыт", show_alert=True)
    if DB["maint"] and not is_admin(u):
        return await q.answer("🛠 Бот на техобслуживании", show_alert=True)
    if flood(u.id) and not is_admin(u):
        return await q.answer("Не так быстро 🙂")
    code = q.data.split(":", 1)[1] if ":" in q.data else None
    res = resolve(code)
    if res is None:
        return await q.answer("Ссылка недействительна", show_alert=True)
    states = await check_subs(ctx.bot, q.from_user.id, res[1])
    missing = [c for c, ok in states if not ok]
    if missing:
        await q.answer(f"❌ Ты не подписан на каналов: {len(missing)}", show_alert=True)
        try:
            await q.edit_message_reply_markup(sub_kb(states, code))
        except BadRequest:
            pass
        return
    await q.answer("✅ Подписка подтверждена!")
    try:
        await q.edit_message_text("✅ <b>Подписка подтверждена!</b>", parse_mode=HTML)
    except BadRequest:
        pass
    reg_user(q.from_user)
    await deliver(ctx.bot, q.message.chat_id, q.from_user.id, code)

async def cmd_help(update, ctx):
    t = "/start — получить приз\n/id — узнать свой ID"
    if DB["ref"]["on"]: t += "\n/ref — пригласить друзей"
    if is_admin(update.effective_user): t += "\n/admin — админ-панель"
    await update.message.reply_text(t)

async def cmd_ref(update, ctx):
    u = update.effective_user
    R = DB["ref"]
    if not R["on"]:
        return await update.message.reply_text("Реферальная программа сейчас отключена.")
    if str(u.id) not in DB["users"]:
        reg_user(u)
    rec = DB["users"][str(u.id)]
    link = f"https://t.me/{BOT_USERNAME}?start=ref_{u.id}"
    txt = f"👥 <b>Приглашай друзей</b>\n\nТвоя ссылка:\n<code>{link}</code>\n\nПриглашено: <b>{rec.get('refs', 0)}</b>"
    if R["need"]:
        txt += f" из {R['need']}\n" + ("✅ Бонус уже получен!" if rec.get("ref_paid") else "🎁 Набери нужное число и получи бонус.")
    await update.message.reply_text(txt, parse_mode=HTML, disable_web_page_preview=True,
        reply_markup=Kb([[Btn("📤 Поделиться", url=f"https://t.me/share/url?url={quote(link)}")]]))

async def cmd_id(update, ctx):
    await update.message.reply_text(f"Твой ID: {update.effective_user.id}")

# ------------------------------------------------------------ СТРАНИЦЫ ПАНЕЛИ
TYPE_NAMES = {"text": "📝 Текст", "document": "📎 Файл", "photo": "🖼 Фото", "video": "🎬 Видео",
              "audio": "🎵 Аудио", "animation": "🎞 GIF", "voice": "🎤 Голосовое"}

def onoff(v): return "ВКЛ ✅" if v else "ВЫКЛ ❌"

def render(name, arg=None):
    us = DB["users"]
    if name == "home":
        rewarded = sum(1 for x in us.values() if x.get("rewarded"))
        text = (f"<b>⚙️ Админ-панель</b>\n\n"
                f"👥 Пользователей: <b>{len(us)}</b>\n"
                f"🎁 Получили приз: <b>{rewarded}</b>\n"
                f"📢 Каналов: <b>{len(DB['channels'])}</b>\n"
                f"🔗 Ссылок-призов: <b>{len(DB['links'])}</b>\n"
                f"🔒 Обязательная подписка: <b>{onoff(DB['require_sub'])}</b>\n"
                f"1️⃣ Приз один раз: <b>{onoff(DB['once'])}</b>")
        kb = Kb([
            [Btn("📢 Каналы", callback_data="a:ch"), Btn("🎁 Основной приз", callback_data="a:rw")],
            [Btn("🔗 Ссылки-призы", callback_data="a:lks"), Btn("👥 Рефералы", callback_data="a:ref")],
            [Btn("👋 Приветствие", callback_data="a:wel"), Btn("📣 Рассылка", callback_data="a:bc")],
            [Btn("📊 Статистика", callback_data="a:st"), Btn("🔍 Пользователь", callback_data="a:usr")],
            [Btn("👮 Админы", callback_data="a:ad"), Btn("🧰 Инструменты", callback_data="a:tools")],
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
                f"⛔ Забанено: <b>{c(lambda x: x.get('banned'))}</b>\n"
                f"📢 Каналов: <b>{len(DB['channels'])}</b>")
        kb = Kb([[Btn("🔄 Обновить", callback_data="a:st")], [Btn("📥 Экспорт пользователей (CSV)", callback_data="a:exp")],
                [Btn("⬅️ Назад", callback_data="a:home")]])
    elif name == "lks":
        text = ("<b>🔗 Ссылки-призы</b>\n\nУ каждой ссылки свой приз и свои каналы. "
                "Человек переходит по ссылке и получает именно её приз.\n\n"
                + ("" if DB["links"] else "Пока нет ни одной ссылки."))
        rows = [[Btn(f"🔗 {l['name'][:28]} · 👁{l['clicks']} 🎁{l['got']}", callback_data=f"a:lk:{c}")]
                for c, l in DB["links"].items()]
        rows += [[Btn("➕ Создать ссылку", callback_data="a:lka")], [Btn("⬅️ Назад", callback_data="a:home")]]
        kb = Kb(rows)
    elif name in ("lk", "lkch", "lkd"):
        l = DB["links"].get(arg)
        if not l:
            return render("lks")
        url = f"https://t.me/{BOT_USERNAME}?start={arg}"
        if name == "lk":
            n = sum(1 for c in DB["channels"] if c["chat"] in l["channels"])
            text = (f"<b>🔗 {esc(l['name'])}</b>\n\nСсылка (нажми, чтобы скопировать):\n<code>{url}</code>\n\n"
                    f"Статус: <b>{onoff(l['on'])}</b>\n"
                    f"Приз: <b>{TYPE_NAMES.get(l['reward']['type'], '?')}</b>\n"
                    f"Каналов для подписки: <b>{n}</b>\n"
                    f"🎯 Лимит выдач: <b>{l['limit'] if l.get('limit') else 'нет'}</b>\n"
                    f"🔑 Коды: <b>{(str(len(l.get('codes', []))) + ' из ' + str(l['codes_total'])) if l.get('codes_total') else 'нет'}</b>\n"
                    f"👁 Переходов: <b>{l['clicks']}</b>\n🎁 Получили приз: <b>{l['got']}</b>\n"
                    f"📈 Конверсия: <b>{(l['got'] * 100 // l['clicks']) if l['clicks'] else 0}%</b>\n"
                    f"⏳ Действует до: <b>{fmt_ts(l['expires']) if l.get('expires') else 'бессрочно'}</b>")
            kb = Kb([
                [Btn("📤 Поделиться", url=f"https://t.me/share/url?url={quote(url)}")],
                [Btn("✏️ Приз", callback_data=f"a:lkr:{arg}"), Btn("👁 Предпросмотр", callback_data=f"a:lkp:{arg}")],
                [Btn("📢 Каналы", callback_data=f"a:lkch:{arg}"), Btn("✏️ Название", callback_data=f"a:lkn:{arg}")],
                [Btn("🎯 Лимит", callback_data=f"a:lkl:{arg}"), Btn("🔑 Коды", callback_data=f"a:lkk:{arg}")],
                [Btn("⏳ Срок", callback_data=f"a:lke:{arg}"), Btn("👋 Текст", callback_data=f"a:lkw:{arg}")],
                [Btn("📋 Копия", callback_data=f"a:lkcp:{arg}")],
                [Btn(f"Ссылка: {onoff(l['on'])}", callback_data=f"a:lkt:{arg}")],
                [Btn("🗑 Удалить", callback_data=f"a:lkd:{arg}")],
                [Btn("⬅️ Назад", callback_data="a:lks")],
            ])
        elif name == "lkch":
            text = (f"<b>📢 Каналы для «{esc(l['name'])}»</b>\n\nОтметь, на что нужно подписаться "
                    "по этой ссылке." + ("" if DB["channels"] else "\n\nСначала добавь каналы в разделе «Каналы»."))
            rows = [[Btn(("✅ " if c["chat"] in l["channels"] else "⬜ ") + c["title"][:35],
                         callback_data=f"a:lkc:{arg}:{i}")] for i, c in enumerate(DB["channels"])]
            rows.append([Btn("⬅️ Назад", callback_data=f"a:lk:{arg}")])
            kb = Kb(rows)
        else:
            text = f"Удалить ссылку <b>{esc(l['name'])}</b>? Она перестанет работать."
            kb = Kb([[Btn("🗑 Да, удалить", callback_data=f"a:lkdy:{arg}"), Btn("Нет", callback_data=f"a:lk:{arg}")]])
    elif name == "ref":
        R = DB["ref"]
        top = sorted([(v.get("refs", 0), k, v) for k, v in us.items() if v.get("refs")], key=lambda x: -x[0])[:10]
        lines = [f"{i+1}. {esc(v.get('name') or k)} — <b>{n}</b>" for i, (n, k, v) in enumerate(top)]
        text = (f"<b>👥 Реферальная программа</b>\n\n"
                f"Статус: <b>{onoff(R['on'])}</b>\n"
                f"Друзей для бонуса: <b>{R['need'] or 'без бонуса'}</b>\n"
                f"Бонус: <b>{TYPE_NAMES.get(R['bonus']['type'], '?')}</b>\n"
                f"Всего приглашений: <b>{sum(v.get('refs', 0) for v in us.values())}</b>\n\n"
                f"<b>🏆 Топ приглашающих</b>\n" + ("\n".join(lines) or "Пока никого.") +
                "\n\n<i>Человек берёт свою ссылку командой /ref. Друг засчитывается, когда подписался и получил основной приз.</i>")
        kb = Kb([
            [Btn(f"Рефералы: {onoff(R['on'])}", callback_data="a:t_ref")],
            [Btn(f"🎯 Друзей нужно: {R['need']}", callback_data="a:refn")],
            [Btn("🎁 Бонус", callback_data="a:refb"), Btn("👁 Предпросмотр", callback_data="a:refp")],
            [Btn("⬅️ Назад", callback_data="a:home")],
        ])
    elif name == "tools":
        text = (f"<b>🧰 Инструменты</b>\n\n"
                f"🔔 Уведомления о выданных призах: <b>{onoff(DB['notify'])}</b>\n"
                f"🛠 Техобслуживание: <b>{onoff(DB['maint'])}</b>\n"
                f"💾 Файл данных: <code>{esc(DATA_FILE)}</code>\n\n"
                "<i>Делай бэкап перед обновлением бота, если не подключён Volume.</i>")
        kb = Kb([
            [Btn(f"🔔 Уведомления: {onoff(DB['notify'])}", callback_data="a:t_notify")],
            [Btn(f"🛠 Техобслуживание: {onoff(DB['maint'])}", callback_data="a:t_maint")],
            [Btn("🩺 Проверить каналы", callback_data="a:chk_ch")],
            [Btn("💾 Бэкап", callback_data="a:bk"), Btn("♻️ Восстановить", callback_data="a:rst")],
            [Btn("⬅️ Назад", callback_data="a:home")],
        ])
    elif name == "us":
        rec = us.get(str(arg))
        if not rec:
            return "Пользователь не найден.", Kb([[Btn("⬅️ Назад", callback_data="a:home")]])
        got = ", ".join(esc("Основной" if k == "_" else (DB["links"].get(k) or {}).get("name", "удалённая"))
                        for k in rec.get("got", {})) or "—"
        status = "🚫 забанен" if rec.get("banned") else ("⛔ заблокировал бота" if rec.get("blocked") else "✅ активен")
        text = (f"<b>👤 {esc(rec.get('name') or arg)}</b>\n\n"
                f"ID: <code>{arg}</code>\n"
                f"Username: {('@' + esc(rec['un'])) if rec.get('un') else '—'}\n"
                f"Вошёл: {fmt_ts(rec.get('ts'))}\n"
                f"Статус: {status}\n"
                f"🎁 Призы: {got}\n"
                f"👥 Приглашено: {rec.get('refs', 0)}\n"
                f"Пришёл от: {rec.get('ref_by') or '—'}")
        kb = Kb([
            [Btn("✅ Разбанить" if rec.get("banned") else "🚫 Забанить", callback_data=f"a:ub:{arg}")],
            [Btn("♻️ Сбросить призы", callback_data=f"a:ur:{arg}"), Btn("✉️ Написать", callback_data=f"a:um:{arg}")],
            [Btn("⬅️ Назад", callback_data="a:home")],
        ])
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

async def send_page(bot, chat_id, name, arg=None):
    text, kb = render(name, arg)
    await bot.send_message(chat_id, text, reply_markup=kb, parse_mode=HTML, disable_web_page_preview=True)

async def prompt(q, ctx, mode, text, back="a:cancel"):
    ctx.user_data["mode"] = mode
    await show(q, text, Kb([[Btn("↩️ Отмена", callback_data=back)]]))

def new_code():
    while True:
        c = "".join(random.choices(string.ascii_lowercase + string.digits, k=7))
        if c not in DB["links"]:
            return c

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
    arg2 = p[3] if len(p) > 3 else None
    if act in ("ada", "adx", "bk", "rst") and not is_owner(u):
        return await q.answer("Только владелец", show_alert=True)
    await q.answer()

    if act in ("home", "ch", "rw", "wel", "st", "ad", "ref", "tools"):
        ctx.user_data.pop("mode", None)
        await show(q, *render(act))
    elif act in ("lks", "lk", "lkch", "lkd", "us"):
        ctx.user_data.pop("mode", None)
        await show(q, *render(act, arg))
    elif act == "lka":
        await prompt(q, ctx, "lk_new_name",
            "<b>➕ Новая ссылка</b>\n\nОтправь название (для себя), например: <i>Реклама у Васи</i>", back="a:lks")
    elif act in ("lkr", "lkn") and arg in DB["links"]:
        ctx.user_data["code"] = arg
        if act == "lkr":
            await prompt(q, ctx, "lk_reward", "<b>✏️ Приз для ссылки</b>\n\nОтправь текст, файл, фото, видео, аудио или GIF.", back=f"a:lk:{arg}")
        else:
            await prompt(q, ctx, "lk_name", "<b>✏️ Новое название</b>\n\nОтправь текст.", back=f"a:lk:{arg}")
    elif act == "lkp" and arg in DB["links"]:
        try:
            await send_reward(ctx.bot, q.message.chat_id, DB["links"][arg]["reward"])
        except TelegramError as e:
            await ctx.bot.send_message(q.message.chat_id, f"⚠️ Ошибка предпросмотра: {e}")
    elif act == "lkt" and arg in DB["links"]:
        l = DB["links"][arg]; l["on"] = not l["on"]; save()
        await show(q, *render("lk", arg))
    elif act == "lkc" and arg in DB["links"]:
        l, i = DB["links"][arg], int(arg2)
        if 0 <= i < len(DB["channels"]):
            cid_ = DB["channels"][i]["chat"]
            if cid_ in l["channels"]: l["channels"].remove(cid_)
            else: l["channels"].append(cid_)
            save()
        await show(q, *render("lkch", arg))
    elif act == "lkl" and arg in DB["links"]:
        ctx.user_data["code"] = arg
        await prompt(q, ctx, "lk_limit",
            "<b>🎯 Лимит выдач</b>\n\nСколько человек максимум получат приз по этой ссылке? "
            "Отправь число. <b>0</b> — без лимита.\nКогда лимит кончится, ссылка скажет «призы закончились».",
            back=f"a:lk:{arg}")
    elif act == "lkk" and arg in DB["links"]:
        ctx.user_data["code"] = arg; ctx.user_data["mode"] = "lk_codes"
        l = DB["links"][arg]
        await show(q,
            "<b>🔑 Уникальные коды</b>\n\nОтправь коды списком, <b>каждый с новой строки</b> (или .txt файлом). "
            "Каждый человек получит свой код, повторов не будет.\n\n"
            "В тексте приза можно написать <code>{code}</code>, куда вставить код. Если не написать, код добавится в конец.\n\n"
            f"Сейчас: {len(l.get('codes', []))} из {l.get('codes_total', 0)}",
            Kb([[Btn("🧹 Очистить все коды", callback_data=f"a:lkkc:{arg}")],
                [Btn("↩️ Отмена", callback_data=f"a:lk:{arg}")]]))
    elif act == "lkkc" and arg in DB["links"]:
        DB["links"][arg]["codes"] = []; DB["links"][arg]["codes_total"] = 0; save()
        ctx.user_data.pop("mode", None)
        await show(q, *render("lk", arg))
    elif act == "exp":
        buf = io.StringIO(); w = csv.writer(buf)
        w.writerow(["id", "username", "name", "joined_utc", "rewarded_utc", "blocked"])
        fmt = lambda t: time.strftime("%Y-%m-%d %H:%M", time.gmtime(t)) if t else ""
        for k, v in DB["users"].items():
            w.writerow([k, v.get("un") or "", v.get("name") or "", fmt(v.get("ts")),
                        fmt(v.get("rewarded")), "yes" if v.get("blocked") else ""])
        data = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
        await ctx.bot.send_document(q.message.chat_id, data, filename="users.csv",
                                    caption=f"👥 Пользователей: {len(DB['users'])}")
    elif act == "lke" and arg in DB["links"]:
        ctx.user_data["code"] = arg
        await prompt(q, ctx, "lk_exp", "<b>⏳ Срок действия</b>\n\nСколько дней ссылка будет работать? Отправь число. <b>0</b> — бессрочно.", back=f"a:lk:{arg}")
    elif act == "lkw" and arg in DB["links"]:
        ctx.user_data["code"] = arg
        await prompt(q, ctx, "lk_wel", "<b>👋 Текст для этой ссылки</b>\n\nОтправь текст, который человек увидит перед подпиской. Отправь <b>-</b>, чтобы вернуть общее приветствие.", back=f"a:lk:{arg}")
    elif act == "lkcp" and arg in DB["links"]:
        src = DB["links"][arg]
        code = new_code()
        DB["links"][code] = {**json.loads(json.dumps(src)), "name": src["name"] + " (копия)", "clicks": 0, "got": 0,
                             "ts": time.time(), "codes": [], "codes_total": 0}
        save()
        await show(q, *render("lk", code))
    elif act == "usr":
        await prompt(q, ctx, "find_user", "<b>🔍 Поиск пользователя</b>\n\nОтправь ID, @username или перешли сообщение человека.", back="a:home")
    elif act in ("ub", "ur", "um") and arg in DB["users"]:
        rec = DB["users"][arg]
        if act == "ub":
            rec["banned"] = not rec.get("banned"); save()
            await show(q, *render("us", arg))
        elif act == "ur":
            rec["got"] = {}; rec["rewarded"] = None; save()
            await show(q, *render("us", arg))
        else:
            ctx.user_data["uid"] = arg
            await prompt(q, ctx, "msg_user", "<b>✉️ Сообщение пользователю</b>\n\nОтправь то, что нужно переслать (текст, фото, файл…).", back=f"a:us:{arg}")
    elif act == "refn":
        await prompt(q, ctx, "ref_need", "<b>🎯 Сколько друзей нужно пригласить для бонуса?</b>\n\nОтправь число. <b>0</b> — без бонуса, только счётчик.", back="a:ref")
    elif act == "refb":
        await prompt(q, ctx, "ref_bonus", "<b>🎁 Бонус за друзей</b>\n\nОтправь текст, файл, фото, видео — что получит человек.", back="a:ref")
    elif act == "refp":
        try:
            await send_reward(ctx.bot, q.message.chat_id, DB["ref"]["bonus"])
        except TelegramError as e:
            await ctx.bot.send_message(q.message.chat_id, f"⚠️ Ошибка предпросмотра: {e}")
    elif act == "t_ref":
        DB["ref"]["on"] = not DB["ref"]["on"]; save()
        await show(q, *render("ref"))
    elif act in ("t_notify", "t_maint"):
        key = "notify" if act == "t_notify" else "maint"
        DB[key] = not DB[key]; save()
        await show(q, *render("tools"))
    elif act == "chk_ch":
        lines = []
        for c in DB["channels"]:
            try:
                me = await ctx.bot.get_chat_member(c["chat"], ctx.bot.id)
                ok = me.status in (CMS.ADMINISTRATOR, CMS.OWNER)
                lines.append(("✅ " if ok else "⚠️ нет прав админа: ") + esc(c["title"]))
            except TelegramError as e:
                lines.append(f"❌ {esc(c['title'])}: {esc(e)}")
        await show(q, "<b>🩺 Проверка каналов</b>\n\n" + ("\n".join(lines) or "Каналов нет."),
                   Kb([[Btn("🔄 Повторить", callback_data="a:chk_ch")], [Btn("⬅️ Назад", callback_data="a:tools")]]))
    elif act == "bk":
        data = io.BytesIO(json.dumps(DB, ensure_ascii=False, indent=1).encode("utf-8"))
        await ctx.bot.send_document(q.message.chat_id, data, filename="backup.json",
                                    caption="💾 Бэкап данных. Храни в надёжном месте.")
    elif act == "rst":
        await prompt(q, ctx, "restore", "<b>♻️ Восстановление</b>\n\nОтправь файл <code>backup.json</code>. ⚠️ Текущие данные будут <b>заменены</b>.", back="a:tools")
    elif act == "lkdy":
        DB["links"].pop(arg, None); save()
        await show(q, *render("lks"))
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
        ctx.application.create_task(do_broadcast(ctx.bot, q.message.chat_id, segment(arg or "all"), *src))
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

def segment(seg):
    out = []
    for k, v in DB["users"].items():
        if v.get("blocked") or v.get("banned"):
            continue
        if seg == "got" and not v.get("rewarded"):
            continue
        if seg == "no" and v.get("rewarded"):
            continue
        out.append(int(k))
    return out

async def do_broadcast(bot, admin_chat, ids, src_chat, src_mid):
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

    if mode == "lk_new_name":
        if not msg.text:
            return await msg.reply_text("Нужен текст.")
        ctx.user_data["new_name"] = msg.text.strip()[:60]
        ctx.user_data["mode"] = "lk_new_reward"
        return await msg.reply_text("Теперь отправь <b>приз</b> для этой ссылки: текст, файл, фото, видео…", parse_mode=HTML)

    if mode == "lk_new_reward":
        r = extract_reward(msg)
        if not r:
            return await msg.reply_text("Этот тип не поддерживается. Отправь текст, файл, фото, видео, аудио или GIF.")
        code = new_code()
        DB["links"][code] = {"name": ctx.user_data.pop("new_name", "Ссылка"), "reward": r,
                             "channels": [c["chat"] for c in DB["channels"]],
                             "on": True, "clicks": 0, "got": 0, "ts": time.time(),
                             "limit": 0, "codes": [], "codes_total": 0}
        save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Ссылка создана")
        return await send_page(bot, cid, "lk", code)

    if mode in ("lk_reward", "lk_name"):
        code = ctx.user_data.get("code")
        l = DB["links"].get(code)
        if not l:
            ctx.user_data.pop("mode", None)
            return await msg.reply_text("Ссылка не найдена.")
        if mode == "lk_reward":
            r = extract_reward(msg)
            if not r:
                return await msg.reply_text("Этот тип не поддерживается.")
            l["reward"] = r
        else:
            if not msg.text:
                return await msg.reply_text("Нужен текст.")
            l["name"] = msg.text.strip()[:60]
        save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Сохранено")
        return await send_page(bot, cid, "lk", code)

    if mode == "lk_limit":
        l = DB["links"].get(ctx.user_data.get("code"))
        t = (msg.text or "").strip()
        if not l or not t.isdigit():
            return await msg.reply_text("Нужно число, например 100 (или 0 — без лимита).")
        l["limit"] = int(t); save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Лимит сохранён")
        return await send_page(bot, cid, "lk", ctx.user_data.get("code"))

    if mode == "lk_codes":
        code = ctx.user_data.get("code")
        l = DB["links"].get(code)
        if not l:
            ctx.user_data.pop("mode", None)
            return await msg.reply_text("Ссылка не найдена.")
        raw = None
        if msg.text:
            raw = msg.text
        elif msg.document:
            if (msg.document.file_size or 0) > 2_000_000:
                return await msg.reply_text("Файл слишком большой (макс. 2 МБ).")
            f = await msg.document.get_file()
            raw = bytes(await f.download_as_bytearray()).decode("utf-8-sig", "ignore")
        new = [x.strip() for x in (raw or "").splitlines() if x.strip()]
        if not new:
            return await msg.reply_text("Не нашёл кодов. Отправь список (каждый с новой строки) или .txt файл.")
        l.setdefault("codes", []).extend(new)
        l["codes_total"] = l.get("codes_total", 0) + len(new)
        save(); ctx.user_data.pop("mode", None)
        await msg.reply_text(f"✅ Добавлено кодов: {len(new)}")
        return await send_page(bot, cid, "lk", code)

    if mode == "lk_exp":
        code = ctx.user_data.get("code"); l = DB["links"].get(code); t = (msg.text or "").strip()
        if not l or not t.isdigit():
            return await msg.reply_text("Нужно число дней, например 7 (или 0 — бессрочно).")
        d = int(t); l["expires"] = (time.time() + d * 86400) if d else 0
        save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Срок сохранён")
        return await send_page(bot, cid, "lk", code)

    if mode == "lk_wel":
        code = ctx.user_data.get("code"); l = DB["links"].get(code)
        if not l or not msg.text:
            return await msg.reply_text("Нужен текст.")
        l["welcome"] = None if msg.text.strip() == "-" else msg.text_html
        save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Сохранено")
        return await send_page(bot, cid, "lk", code)

    if mode == "ref_need":
        t = (msg.text or "").strip()
        if not t.isdigit():
            return await msg.reply_text("Нужно число, например 3 (или 0).")
        DB["ref"]["need"] = int(t); save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Сохранено")
        return await send_page(bot, cid, "ref")

    if mode == "ref_bonus":
        r = extract_reward(msg)
        if not r:
            return await msg.reply_text("Этот тип не поддерживается.")
        DB["ref"]["bonus"] = r; save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Бонус обновлён")
        return await send_page(bot, cid, "ref")

    if mode == "find_user":
        t = (msg.text or "").strip()
        fo = getattr(msg, "forward_origin", None)
        su = getattr(fo, "sender_user", None)
        uid = None
        if su:
            uid = str(su.id)
        elif t.isdigit():
            uid = t
        elif t:
            name = t.lstrip("@").lower()
            for k, v in DB["users"].items():
                if (v.get("un") or "").lower() == name:
                    uid = k; break
        if not uid or uid not in DB["users"]:
            return await msg.reply_text("Не нашёл такого пользователя. Он должен хотя бы раз запустить бота. /cancel — отмена")
        ctx.user_data.pop("mode", None)
        return await send_page(bot, cid, "us", uid)

    if mode == "msg_user":
        uid = ctx.user_data.get("uid")
        try:
            await bot.copy_message(int(uid), cid, msg.message_id)
            await msg.reply_text("✅ Отправлено")
        except TelegramError as e:
            await msg.reply_text(f"⚠️ Не отправилось: {e}")
        ctx.user_data.pop("mode", None)
        return await send_page(bot, cid, "us", uid)

    if mode == "restore":
        if not is_owner(u):
            return await msg.reply_text("Только владелец.")
        if not msg.document or (msg.document.file_size or 0) > 5_000_000:
            return await msg.reply_text("Отправь файл backup.json (до 5 МБ).")
        try:
            f = await msg.document.get_file()
            data = json.loads(bytes(await f.download_as_bytearray()).decode("utf-8-sig"))
            assert isinstance(data, dict) and "users" in data and "channels" in data
        except Exception:
            return await msg.reply_text("⚠️ Это не похоже на бэкап этого бота.")
        base = json.loads(json.dumps(DEFAULT)); base.update(data)
        DB.clear(); DB.update(base); save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Данные восстановлены")
        return await send_page(bot, cid, "home")

    if mode == "set_welcome":
        if not msg.text:
            return await msg.reply_text("Нужен текст.")
        DB["welcome"] = msg.text_html; save(); ctx.user_data.pop("mode", None)
        await msg.reply_text("✅ Приветствие обновлено")
        return await send_page(bot, cid, "wel")

    if mode == "bc":
        ctx.user_data["bc"] = (cid, msg.message_id); ctx.user_data.pop("mode", None)
        return await msg.reply_text(
            "Кому отправить это сообщение?", parse_mode=HTML,
            reply_markup=Kb([
                [Btn(f"👥 Всем ({len(segment('all'))})", callback_data="a:bcgo:all")],
                [Btn(f"🎁 Получили приз ({len(segment('got'))})", callback_data="a:bcgo:got")],
                [Btn(f"⏳ Не получили ({len(segment('no'))})", callback_data="a:bcgo:no")],
                [Btn("❌ Отмена", callback_data="a:cancel")]]))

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
async def post_init(app):
    global BOT_USERNAME
    BOT_USERNAME = (await app.bot.get_me()).username
    log.info("Бот: @%s", BOT_USERNAME)

def main():
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("ref", cmd_ref))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(cb_check, pattern="^chk"))
    app.add_handler(CallbackQueryHandler(on_cb, pattern="^a:"))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, on_input))
    app.add_error_handler(on_error)
    log.info("✅ Бот запущен | владелец: @%s | данные: %s", OWNER_USERNAME, DATA_FILE)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()
