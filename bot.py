# bot.py — бот с админ-панелью | админ: @zmvmn
# pip install python-telegram-bot==20.7
# Запуск: BOT_TOKEN="токен" python bot.py

import os, json, logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ConversationHandler, ContextTypes, filters,
)
from telegram.constants import ChatMemberStatus

logging.basicConfig(format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO)
TOKEN = os.environ.get("BOT_TOKEN")
if not TOKEN:
    raise SystemExit("BOT_TOKEN не задан")

DATA_FILE = "data.json"
ADMIN_USERNAME = "zmvmn"  # без @

def load_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "channels": [],
        "reward_type": "text",
        "reward_text": "🎉 Спасибо за подписку!\nТвой промокод: ZMVMN1-2026",
        "reward_file_id": None,
        "reward_file_name": None,
        "reward_caption": "🎁 Твой файл",
        "stats": {"users": [], "messages": 0},
    }

DB = load_data()

def save():
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(DB, f, ensure_ascii=False, indent=2)

def is_admin(user):
    if not user or not user.username:
        return False
    return user.username.lower() == ADMIN_USERNAME.lower()

# ---------- СОСТОЯНИЯ ----------
A_CHANNEL, A_TEXT, A_FILE = range(3)

# ---------- ПОДПИСКА ----------
async def check_subs(bot, uid):
    missing = []
    for ch in DB["channels"]:
        try:
            m = await bot.get_chat_member(f"@{ch['username']}", uid)
            if m.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
                missing.append(ch)
        except Exception as e:
            logging.warning(f"check @{ch['username']}: {e}")
            missing.append(ch)
    return missing

def sub_kb():
    btns = [[InlineKeyboardButton(f"📢 @{ch['username']}", url=ch["link"])] for ch in DB["channels"]]
    btns.append([InlineKeyboardButton("✅ Я подписался", callback_data="check_sub")])
    return InlineKeyboardMarkup(btns)

async def give_reward(chat_id, ctx):
    if DB["reward_type"] == "text":
        await ctx.bot.send_message(chat_id, DB["reward_text"], parse_mode="HTML")
    else:
        if not DB["reward_file_id"]:
            await ctx.bot.send_message(chat_id, "⚠️ Награда не настроена")
            return
        await ctx.bot.send_document(chat_id, DB["reward_file_id"], caption=DB.get("reward_caption",""))

# ---------- USER ----------
async def cmd_start(update, ctx):
    uid = update.effective_user.id
    if uid not in DB["stats"]["users"]:
        DB["stats"]["users"].append(uid); save()

    if not DB["channels"]:
        return await give_reward(update.effective_chat.id, ctx)

    missing = await check_subs(ctx.bot, uid)
    if not missing:
        return await give_reward(update.effective_chat.id, ctx)

    names = "\n".join(f"• @{m['username']}" for m in missing)
    await update.message.reply_text(
        f"👋 Привет!\n\nЧтобы получить награду, подпишись:\n{names}\n\nЗатем нажми кнопку.",
        reply_markup=sub_kb(),
    )

async def cb_check(update, ctx):
    q = update.callback_query
    await q.answer()
    missing = await check_subs(ctx.bot, q.from_user.id)
    if missing:
        names = ", ".join("@"+m["username"] for m in missing)
        return await q.edit_message_text(f"❌ Не подписан на: {names}", reply_markup=sub_kb())
    await q.edit_message_text("✅ Подписка подтверждена!")
    await give_reward(q.message.chat_id, ctx)

async def cmd_help(update, ctx):
    txt = "/start — начать\n/help — помощь"
    if is_admin(update.effective_user):
        txt += "\n/admin — админ-панель"
    await update.message.reply_text(txt)

async def on_msg(update, ctx):
    DB["stats"]["messages"] += 1; save()

# ---------- ADMIN PANEL ----------
async def cmd_admin(update, ctx):
    uname = update.effective_user.username or "(нет username)"
    if not is_admin(update.effective_user):
        return await update.message.reply_text(
            f"⛔ Доступ только для @{ADMIN_USERNAME}\n"
            f"Твой username: @{uname}"
        )
    await show_panel(update.effective_chat.id, ctx)

