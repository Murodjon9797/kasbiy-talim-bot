"""Kasbiy ta'lim huquqiy maslahatchi Telegram boti (Claude AI agent)."""
from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict, deque
from pathlib import Path

import anthropic
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import Message
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from agent import Agent
from docstore import SUPPORTED, DocStore

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
DATA_DIR = Path(os.getenv("DATA_DIR", "./data"))
SEED_DIR = Path(__file__).parent / "documents"  # repo ichidagi hujjatlar (ixtiyoriy)
HISTORY_TURNS = 3  # oxirgi nechta savol-javob eslab qolinadi

store = DocStore(DATA_DIR)
agent = Agent(store)
bot = Bot(TOKEN)
dp = Dispatcher()

history: dict[int, deque] = defaultdict(lambda: deque(maxlen=HISTORY_TURNS * 2))
user_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
rebuild_lock = asyncio.Lock()


def is_admin(m: Message) -> bool:
    return m.from_user is not None and m.from_user.id in ADMIN_IDS


async def send_long(m: Message, text: str) -> None:
    while text:
        part = text[:4000]
        if len(text) > 4000:
            cut = part.rfind("\n")
            part = text[: cut if cut > 1000 else 4000]
        await m.answer(part)
        text = text[len(part):].lstrip()


async def rebuild() -> None:
    async with rebuild_lock:
        await asyncio.to_thread(store.rebuild, [SEED_DIR])


# ---------------- buyruqlar
@dp.message(CommandStart())
async def start(m: Message):
    await m.answer(
        "Assalomu alaykum! Men kasbiy ta'lim bo'yicha me'yoriy-huquqiy hujjatlar asosida "
        "savollaringizga javob beraman.\n\n"
        "Savolingizni oddiy yozing, masalan:\n"
        "• Texnikumga qabul qilish tartibi qanday?\n"
        "• O'quvchini o'qishdan chetlashtirish asoslari nimalar?\n\n"
        "/new — yangi suhbat boshlash\n/docs — bazadagi hujjatlar"
        + ("\n\nAdmin: hujjat faylini (PDF, DOCX, TXT, HTML) yuboring — bazaga qo'shiladi. "
           "/delete <fayl nomi> — o'chirish, /reindex — qayta indekslash" if is_admin(m) else "")
    )


@dp.message(Command("new"))
async def new_chat(m: Message):
    history.pop(m.chat.id, None)
    await m.answer("Yangi suhbat boshlandi. Savolingizni yozing.")


@dp.message(Command("docs"))
async def docs(m: Message):
    d = store.list_docs()
    if not d:
        await m.answer("Bazada hujjatlar yo'q.")
        return
    await send_long(m, f"Bazada {len(d)} ta hujjat:\n" + "\n".join(f"• {n}" for n in d))


@dp.message(Command("delete"))
async def delete(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    if not command.args:
        await m.answer("Foydalanish: /delete fayl_nomi.pdf")
        return
    if store.delete(command.args.strip()):
        await rebuild()
        await m.answer("O'chirildi.")
    else:
        await m.answer("Bunday fayl topilmadi (/docs bilan nomini tekshiring).")


@dp.message(Command("reindex"))
async def reindex(m: Message):
    if not is_admin(m):
        return
    await rebuild()
    await m.answer(f"Qayta indekslandi: {len(store.list_docs())} hujjat, {len(store.chunks)} bo'lak.")


@dp.message(Command("myid"))
async def myid(m: Message):
    await m.answer(f"Sizning Telegram ID: {m.from_user.id}")


# ---------------- hujjat yuklash (faqat admin)
@dp.message(F.document)
async def upload(m: Message):
    if not is_admin(m):
        await m.answer("Hujjat yuklash faqat administratorlar uchun.")
        return
    doc = m.document
    name = doc.file_name or "hujjat"
    if Path(name).suffix.lower() not in SUPPORTED:
        await m.answer("Qo'llab-quvvatlanadigan formatlar: PDF, DOCX, TXT, MD, HTML.")
        return
    if doc.file_size and doc.file_size > 20 * 1024 * 1024:
        await m.answer("Telegram botlar 20 MB dan katta faylni yuklab ololmaydi.")
        return
    f = await bot.download(doc)
    store.save(name, f.read())
    await m.answer(f"«{name}» qabul qilindi, indekslanmoqda...")
    await rebuild()
    chunks = store.list_docs().get(Path(name).name, {}).get("chunks", 0)
    if chunks == 0:
        await m.answer("Diqqat: fayldan matn olinmadi (skaner qilingan PDF bo'lishi mumkin). "
                       "Matnli PDF yoki DOCX yuboring.")
    else:
        await m.answer(f"Tayyor! {chunks} bo'lak qo'shildi. Jami: {len(store.list_docs())} hujjat."
                       + ("" if os.getenv("DATA_DIR") else "\n\nEslatma: bepul serverda yuklangan fayl qayta "
                          "ishga tushganda o'chadi. Doimiy saqlash uchun uni GitHub'dagi documents/ papkasiga qo'shing."))


# ---------------- savol-javob
@dp.message(F.text)
async def ask(m: Message):
    lock = user_locks[m.chat.id]
    if lock.locked():
        await m.answer("Oldingi savolingizga javob tayyorlanmoqda, biroz kuting...")
        return
    async with lock:
        typing = asyncio.create_task(keep_typing(m.chat.id))
        try:
            answer = await agent.answer(m.text, list(history[m.chat.id]))
        except anthropic.RateLimitError:
            answer = "Hozir so'rovlar ko'p, bir daqiqadan keyin qayta urinib ko'ring."
        except anthropic.APIError:
            log.exception("Claude API xatosi")
            answer = "Texnik xatolik yuz berdi, birozdan keyin qayta urinib ko'ring."
        finally:
            typing.cancel()
        history[m.chat.id].extend([
            {"role": "user", "content": m.text},
            {"role": "assistant", "content": answer},
        ])
        await send_long(m, answer)


async def keep_typing(chat_id: int):
    while True:
        await bot.send_chat_action(chat_id, ChatAction.TYPING)
        await asyncio.sleep(4)


# ---------------- ishga tushirish
async def on_startup(*_):
    await rebuild()
    log.info("Indeks tayyor: %d hujjat, %d bo'lak", len(store.list_docs()), len(store.chunks))


def main():
    base_url = os.getenv("WEBHOOK_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL")
    if not base_url:  # lokal ishga tushirish: long polling
        async def run():
            await on_startup()
            await bot.delete_webhook(drop_pending_updates=True)
            await dp.start_polling(bot)
        asyncio.run(run())
        return

    # Render: webhook rejimi
    secret = os.getenv("WEBHOOK_SECRET") or TOKEN.split(":")[-1][:32]
    path = "/telegram"

    async def set_hook(_app):
        await on_startup()
        await bot.set_webhook(f"{base_url.rstrip('/')}{path}", secret_token=secret,
                              drop_pending_updates=True)

    app = web.Application()
    app.router.add_get("/", lambda _r: web.Response(text="ok"))
    SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=secret,
                         handle_in_background=True).register(app, path=path)
    setup_application(app, dp, bot=bot)
    app.on_startup.append(set_hook)
    web.run_app(app, host="0.0.0.0", port=int(os.getenv("PORT", "10000")))


if __name__ == "__main__":
    main()
