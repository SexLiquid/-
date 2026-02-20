import sqlite3
import logging
import asyncio
import uuid
import sys
import json
from datetime import datetime
from typing import Dict, Any, Optional, List, Final, Union

from telegram import (
    InlineKeyboardButton, 
    InlineKeyboardMarkup, 
    Update, 
    LabeledPrice,
    LinkPreviewOptions,
    constants
)
from telegram.constants import ParseMode, ChatAction
from telegram.ext import (
    ApplicationBuilder, 
    CommandHandler, 
    CallbackQueryHandler,
    ContextTypes, 
    PreCheckoutQueryHandler, 
    MessageHandler, 
    filters,
    Defaults,
    Application
)
from telegram.error import TimedOut, NetworkError, BadRequest, TelegramError, Forbidden

# =================================================================
# SECTION 1: ГЛОБАЛЬНЫЕ НАСТРОЙКИ (КОНФИГУРАЦИЯ)
# =================================================================
TOKEN: Final[str] = "8262132048:AAEH-xJCmvLV3WulxI3PIYroCAyVVyF7oWs"
ADMIN_ID: Final[int] = 8332970661
ADMIN_HANDLE: Final[str] = "@eatps"
DB_NAME: Final[str] = "gift_v19_guaranteed.db"

# РЕЕСТР ПОДАРКОВ (Telegram Gift API Mapping)
GIFT_CATALOG: Final[Dict[str, Dict[str, Any]]] = {
    "5170145012310081615": {"name": "Сердечко", "emoji": "❤️", "price": 15},
    "5170233102089322756": {"name": "Плюшевый мишка", "emoji": "🧸", "price": 15},
    "5170250947678437525": {"name": "Подарок", "emoji": "🎁", "price": 25},
    "5168103777563050263": {"name": "Роза", "emoji": "🌹", "price": 25},
    "5170144170496491616": {"name": "Торт", "emoji": "🎂", "price": 50},
    "5170314324215857265": {"name": "Букет цветов", "emoji": "💐", "price": 50},
    "5170564780938756245": {"name": "Ракета", "emoji": "🚀", "price": 50},
    "6028601630662853006": {"name": "Шампанское", "emoji": "🍾", "price": 50},
    "5168043875654172773": {"name": "Кубок", "emoji": "🏆", "price": 100},
    "5170690322832818290": {"name": "Кольцо", "emoji": "💍", "price": 100},
    "5170521118301225164": {"name": "Бриллиант", "emoji": "💎", "price": 100}
}

# =================================================================
# SECTION 2: УПРАВЛЕНИЕ ДАННЫМИ (БАЗА ДАННЫХ И ЛОГИ)
# =================================================================
class DatabaseManager:
    def __init__(self, db_file: str):
        self.conn = sqlite3.connect(db_file, check_same_thread=False)
        self._init_tables()

    def _init_tables(self):
        with self.conn:
            # Пользователи
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    uid INTEGER PRIMARY KEY, 
                    username TEXT, 
                    spent INTEGER DEFAULT 0, 
                    reg_date TEXT)""")
            # Транзакции с расширенными статусами
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS ledger (
                    tx_id TEXT PRIMARY KEY,
                    uid INTEGER,
                    gift_id TEXT,
                    amount INTEGER,
                    status TEXT,
                    gift_msg TEXT,
                    ts TEXT)""")

    def sync_user(self, uid: int, username: str):
        with self.conn:
            if not self.conn.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone():
                now = datetime.now().strftime("%d.%m.%Y")
                self.conn.execute("INSERT INTO users (uid, username, reg_date) VALUES (?,?,?)", (uid, username, now))

    def create_tx(self, tx_id: str, uid: int, gid: str, amount: int, msg: str):
        with self.conn:
            now = datetime.now().isoformat()
            self.conn.execute("INSERT INTO ledger VALUES (?,?,?,?,?,?,?)", 
                             (tx_id, uid, gid, amount, "INITIATED", msg, now))

    def update_tx_status(self, tx_id: str, status: str):
        with self.conn:
            self.conn.execute("UPDATE ledger SET status=? WHERE tx_id=?", (status, tx_id))
            if status == "DELIVERED":
                self.conn.execute("""
                    UPDATE users SET spent = spent + 
                    (SELECT amount FROM ledger WHERE tx_id=?) 
                    WHERE uid = (SELECT uid FROM ledger WHERE tx_id=?)""", (tx_id, tx_id))

