# Kasbiy ta'lim huquqiy maslahatchi bot

Telegram bot: foydalanuvchi savol yozadi, Claude AI agenti yuklangan me'yoriy-huquqiy
hujjatlarni (qonunlar, qarorlar, nizomlar) o'zi qidirib, manbasi (hujjat, modda) bilan javob beradi.

## Qanday ishlaydi
- `docstore.py` — PDF / DOCX / TXT / HTML fayllardan matn oladi, moddalar bo'yicha bo'laklaydi,
  BM25 qidiruv indeksini quradi. Lotin va kirill yozuvi bir xil qidiriladi (ўқиш = o'qish).
- `agent.py` — Claude (`claude-opus-5-5`) agenti: `search_documents`, `read_chunk`,
  `list_documents` vositalari orqali bazani bir necha marta qidirib, faqat hujjatlarga asoslanib javob yozadi.
- `bot.py` — Telegram bot (aiogram 3). Render'da webhook, kompyuterda long polling rejimida ishlaydi.

## Hujjat qo'shish
1. **Telegram orqali (admin):** botga faylni yuboring — avtomatik bazaga qo'shiladi.
   `/docs` — ro'yxat, `/delete fayl.pdf` — o'chirish, `/reindex` — qayta indekslash.
2. **Repo orqali:** fayllarni `documents/` papkasiga qo'yib, push qiling.

Skaner qilingan (rasm) PDF'lardan matn olinmaydi — lex.uz'dan DOCX yoki matnli PDF yuklang.

## Sozlamalar (environment variables)
| Nomi | Ta'rif |
|---|---|
| `TELEGRAM_BOT_TOKEN` | @BotFather bergan token |
| `ANTHROPIC_API_KEY` | console.anthropic.com dan olingan kalit |
| `ADMIN_IDS` | hujjat yuklay oladigan Telegram ID'lar, vergul bilan (`/myid` buyrug'i ko'rsatadi) |
| `DATA_DIR` | yuklangan hujjatlar papkasi (Render'da `/var/data`) |
| `CLAUDE_MODEL` | ixtiyoriy, standart `claude-opus-5-5` |
| `CLAUDE_EFFORT` | ixtiyoriy: `low` / `medium` / `high` (standart `medium`) |

## Lokal ishga tushirish
```bash
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN=... ANTHROPIC_API_KEY=... ADMIN_IDS=123456789
python bot.py
```

## Render'ga joylash
1. Ushbu papkani GitHub repoga push qiling.
2. Render → New → Blueprint → repo'ni tanlang (`render.yaml` avtomatik o'qiladi).
3. `TELEGRAM_BOT_TOKEN`, `ANTHROPIC_API_KEY`, `ADMIN_IDS` qiymatlarini kiriting.

Render **Free** rejasida doimiy disk yo'q: Telegram orqali yuklangan hujjatlar keyingi
qayta ishga tushishgacha ishlaydi, keyin o'chadi. Doimiy hujjatlarni `documents/` papkasiga
qo'yib GitHub'ga push qiling — Render avtomatik qayta joylaydi. Free rejada bot 15 daqiqa
jim tursa uxlaydi, keyingi birinchi javob ~1 daqiqa kechikishi mumkin.
