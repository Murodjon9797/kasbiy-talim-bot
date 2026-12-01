"""Hujjatlarni saqlash, matnga aylantirish va BM25 qidiruv.

Hujjatlar DATA_DIR/docs ichida saqlanadi. Har ishga tushganda va har yangi
hujjat yuklanganda indeks xotirada qayta quriladi (bir necha yuz hujjat uchun
bu bir necha soniya oladi).
"""
from __future__ import annotations

import json
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

SUPPORTED = {".pdf", ".docx", ".txt", ".md", ".html", ".htm"}

# --- Kirill -> Lotin (o'zbek) — so'rov va hujjat qaysi yozuvda bo'lsa ham topilsin
_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "x", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "yu",
    "я": "ya", "ў": "o", "қ": "q", "ғ": "g", "ҳ": "h",
}
_APOS = re.compile(r"[ʻʼ‘’`´']")
_WORD = re.compile(r"[a-z0-9]+")


def normalize(text: str) -> str:
    text = text.lower()
    text = "".join(_CYR.get(ch, ch) for ch in text)
    return _APOS.sub("", text)  # o'quv / oʻquv / ўқув -> oquv


# Juda ko'p uchraydigan so'zlar qidiruvga foyda bermaydi
_STOP = set("va bilan uchun ham bu shu bir yoki emas edi deb esa lekin hamda biroq "
            "i v na s po o ob dlya ot k do iz za".split())


def tokenize(text: str) -> list[str]:
    toks = [t for t in _WORD.findall(normalize(text)) if t not in _STOP and len(t) > 1]
    # Oddiy "stemming": o'zbek qo'shimchalari ko'p, so'z boshidagi 6 harf yetarli
    return [t[:6] if len(t) > 6 else t for t in toks]


# --- Fayldan matn olish
def extract_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n".join(f"[{i + 1}-bet]\n{p.extract_text() or ''}" for i, p in enumerate(reader.pages))
    if ext == ".docx":
        import docx

        d = docx.Document(str(path))
        parts = [p.text for p in d.paragraphs]
        for table in d.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        return "\n".join(parts)
    raw = path.read_bytes()
    for enc in ("utf-8", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="ignore")
    if ext in (".html", ".htm"):
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</li>|</tr>", "\n", text)
        text = re.sub(r"<[^>]+>", " ", text)
        import html

        text = html.unescape(text)
    return text


# Moddalar bo'yicha bo'lish: "5-modda.", "Статья 5.", "5 modda"
_ARTICLE = re.compile(r"(?im)^\s*(\d+[\-\s]?(modda|модда)|(статья|modda|модда)\s+\d+)\b")


def chunk_text(text: str, target: int = 1800, overlap: int = 200) -> list[str]:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    # Avval moddalar / paragraflar bo'yicha bloklarga ajratamiz
    lines = text.split("\n")
    blocks: list[str] = []
    cur: list[str] = []
    for line in lines:
        if _ARTICLE.match(line) and cur:
            blocks.append("\n".join(cur))
            cur = []
        cur.append(line)
    if cur:
        blocks.append("\n".join(cur))

    chunks: list[str] = []
    buf = ""
    for b in blocks:
        if len(buf) + len(b) + 1 <= target:
            buf = f"{buf}\n{b}" if buf else b
            continue
        if buf:
            chunks.append(buf)
        # Juda uzun blokni bo'laklaymiz
        while len(b) > target:
            cut = b.rfind("\n", 0, target)
            if cut < target // 2:
                cut = b.rfind(" ", 0, target)
            if cut <= 0:
                cut = target
            chunks.append(b[:cut])
            b = b[max(cut - overlap, 1):]
        buf = b
    if buf:
        chunks.append(buf)
    return [c.strip() for c in chunks if c.strip()]


@dataclass
class Chunk:
    doc: str
    idx: int
    text: str
    tf: Counter
    length: int


class DocStore:
    def __init__(self, data_dir: Path):
        self.docs_dir = data_dir / "docs"
        self.docs_dir.mkdir(parents=True, exist_ok=True)
        self.meta_path = data_dir / "meta.json"
        self._lock = threading.Lock()
        self.chunks: list[Chunk] = []
        self.by_doc: dict[str, list[Chunk]] = {}
        self.df: Counter = Counter()
        self.avgdl = 1.0
        self.meta: dict[str, dict] = {}

    # ---------- indeks
    def rebuild(self, extra_dirs: list[Path] | None = None) -> None:
        files = [p for p in sorted(self.docs_dir.iterdir()) if p.suffix.lower() in SUPPORTED]
        for d in extra_dirs or []:
            if d.exists():
                files += [p for p in sorted(d.rglob("*")) if p.suffix.lower() in SUPPORTED]
        chunks: list[Chunk] = []
        meta: dict[str, dict] = {}
        for f in files:
            try:
                parts = chunk_text(extract_text(f))
            except Exception as e:  # buzilgan fayl butun botni to'xtatmasin
                print(f"[docstore] {f.name} o'qilmadi: {e}")
                continue
            for i, t in enumerate(parts):
                toks = tokenize(f"{f.stem} {t}")
                chunks.append(Chunk(f.name, i, t, Counter(toks), len(toks)))
            meta[f.name] = {"chunks": len(parts), "chars": sum(len(p) for p in parts)}
        df: Counter = Counter()
        for c in chunks:
            df.update(c.tf.keys())
        by_doc: dict[str, list[Chunk]] = {}
        for c in chunks:
            by_doc.setdefault(c.doc, []).append(c)
        with self._lock:
            self.chunks, self.by_doc, self.df, self.meta = chunks, by_doc, df, meta
            self.avgdl = (sum(c.length for c in chunks) / len(chunks)) if chunks else 1.0
        self.meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1))

    # ---------- qidiruv (BM25)
    def search(self, query: str, k: int = 6, doc: str | None = None) -> list[Chunk]:
        q = tokenize(query)
        if not q:
            return []
        with self._lock:
            pool = self.by_doc.get(doc, []) if doc else self.chunks
            n = len(self.chunks) or 1
            k1, b = 1.5, 0.75
            scored = []
            for c in pool:
                s = 0.0
                for t in q:
                    f = c.tf.get(t)
                    if not f:
                        continue
                    idf = math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                    s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * c.length / self.avgdl))
                if s > 0:
                    scored.append((s, c))
        scored.sort(key=lambda x: -x[0])
        return [c for _, c in scored[:k]]

    def get_chunk(self, doc: str, idx: int) -> Chunk | None:
        lst = self.by_doc.get(doc, [])
        return lst[idx] if 0 <= idx < len(lst) else None

    def list_docs(self) -> dict[str, dict]:
        return dict(self.meta)

    # ---------- fayllar
    def save(self, name: str, data: bytes) -> Path:
        safe = re.sub(r"[^\w.\- ()ʻ'‘’]", "_", Path(name).name).strip() or "hujjat.txt"
        p = self.docs_dir / safe
        p.write_bytes(data)
        return p

    def delete(self, name: str) -> bool:
        p = self.docs_dir / Path(name).name
        if p.exists():
            p.unlink()
            return True
        return False