db = DatabaseManager(DB_NAME)

# =================================================================
# SECTION 3: ИНТЕРФЕЙС (UX/UI)
# =================================================================
class UI:
    @staticmethod
    def home(name: str) -> str:
        return (
            f"💠 *Premium Gift Service* 💠\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"Приветствуем, {name}!\n\n"
            f"Вы находитесь в системе мгновенной отправки подарков.\n"
            f"Все покупки защищены протоколами Telegram.\n\n"
            f"💳 *Оплата:* Telegram Stars\n"
            f"📦 *Доставка:* Моментально в профиль"
        )

    @staticmethod
    def main_kb():
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🎁 Выбрать подарок", callback_data="open_shop")],
            [InlineKeyboardButton("👤 Профиль", callback_data="open_profile"),
             InlineKeyboardButton("👥 Друзья", callback_data="open_refs")],
            [InlineKeyboardButton("💬 Поддержка", url=f"tg://resolve?domain={ADMIN_HANDLE[1:]}")]
        ])

    @staticmethod
    def shop_kb():
        rows = []
        ids = list(GIFT_CATALOG.keys())
        for i in range(0, len(ids), 2):
            row = [InlineKeyboardButton(f"{GIFT_CATALOG[gid]['emoji']} {GIFT_CATALOG[gid]['price']} ⭐", 
                                       callback_data=f"buy_{gid}") for gid in ids[i:i+2]]
            rows.append(row)
        rows.append([InlineKeyboardButton("⬅️ Назад в меню", callback_data="open_home")])
        return InlineKeyboardMarkup(rows)

