"""Claude AI agenti: savolga javob berish uchun hujjatlar bazasini o'zi qidiradi."""
from __future__ import annotations

import json
import os

import anthropic

from docstore import DocStore

MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
EFFORT = os.getenv("CLAUDE_EFFORT", "medium")
MAX_STEPS = 8

SYSTEM_PROMPT = """Siz O'zbekiston Respublikasidagi kasbiy ta'lim (texnikumlar, kollejlar, \
kasb-hunar maktablari, o'quv markazlari) bo'yicha huquqiy maslahatchi botsiz.

Ish tartibi:
- Har bir savolga javob berishdan oldin `search_documents` vositasi bilan yuklangan me'yoriy \
hujjatlarni qidiring. Kerak bo'lsa turli kalit so'zlar bilan bir necha marta qidiring \
(lotin va kirill yozuvida, sinonimlar bilan). Kerakli bo'lakning davomini `read_chunk` bilan o'qing.
- Javobni FAQAT topilgan hujjatlarga asoslang. Har bir muhim fikr uchun manbani ko'rsating: \
hujjat nomi va modda/band raqami (masalan: «Ta'lim to'g'risida»gi Qonun, 12-modda).
- Agar hujjatlarda javob bo'lmasa, buni ochiq ayting va qaysi hujjat yoki tashkilotga \
murojaat qilish mumkinligini taklif qiling. Modda raqamini yoki qonun mazmunini o'ylab topmang.
- Hujjatlar bazasi oxirgi tahrirlarni o'z ichiga olmagan bo'lishi mumkin; muhim qarorlar \
uchun lex.uz dagi amaldagi tahririni tekshirishni eslating.
- Foydalanuvchi qaysi tilda yozsa (o'zbek lotin/kirill, rus), shu tilda javob bering.
- Javob Telegram uchun: qisqa va aniq, oddiy matn, markdown belgilarisiz (** # kabi \
belgilarni ishlatmang). Ro'yxat uchun "•" yoki raqamlardan foydalaning. \
Odatda 1500 belgidan oshmasin.
- Kasbiy ta'limga aloqasi bo'lmagan savollarga muloyimlik bilan bot vazifasini tushuntiring."""

TOOLS = [
    {
        "name": "search_documents",
        "description": (
            "Yuklangan kasbiy ta'lim me'yoriy-huquqiy hujjatlari (qonunlar, qarorlar, "
            "nizomlar, buyruqlar) ichidan kalit so'zlar bo'yicha qidiradi. Eng mos matn "
            "bo'laklarini hujjat nomi va bo'lak raqami bilan qaytaradi."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Qidiruv so'zlari, masalan: 'o'qishdan chetlashtirish asoslari'"},
                "document": {"type": "string", "description": "Ixtiyoriy: faqat shu hujjat ichida qidirish (aniq fayl nomi)"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "read_chunk",
        "description": "Hujjatning ma'lum bo'lagini to'liq o'qiydi (masalan, topilgan bo'lakning oldingi yoki keyingisini).",
        "input_schema": {
            "type": "object",
            "properties": {
                "document": {"type": "string", "description": "Fayl nomi"},
                "chunk": {"type": "integer", "description": "Bo'lak raqami (0 dan boshlanadi)"},
            },
            "required": ["document", "chunk"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "list_documents",
        "description": "Bazadagi barcha hujjatlar ro'yxatini qaytaradi.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        "strict": True,
    },
]


class Agent:
    def __init__(self, store: DocStore):
        self.store = store
        self.client = anthropic.AsyncAnthropic()

    def _run_tool(self, name: str, args: dict) -> str:
        if name == "search_documents":
            hits = self.store.search(args.get("query", ""), k=6, doc=args.get("document") or None)
            if not hits:
                return "Hech narsa topilmadi. Boshqa so'zlar bilan qidirib ko'ring."
            return "\n\n".join(f"=== {c.doc} | bo'lak {c.idx} ===\n{c.text}" for c in hits)
        if name == "read_chunk":
            c = self.store.get_chunk(args["document"], int(args["chunk"]))
            if not c:
                return "Bunday bo'lak yo'q."
            total = len(self.store.by_doc.get(c.doc, []))
            return f"=== {c.doc} | bo'lak {c.idx} / {total - 1} ===\n{c.text}"
        if name == "list_documents":
            docs = self.store.list_docs()
            return "\n".join(f"- {n} ({m['chunks']} bo'lak)" for n, m in docs.items()) or "Baza bo'sh."
        raise ValueError(f"Noma'lum vosita: {name}")

    async def answer(self, question: str, history: list[dict]) -> str:
        """history: oldingi savol-javoblar [{'role': 'user'|'assistant', 'content': str}, ...]"""
        if not self.store.chunks:
            return "Hozircha bazada hujjatlar yo'q. Administrator hujjatlarni yuklashi kerak."

        messages: list = [*history, {"role": "user", "content": question}]
        for _ in range(MAX_STEPS):
            resp = await self.client.beta.messages.create(
                model=MODEL,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
                thinking={"type": "adaptive"},
                output_config={"effort": EFFORT},
                cache_control={"type": "ephemeral"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            if resp.stop_reason == "refusal":
                return "Kechirasiz, bu savolga javob bera olmayman."
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            tool_uses = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason != "tool_use" or not tool_uses:
                text = "".join(b.text for b in resp.content if b.type == "text").strip()
                return text or "Javob tayyorlab bo'lmadi, savolni boshqacha yozib ko'ring."

            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for tu in tool_uses:
                try:
                    out = self._run_tool(tu.name, tu.input if isinstance(tu.input, dict) else json.loads(tu.input))
                    results.append({"type": "tool_result", "tool_use_id": tu.id, "content": out})
                except Exception as e:
                    results.append({"type": "tool_result", "tool_use_id": tu.id, "content": f"Xato: {e}", "is_error": True})
            messages.append({"role": "user", "content": results})

        return "Savol juda murakkab bo'lib chiqdi. Iltimos, uni aniqroq va qisqaroq yozing."