async def show_panel(chat_id, ctx):
    kb = [
        [InlineKeyboardButton("📢 Каналы", callback_data="p_channels"),
         InlineKeyboardButton("🎁 Награда", callback_data="p_reward")],
        [InlineKeyboardButton("📊 Статистика", callback_data="p_stats")],
    ]
    txt = (
        f"<b>Админ-панель</b>\n\n"
        f"Каналов: {len(DB['channels'])}\n"
        f"Награда: {DB['reward_type']}\n"
        f"Пользователей: {len(DB['stats']['users'])}"
    )
    await ctx.bot.send_message(chat_id, txt, reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML")

async def cb_panel(update, ctx):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user):
        return

    if q.data == "p_channels":
        kb = []
        for ch in DB["channels"]:
            kb.append([InlineKeyboardButton(f"❌ @{ch['username']}", callback_data=f"del_ch:{ch['username']}")])
        kb.append([InlineKeyboardButton("➕ Добавить канал", callback_data="add_ch")])
        kb.append([InlineKeyboardButton("⬅️ Назад", callback_data="p_back")])
        await q.edit_message_text(
            f"<b>Каналы ({len(DB['channels'])})</b>\nНажми на канал — удалить.",
            reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML",
        )

    elif q.data == "p_reward":
        t_mark = "✅" if DB["reward_type"] == "text" else "⚪"
        f_mark = "✅" if DB["reward_type"] == "file" else "⚪"
        kb = [
            [InlineKeyboardButton(f"{t_mark} Текст", callback_data="r_text"),
             InlineKeyboardButton(f"{f_mark} Файл", callback_data="r_file")],
            [InlineKeyboardButton("✏️ Изменить текст", callback_data="r_edit_text")],
            [InlineKeyboardButton("📎 Загрузить файл", callback_data="r_edit_file")],
            [InlineKeyboardButton("⬅️ Назад", callback_data="p_back")],
        ]
        preview = DB["reward_text"][:100] if DB["reward_type"]=="text" else (DB["reward_file_name"] or "не загружен")
        await q.edit_message_text(
            f"<b>Награда</b>\nТип: {DB['reward_type']}\nПревью: {preview}",
            reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML",
        )

    elif q.data == "p_stats":
        await q.edit_message_text(
            f"<b>Статистика</b>\n"
            f"👥 Пользователей: {len(DB['stats']['users'])}\n"
            f"💬 Сообщений: {DB['stats']['messages']}\n"
            f"📢 Каналов: {len(DB['channels'])}\n"
            f"🎁 Награда: {DB['reward_type']}",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="p_back")]]),
        )

    elif q.data == "p_back":
        await q.delete_message()
        await show_panel(q.message.chat_id, ctx)

    elif q.data.startswith("del_ch:"):
        un = q.data.split(":",1)[1]
        DB["channels"] = [c for c in DB["channels"] if c["username"] != un]
        save()
        kb = []
        for ch in DB["channels"]:
            kb.append([InlineKeyboardButton(f"❌ @{ch['username']}", callback_data=f"del_ch:{ch['username']}")])
        kb.append([InlineKeyboardButton("➕ Добавить канал", callback_data="add_ch")])
        kb.append([InlineKeyboardButton("⬅️ Назад", callback_data="p_back")])
        await q.edit_message_text(
            f"✅ Удалён. <b>Каналы ({len(DB['channels'])})</b>",
            reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML",
        )

    elif q.data == "r_text":
        DB["reward_type"] = "text"; save()
        await q.edit_message_text("✅ Наградой будет текст. Нажми «Изменить текст», чтобы задать.")

    elif q.data == "r_file":
        if not DB["reward_file_id"]:
            return await q.edit_message_text("⚠️ Сначала загрузи файл (кнопка «Загрузить файл»)")
        DB["reward_type"] = "file"; save()
        await q.edit_message_text("✅ Наградой будет файл")

# ---------- FSM ----------
async def add_ch_start(update, ctx):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user):
        return ConversationHandler.END
    await q.edit_message_text(
        "Отправь сообщение в формате:\n"
        "<code>@username https://t.me/username</code>\n\n"
        "/cancel — отмена",
        parse_mode="HTML",
    )
    return A_CHANNEL

async def add_ch_input(update, ctx):
    if not is_admin(update.effective_user):
        return ConversationHandler.END
    parts = update.message.text.strip().split()
    if len(parts) != 2 or not parts[0].startswith("@"):
        return await update.message.reply_text("Формат: @username https://t.me/username")
    un = parts[0].lstrip("@")
    link = parts[1]
    for ch in DB["channels"]:
        if ch["username"] == un:
            return await update.message.reply_text(f"⚠️ @{un} уже добавлен")
    DB["channels"].append({"username": un, "link": link})
    save()
    await update.message.reply_text(f"✅ Канал @{un} добавлен")
    await show_panel(update.effective_chat.id, ctx)
    return ConversationHandler.END

async def edit_text_start(update, ctx):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user):
        return ConversationHandler.END
    await q.edit_message_text("Отправь новый текст награды (можно с <b>HTML</b> разметкой).\n\n/cancel — отмена", parse_mode="HTML")
    return A_TEXT

async def edit_text_input(update, ctx):
    if not is_admin(update.effective_user):
        return ConversationHandler.END
    DB["reward_text"] = update.message.text
    DB["reward_type"] = "text"
    save()
    await update.message.reply_text("✅ Текст обновлён")
    await show_panel(update.effective_chat.id, ctx)
    return ConversationHandler.END

async def edit_file_start(update, ctx):
    q = update.callback_query
    await q.answer()
    if not is_admin(q.from_user):
        return ConversationHandler.END
    await q.edit_message_text("Отправь файл как документ.\n\n/cancel — отмена")
    return A_FILE

async def edit_file_input(update, ctx):
    if not is_admin(update.effective_user):
        return ConversationHandler.END
    if not update.message.document:
        return await update.message.reply_text("Это не файл. Отправь как документ.")
    doc = update.message.document
    DB["reward_file_id"] = doc.file_id
    DB["reward_file_name"] = doc.file_name
    DB["reward_type"] = "file"
    save()
    await update.message.reply_text(f"✅ Файл установлен: {doc.file_name}")
    await show_panel(update.effective_chat.id, ctx)
    return ConversationHandler.END

async def cancel(update, ctx):
    await update.message.reply_text("Отменено")
    return ConversationHandler.END

# ---------- SETUP ----------
def main():
    app = Application.builder().token(TOKEN).build()

    conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(add_ch_start, pattern="^add_ch$"),
            CallbackQueryHandler(edit_text_start, pattern="^r_edit_text$"),
            CallbackQueryHandler(edit_file_start, pattern="^r_edit_file$"),
        ],
        states={
            A_CHANNEL: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_ch_input)],
            A_TEXT:    [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_text_input)],
            A_FILE:    [MessageHandler(filters.Document.ALL, edit_file_input)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(conv)
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CallbackQueryHandler(cb_check, pattern="^check_sub$"))
    app.add_handler(CallbackQueryHandler(cb_panel, pattern="^(p_|r_|del_ch:|add_ch)"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_msg))

    print("✅ Бот запущен | админ: @zmvmn")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