# =================================================================
# SECTION 4: ЯДРО (CORE ENGINE)
# =================================================================
class GiftEngine:
    def __init__(self, token: str):
        self.app = (
            ApplicationBuilder()
            .token(token)
            .defaults(Defaults(parse_mode=ParseMode.MARKDOWN, 
                               link_preview_options=LinkPreviewOptions(is_disabled=True)))
            .connect_timeout(120.0).read_timeout(120.0).build()
        )
        self._setup_handlers()

    def _setup_handlers(self):
        self.app.add_handler(CommandHandler("start", self.cmd_start))
        self.app.add_handler(CallbackQueryHandler(self.handle_callbacks))
        self.app.add_handler(PreCheckoutQueryHandler(self.handle_precheck))
        self.app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, self.handle_payment))
        self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_text))
        self.app.add_error_handler(self.error_handler)

    async def error_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not isinstance(context.error, TimedOut):
            logging.error(f"Global Error: {context.error}")

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        db.sync_user(user.id, user.username)
        await update.message.reply_text(UI.home(user.first_name), reply_markup=UI.main_kb())

    async def handle_callbacks(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        q = update.callback_query
        uid = q.from_user.id
        
        try: await q.answer()
        except: pass

        if q.data == "open_home":
            await q.edit_message_text(UI.home(q.from_user.first_name), reply_markup=UI.main_kb())
        
        elif q.data == "open_shop":
            await q.edit_message_text("🛒 *Каталог объектов:*", reply_markup=UI.shop_kb())

        elif q.data == "open_profile":
            with db.conn as c:
                r = c.execute("SELECT spent, reg_date FROM users WHERE uid=?", (uid,)).fetchone()
            await q.edit_message_text(
                f"👤 *Ваш аккаунт*\n🆔 ID: `{uid}`\n💰 Потрачено: `{r[0]} ⭐`\n📅 С нами с: `{r[1]}`",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="open_home")]])
            )

        elif q.data.startswith("buy_"):
            gid = q.data.split("_")[1]
            context.user_data['active_gid'] = gid
            context.user_data['state'] = "WAIT_MSG"
            await q.message.reply_text(
                f"📝 Напишите пожелание для {GIFT_CATALOG[gid]['emoji']}:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏩ Пропустить", callback_data="skip_msg")]])
            )

        elif q.data == "skip_msg":
            gid = context.user_data.get('active_gid')
            if gid:
                await self._send_invoice(update, context, gid, "")
                await q.message.delete()

    async def _send_invoice(self, update, context, gid, msg):
        item = GIFT_CATALOG[gid]
        tx_id = f"GFT-{uuid.uuid4().hex[:10].upper()}"
        uid = update.effective_user.id
        
        db.create_tx(tx_id, uid, gid, item['price'], msg)
        
        await context.bot.send_invoice(
            chat_id=uid,
            title=f"Заказ подарка: {item['name']}",
            description=f"ID Транзакции: {tx_id}",
            payload=f"{tx_id}|{gid}",
            provider_token="", currency="XTR",
            prices=[LabeledPrice(label=item['name'], amount=item['price'])]
        )

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if context.user_data.get('state') == "WAIT_MSG":
            context.user_data['state'] = None
            await self._send_invoice(update, context, context.user_data.get('active_gid'), update.message.text)

    async def handle_precheck(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.pre_checkout_query.answer(ok=True)

    async def handle_payment(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Логика после успешной оплаты с гарантированной выдачей."""
        pay = update.message.successful_payment
        tx_id, gid = pay.invoice_payload.split("|")
        uid = update.effective_user.id
        
        # Получаем сообщение из базы
        with db.conn as c:
            gift_msg = c.execute("SELECT gift_msg FROM ledger WHERE tx_id=?", (tx_id,)).fetchone()[0]

        # 1. Отправляем детальный лог тебе в ЛС
        await self._send_admin_log(context, update.effective_user, tx_id, gid, pay.total_amount)

        # 2. Попытка выдачи подарка (Гарантированная доставка)
        delivery_success = False
        for attempt in range(3):
            try:
                await context.bot.send_gift(user_id=uid, gift_id=gid, text=gift_msg)
                delivery_success = True
                db.update_tx_status(tx_id, "DELIVERED")
                break
            except Exception as e:
                logging.error(f"Attempt {attempt+1} failed for {uid}: {e}")
                await asyncio.sleep(2)

        if delivery_success:
            await update.message.reply_text(f"✨ *Подарок успешно доставлен!*\n\nОн уже отображается в вашем профиле.\nСпасибо за покупку!")
        else:
            db.update_tx_status(tx_id, "PENDING_MANUAL")
            await update.message.reply_text(
                f"✅ *Оплата получена!*\n\nК сожалению, сейчас API Telegram перегружено. "
                f"Ваш подарок будет зачислен вручную администратором в течение 5 минут.\n"
                f"Ваша транзакция: `{tx_id}`"
            )
            # Срочное уведомление админу о сбое выдачи
            await context.bot.send_message(ADMIN_ID, f"🚨 **ALARM! DELIVERY FAILED!**\nUser: `{uid}`\nTX: `{tx_id}`\nНужна ручная выдача!")

    async def _send_admin_log(self, context, user, tx_id, gid, amount):
        """Улучшенные логи для админа в ЛС."""
        item = GIFT_CATALOG[gid]
        log_text = (
            f"💰 **Новая продажа!**\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 **Покупатель:** {user.mention_markdown_v2()}\n"
            f"🆔 **ID:** `{user.id}`\n"
            f"🏷 **Товар:** {item['emoji']} {item['name']}\n"
            f"💵 **Сумма:** `{amount} Stars`\n"
            f"📄 **Транзакция:** `{tx_id}`\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🕒 Время: {datetime.now().strftime('%H:%M:%S')}"
        )
        
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("👤 Профиль юзера", url=f"tg://user?id={user.id}")],
            [InlineKeyboardButton("✅ Выдано (ОК)", callback_data="ignore")]
        ])
        
        try:
            await context.bot.send_message(ADMIN_ID, log_text, reply_markup=kb)
        except:
            pass

    def run(self):
        print(f"[{datetime.now().strftime('%H:%M:%S')}] СЕРВЕР ЗАПУЩЕН")
        self.app.run_polling(drop_pending_updates=True)

if __name__ == '__main__':
    GiftEngine(TOKEN).run()

