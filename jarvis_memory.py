#!/usr/bin/env python3
"""Долговременная память J.A.R.V.I.S.

Память разделена на четыре вида:
  * fact       — факты о пользователе;
  * preference — предпочтения и привычки;
  * skill      — умения самого ассистента (команды, приёмы);
  * summary    — автоматические сводки сессий.

Записи хранятся в SQLite вместе с датой и источником.  В системный промпт
попадают не все факты, а только несколько наиболее релевантных текущей
реплике (top-k).  Релевантность считается локально, без облака: по словам,
характерным трёхграммам и небольшим смысловым группам (предпочтения, город,
работа и т. п.).  Это достаточно быстро для CPU и не требует сети.

Модуль намеренно не импортирует voice.py, чтобы его можно было использовать
из веб-пульта и тестов без загрузки sounddevice/whisper.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

KINDS = ("fact", "preference", "skill", "summary")
KIND_LABELS = {
    "fact": "факт",
    "preference": "предпочтение",
    "skill": "умение",
    "summary": "сводка",
}
KIND_ALIASES = {
    "fact": "fact", "факт": "fact", "факты": "fact",
    "preference": "preference", "предпочтение": "preference",
    "предпочтения": "preference", "привычка": "preference",
    "skill": "skill", "умение": "skill", "навык": "skill",
    "summary": "summary", "сводка": "summary", "итог": "summary",
}
DEFAULT_DB = Path(os.environ.get("JARVIS_MEMORY_DB")
                  or (Path.home() / ".jarvis_memory.sqlite")).expanduser()
DEFAULT_LEGACY = Path.home() / ".jarvis_memory.txt"

_SPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_STOPWORDS = frozenset("""
а без более бы был была были было быть в вам вас ваш ваша ваше ваши вдруг
во вот все всего всех вы где да даже для до его ее ей ему если есть еще
же за здесь и из или им их к как какая какие кем когда кто ли либо мне
может можно мой моя мое мои мы на над надо нас наш наша наше наши не него
нее ней нельзя нет ни них но ну о об один она они оно от очень по под при
про раз с сам сама само сами себе себя сейчас со совсем так такая такие
там те тебе тебя тем теми то тоже того той только том тот ту ты у уж уже
хоть чего чей чем через что чтоб чтобы чуть эта эти это этого этой этом
этот я
""".split())
_PREFIXES = (
    ("предпочтение:", "preference"), ("предпочтение -", "preference"),
    ("предпочтение —", "preference"),
    ("preference:", "preference"), ("preference -", "preference"),
    ("умение:", "skill"), ("умение -", "skill"), ("умение —", "skill"),
    ("навык:", "skill"), ("skill:", "skill"), ("skill -", "skill"),
    ("факт:", "fact"), ("факт -", "fact"), ("факт —", "fact"),
    ("fact:", "fact"), ("fact -", "fact"),
    ("сводка:", "summary"), ("summary:", "summary"),
)
_RECAP_PREFIXES = (
    "запомни, что ", "запомни что ", "запомни: ", "запомни ",
    "запомнить, что ", "запомнить что ", "запомнить: ", "запомнить ",
)
# Небольшие смысловые группы помогают, когда слова в вопросе и факте
# морфологически не совпадают: «люблю» / «кофе», «живу» / «Москва».
_CONCEPTS = (
    ("preference", ("любл", "нрав", "предпоч", "обожа", "вкус",
                    "не любл", "не нрав")),
    ("drink", ("напит", "пить", "кофе", "чай", "вода", "сок", "кола",
               "вино", "пиво")),
    ("food", ("еда", "блюдо", "пицц", "суп", "завтрак", "обед", "ужин")),
    ("music", ("музык", "песн", "трек", "жанр", "плейлист", "группа")),
    ("color", ("цвет", "красн", "син", "зелен", "черн", "бел")),
    ("city", ("жив", "город", "москв", "петербург", "адрес", "локац")),
    ("work", ("работ", "професс", "должност", "зарплат", "коллег",
              "офис", "программист", "разработ")),
    ("study", ("учусь", "учится", "образован", "универ", "школ", "курс")),
    ("name", ("зовут", "имя", "называ")),
    ("birthday", ("день рожден", "рожден", "дата рожден")),
    ("routine", ("утро", "вечер", "привычк", "расписан", "режим")),
)
_SUFFIXES = (
    "иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими",
    "ая", "яя", "ое", "ее", "ые", "ие", "ой", "ый", "ий", "ую", "юю",
    "ов", "ев", "ей", "ах", "ях", "ам", "ям", "ом", "ем", "ия", "ию",
    "ии", "ть", "ся", "сь", "ла", "ло", "ли", "ет", "ют", "ут", "ит",
    "ат", "ят", "а", "я", "о", "е", "ы", "и", "у", "ю",
)


def clean_text(text, limit: int = 4000) -> str:
    """Однострочное представление без мусорных пробелов."""
    value = _SPACE_RE.sub(" ", str(text or "")).strip()
    return value[:limit]


def normalize(text) -> str:
    """Нормализация для поиска и дедупликации."""
    value = unicodedata.normalize("NFKC", str(text or "")).casefold()
    value = value.replace("ё", "е")
    return _SPACE_RE.sub(" ", value).strip()


def _strip_prefix(text: str) -> tuple[str, str | None]:
    low = normalize(text)
    for prefix, kind in _PREFIXES:
        if low.startswith(prefix):
            return clean_text(text[len(prefix):].lstrip(" :—-")), kind
    for prefix in _RECAP_PREFIXES:
        if low.startswith(prefix):
            return clean_text(text[len(prefix):].lstrip(" :—-")), None
    return clean_text(text), None


def classify(text) -> tuple[str, str]:
    """Вернуть (вид, очищенный текст) для записи из памяти/инструмента."""
    cleaned, explicit = _strip_prefix(clean_text(text))
    if explicit:
        return explicit, cleaned
    low = normalize(cleaned)
    if re.search(r"\b(я\s+)?(люблю|предпочитаю|обожаю)\b", low):
        return "preference", cleaned
    if re.search(r"\b(мне\s+)?(нравится|не\s+нравится|не\s+люблю)\b", low):
        return "preference", cleaned
    if re.search(r"\b(мой|моя|мое|мои)\s+(любим|предпочтительн)", low):
        return "preference", cleaned
    if re.search(r"\b(любит|обожает|предпочитает|не\s+любит|"
                 r"одобрил|одобряет|требует|хочет|удобнее|привык)\b", low):
        return "preference", cleaned
    return "fact", cleaned


def _clip(text: str, limit: int) -> str:
    text = clean_text(text)
    if len(text) <= limit:
        return text
    return text[:max(1, limit - 1)].rsplit(" ", 1)[0] + "…"


def _stem(word: str) -> str:
    if len(word) <= 4:
        return word
    for suffix in _SUFFIXES:
        if len(word) - len(suffix) >= 3 and word.endswith(suffix):
            return word[:-len(suffix)]
    return word


def _terms(text: str) -> tuple[str, ...]:
    words = [w for w in _WORD_RE.findall(normalize(text))
             if len(w) >= 2 and w not in _STOPWORDS]
    return tuple(_stem(w) for w in words)


def _trigrams(text: str) -> set[str]:
    value = " ".join(normalize(text).split())
    if len(value) < 3:
        return {value} if value else set()
    return {value[i:i + 3] for i in range(len(value) - 2)}


def _concepts(text: str) -> set[str]:
    low = normalize(text)
    found: set[str] = set()
    for name, needles in _CONCEPTS:
        if any(n in low for n in needles):
            found.add(name)
    return found


def _similarity(query: str, text: str) -> float:
    qn, tn = normalize(query), normalize(text)
    if not qn or not tn:
        return 0.0
    qt, tt = set(_terms(qn)), set(_terms(tn))
    if not qt:
        return 0.0
    overlap = len(qt & tt) / len(qt)

    # Мягкое совпадение слов: «люблю» / «любит», «работа» / «работаю».
    fuzzy_hits = 0
    for q in qt:
        for t in tt:
            if q == t:
                fuzzy_hits += 1
                break
            if len(q) >= 4 and len(t) >= 4:
                if q[:4] == t[:4] or SequenceMatcher(None, q, t).ratio() >= .82:
                    fuzzy_hits += 1
                    break
    fuzzy = fuzzy_hits / len(qt)

    qg, tg = _trigrams(qn), _trigrams(tn)
    dice = (2 * len(qg & tg) / (len(qg) + len(tg))) if qg and tg else 0.0
    exact = 1.0 if qn in tn or tn in qn else 0.0
    qc, tc = _concepts(qn), _concepts(tn)
    concept = len(qc & tc) / len(qc) if qc else 0.0
    return min(1.0, .32 * overlap + .22 * fuzzy + .28 * dice
               + .10 * exact + .18 * concept)


def _stamp(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d")


def _is_persona_text(text) -> bool:
    """Служебная запись выбранной личности, а не факт о пользователе."""
    return str(text or "").lstrip().lower().startswith("[личность:")


def _as_item(row: sqlite3.Row | tuple, score: float = 0.0) -> dict:
    # Порядок колонок задан в _SELECT_ITEM.
    if isinstance(row, sqlite3.Row):
        data = dict(row)
    else:
        keys = ("id", "kind", "text", "source", "created_at", "updated_at",
                "session_id", "importance")
        data = dict(zip(keys, row))
    created = float(data.get("created_at") or 0)
    updated = float(data.get("updated_at") or created)
    return {
        "id": int(data["id"]),
        "kind": data["kind"],
        "text": data["text"],
        "source": data.get("source") or "user",
        "created_at": created,
        "updated_at": updated,
        "created": _stamp(created),
        "updated": _stamp(updated),
        "session_id": data.get("session_id"),
        "importance": float(data.get("importance") or .5),
        "kind_label": KIND_LABELS.get(data["kind"], data["kind"]),
        "score": round(float(score), 4),
    }


class MemoryStore:
    """SQLite-хранилище памяти; безопасно для пульта и ассистента сразу."""

    _SELECT_ITEM = ("id, kind, text, source, created_at, updated_at, "
                    "session_id, importance")

    def __init__(self, db_path=None, legacy_path=None, import_legacy=True):
        self.db_path = Path(db_path or DEFAULT_DB).expanduser()
        self.legacy_path = (Path(legacy_path).expanduser()
                            if legacy_path else DEFAULT_LEGACY)
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        if import_legacy and self.legacy_path != self.db_path:
            self.import_legacy()

    # --- соединение и схема -------------------------------------------------
    def _secure_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(Path(str(self.db_path) + suffix), 0o600)
            except OSError:
                pass

    @contextmanager
    def _db(self):
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=8)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=8000")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
                self._secure_files()

    def _init_db(self) -> None:
        with self._db() as conn:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    text TEXT NOT NULL,
                    norm TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'user',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    session_id TEXT,
                    importance REAL NOT NULL DEFAULT 0.5
                );
                CREATE UNIQUE INDEX IF NOT EXISTS memories_kind_norm
                    ON memories(kind, norm);
                CREATE INDEX IF NOT EXISTS memories_kind_time
                    ON memories(kind, created_at DESC);
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    started_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    ended_at REAL,
                    summary TEXT,
                    summary_at REAL,
                    summary_count INTEGER NOT NULL DEFAULT 0,
                    message_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS session_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS session_messages_sid
                    ON session_messages(session_id, id);
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
            """)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    # --- совместимость со старым .jarvis_memory.txt -------------------------
    def import_legacy(self) -> int:
        """Импортировать новый/изменённый текстовый файл, не дублируя строки."""
        path = self.legacy_path
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return 0
        with self._db() as conn:
            once = conn.execute(
                "SELECT value FROM meta WHERE key='legacy_imported'").fetchone()
            count = int(conn.execute(
                "SELECT COUNT(*) FROM memories").fetchone()[0])
            if once and count:
                # После первой миграции SQLite — основной источник истины.
                # Текстовый файл может содержать старые строки, и повторный
                # импорт после правок в пульте воскресил бы их.
                return 0
            row = conn.execute(
                "SELECT value FROM meta WHERE key='legacy_mtime'").fetchone()
            try:
                previous = float(row["value"]) if row else 0.0
            except (TypeError, ValueError):
                previous = 0.0
            if mtime <= previous + .001 and not once:
                return 0
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return 0
            imported = 0
            for line in lines:
                raw = clean_text(line.lstrip("-*• ").strip())
                if not raw:
                    continue
                kind, text = classify(raw)
                if not text:
                    continue
                norm = normalize(text)
                if not norm:
                    continue
                now = mtime
                cur = conn.execute(
                    "SELECT id FROM memories WHERE kind=? AND norm=?",
                    (kind, norm)).fetchone()
                if cur:
                    continue
                conn.execute(
                    "INSERT INTO memories(kind, text, norm, source, "
                    "created_at, updated_at, importance) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (kind, text[:4000], norm, "legacy", now, now,
                     .65 if kind == "preference" else .55))
                imported += 1
            conn.execute(
                "INSERT INTO meta(key,value) VALUES('legacy_mtime',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(mtime),))
            conn.execute(
                "INSERT INTO meta(key,value) VALUES('legacy_imported','1') "
                "ON CONFLICT(key) DO UPDATE SET value='1'")
            return imported

    def reclassify_legacy(self) -> int:
        """Разложить старые импортированные факты по видам (однократно)."""
        changed = 0
        with self._db() as conn:
            rows = conn.execute(
                "SELECT id,kind,text FROM memories WHERE source='legacy' "
                "AND kind='fact'").fetchall()
            for row in rows:
                kind, text = classify(row["text"])
                # Умения и предпочтения уже размечены при импорте; не
                # перекладываем их по словам из очищенного текста.
                if kind not in ("fact", "preference") or kind == row["kind"]:
                    continue
                if not text:
                    continue
                norm = normalize(text)
                if conn.execute(
                        "SELECT 1 FROM memories WHERE kind=? AND norm=? "
                        "AND id<>?", (kind, norm, int(row["id"]))).fetchone():
                    continue
                conn.execute(
                    "UPDATE memories SET kind=?, text=?, norm=?, updated_at=? "
                    "WHERE id=?", (kind, text, norm, time.time(),
                                   int(row["id"])))
                changed += 1
        return changed

    def mark_legacy_synced(self) -> None:
        """Запомнить mtime зеркала, чтобы не импортировать его повторно."""
        try:
            mtime = self.legacy_path.stat().st_mtime
        except OSError:
            return
        with self._db() as conn:
            conn.execute(
                "INSERT INTO meta(key,value) VALUES('legacy_mtime',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(mtime),))
            conn.execute(
                "INSERT INTO meta(key,value) VALUES('legacy_imported','1') "
                "ON CONFLICT(key) DO UPDATE SET value='1'")

    def sync_legacy(self) -> bool:
        """Переписать текстовое зеркало из SQLite после правок/удалений.

        Файл остаётся человекочитаемым, но не является вторым источником
        истины: после миграции все изменения идут в SQLite.
        """
        if self.legacy_path == self.db_path:
            return False
        if self.legacy_path.suffix.casefold() in (".sqlite", ".db"):
            return False
        prefixes = {"fact": "факт: ", "preference": "предпочтение: ",
                    "skill": "умение: "}
        try:
            items = [_as_item(r) for r in self._rows(limit=2000)]
            lines = [prefixes.get(item["kind"], "") + item["text"]
                     for item in items if item["kind"] in prefixes]
            self.legacy_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.legacy_path.with_name(
                f".{self.legacy_path.name}.{os.getpid()}.tmp")
            tmp.write_text("\n".join(lines) + ("\n" if lines else ""),
                           encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.legacy_path)
            self.mark_legacy_synced()
            return True
        except Exception:                       # noqa: BLE001
            # Зеркало вторично: сбой записи не должен отменять правку SQLite.
            return False

    # --- записи -------------------------------------------------------------
    def _find_row(self, conn, kind: str, norm: str):
        return conn.execute(
            f"SELECT {self._SELECT_ITEM} FROM memories "
            "WHERE kind=? AND norm=?", (kind, norm)).fetchone()

    def find_exact(self, text: str, kind: str | None = None) -> dict | None:
        maybe_kind, cleaned = classify(text)
        wanted = KIND_ALIASES.get(str(kind).casefold(), kind) if kind else None
        if wanted not in KINDS:
            wanted = maybe_kind
        with self._db() as conn:
            row = self._find_row(conn, wanted, normalize(cleaned))
        return _as_item(row) if row else None

    def add(self, text: str, kind: str | None = None, source: str = "user",
            session_id: str | None = None, importance: float | None = None,
            created_at: float | None = None) -> dict | None:
        cleaned = clean_text(text)
        if not cleaned:
            return None
        auto_kind, cleaned = classify(cleaned)
        wanted = KIND_ALIASES.get(str(kind).casefold()) if kind else None
        if wanted not in KINDS:
            wanted = auto_kind
        norm = normalize(cleaned)
        if not norm:
            return None
        now = float(created_at or time.time())
        if importance is None:
            importance = {"preference": .7, "skill": .55,
                          "summary": .6}.get(wanted, .55)
        with self._db() as conn:
            existing = self._find_row(conn, wanted, norm)
            if existing:
                conn.execute(
                    "UPDATE memories SET text=?, source=?, updated_at=?, "
                    "importance=MAX(importance, ?) WHERE id=?",
                    (cleaned[:4000], source, now, float(importance),
                     int(existing["id"])))
                item_id = int(existing["id"])
            else:
                cur = conn.execute(
                    "INSERT INTO memories(kind, text, norm, source, "
                    "created_at, updated_at, session_id, importance) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (wanted, cleaned[:4000], norm, source, now, now,
                     session_id, float(importance)))
                item_id = int(cur.lastrowid)
            row = conn.execute(
                f"SELECT {self._SELECT_ITEM} FROM memories WHERE id=?",
                (item_id,)).fetchone()
        return _as_item(row) if row else None

    def update(self, item_id: int, text: str | None = None,
               kind: str | None = None, source: str | None = None) -> dict | None:
        with self._db() as conn:
            row = conn.execute(
                f"SELECT {self._SELECT_ITEM} FROM memories WHERE id=?",
                (int(item_id),)).fetchone()
            if not row:
                return None
            new_text = clean_text(text) if text is not None else row["text"]
            auto_kind, new_text = classify(new_text)
            wanted = (KIND_ALIASES.get(str(kind).casefold()) if kind else None)
            if wanted not in KINDS:
                wanted = row["kind"] if text is None else auto_kind
            norm = normalize(new_text)
            if not norm:
                return None
            clash = conn.execute(
                "SELECT id FROM memories WHERE kind=? AND norm=? AND id<>?",
                (wanted, norm, int(item_id))).fetchone()
            if clash:
                raise ValueError("такая запись уже есть")
            now = time.time()
            conn.execute(
                "UPDATE memories SET kind=?, text=?, norm=?, source=?, "
                "updated_at=? WHERE id=?",
                (wanted, new_text, norm, source or row["source"], now,
                 int(item_id)))
            if wanted == "summary" and row["session_id"]:
                conn.execute(
                    "UPDATE sessions SET summary=?, summary_at=?, "
                    "summary_count=message_count WHERE id=?",
                    (new_text, now, row["session_id"]))
            row = conn.execute(
                f"SELECT {self._SELECT_ITEM} FROM memories WHERE id=?",
                (int(item_id),)).fetchone()
        result = _as_item(row) if row else None
        if result:
            self.sync_legacy()
        return result

    def _scrub_history(self, conn, item: dict) -> int:
        """Убрать удалённую запись из сохранённых реплик и сводок.

        Иначе после «забудь это» факт мог бы вернуться из истории прошлой
        сессии или из старой автосводки.
        """
        if item.get("kind") == "summary":
            return 0
        needle = normalize(item.get("text", ""))
        if not needle:
            return 0
        # Профиль/сводка могут показывать запись обрезанной с многоточием;
        # для поиска в истории достаточно заметного начала.
        if len(needle) > 40:
            needle = needle[:40]
        affected: set[str] = set()
        rows = conn.execute(
            "SELECT id,session_id,text FROM session_messages").fetchall()
        removed = 0
        for row in rows:
            if needle in normalize(row["text"]):
                conn.execute("DELETE FROM session_messages WHERE id=?",
                             (int(row["id"]),))
                affected.add(str(row["session_id"]))
                removed += 1
        # Старые сводки могли содержать эту же строку. Инвалидируем их,
        # чтобы следующая сводка собралась из оставшихся реплик.
        summaries = conn.execute(
            "SELECT id,session_id,text FROM memories WHERE kind='summary'"
        ).fetchall()
        for row in summaries:
            if needle in normalize(row["text"]):
                conn.execute("DELETE FROM memories WHERE id=?",
                             (int(row["id"]),))
                if row["session_id"]:
                    affected.add(str(row["session_id"]))
        for sid in affected:
            left = int(conn.execute(
                "SELECT COUNT(*) FROM session_messages WHERE session_id=?",
                (sid,)).fetchone()[0])
            conn.execute(
                "UPDATE sessions SET summary=NULL, summary_at=NULL, "
                "summary_count=0, message_count=? WHERE id=?",
                (left, sid))
        return removed

    def delete(self, item_id: int) -> dict | None:
        with self._db() as conn:
            row = conn.execute(
                f"SELECT {self._SELECT_ITEM} FROM memories WHERE id=?",
                (int(item_id),)).fetchone()
            if not row:
                return None
            item = _as_item(row)
            self._scrub_history(conn, item)
            conn.execute("DELETE FROM memories WHERE id=?", (int(item_id),))
            if item["kind"] == "summary" and item.get("session_id"):
                conn.execute(
                    "UPDATE sessions SET summary=NULL, summary_at=NULL, "
                    "summary_count=0 WHERE id=?", (item["session_id"],))
        if item:
            self.sync_legacy()
        return item

    def delete_many(self, item_ids) -> list[dict]:
        deleted: list[dict] = []
        for item_id in dict.fromkeys(int(i) for i in item_ids):
            item = self.delete(item_id)
            if item:
                deleted.append(item)
        return deleted

    def get(self, item_id: int) -> dict | None:
        with self._db() as conn:
            row = conn.execute(
                f"SELECT {self._SELECT_ITEM} FROM memories WHERE id=?",
                (int(item_id),)).fetchone()
        return _as_item(row) if row else None

    # --- поиск --------------------------------------------------------------
    def _rows(self, kind: str | None = None,
              kinds: tuple[str, ...] | list[str] | None = None,
              limit: int = 500) -> list[sqlite3.Row]:
        with self._db() as conn:
            params: list = []
            where = ""
            if kinds:
                marks = ",".join("?" for _ in kinds)
                where = f"WHERE kind IN ({marks})"
                params.extend(kinds)
            elif kind:
                where = "WHERE kind=?"
                params.append(kind)
            params.append(max(1, min(int(limit), 2000)))
            return list(conn.execute(
                f"SELECT {self._SELECT_ITEM} FROM memories {where} "
                "ORDER BY updated_at DESC LIMIT ?", params))

    def recent(self, limit: int = 5, kind: str | None = None,
               kinds=None) -> list[dict]:
        rows = self._rows(kind=kind, kinds=kinds, limit=limit)
        return [_as_item(row) for row in rows]

    def search(self, query: str = "", kind: str | None = None,
               kinds=None, limit: int = 5) -> list[dict]:
        limit = max(1, min(int(limit), 200))
        wanted_kinds = kinds
        if kind:
            wanted_kinds = (kind,)
        rows = self._rows(kinds=wanted_kinds, limit=1200)
        if not normalize(query):
            return [_as_item(row) for row in rows[:limit]]

        qn = normalize(query)
        qc = qn and _concepts(qn)
        now = time.time()
        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            item_kind = row["kind"]
            sim = _similarity(qn, row["text"])
            broad_pref = bool(qc and "preference" in qc
                              and item_kind == "preference")
            broad_skill = bool(qc and "skill" in qc
                               and item_kind == "skill")
            # Для прямого вопроса «что я люблю» показываем и те
            # предпочтения, где нет буквального совпадения слов.
            if sim < .055 and not broad_pref and not broad_skill:
                continue
            score = sim
            if broad_pref:
                score += .22
            if broad_skill:
                score += .10
            age_days = max(0.0, (now - float(row["created_at"] or now)) / 86400)
            score += .06 / (1.0 + age_days / 45.0)
            score += .035 * float(row["importance"] or .5)
            scored.append((score, row))
        scored.sort(key=lambda pair: (pair[0], pair[1]["updated_at"]),
                    reverse=True)
        return [_as_item(row, score) for score, row in scored[:limit]]

    def profile(self, limit: int = 8) -> list[dict]:
        rows = self._rows(kinds=("fact", "preference"), limit=200)
        rows = [r for r in rows if not _is_persona_text(r["text"])]
        rows.sort(
            key=lambda r: (r["kind"] == "preference",
                           float(r["importance"] or .5),
                           float(r["updated_at"] or 0)),
            reverse=True)
        return [_as_item(row) for row in rows[:max(1, min(limit, 30))]]

    def profile_text(self, limit: int = 5) -> str:
        items = self.profile(limit=limit)
        if not items:
            summary = self.latest_summary()
            if summary:
                return ("Пока в памяти есть только краткая сводка прошлой "
                        "сессии, сэр. Подробностей о вас я ещё не сохранил.")
            return "Пока я почти ничего о вас не знаю сэр."
        parts = []
        for item in items:
            label = KIND_LABELS.get(item["kind"], item["kind"])
            parts.append(f"{label}: {_clip(item['text'], 110)}")
        return "Вот что я помню о вас сэр: " + "; ".join(parts) + "."

    def context(self, query: str = "", limit: int = 4) -> dict:
        items = self.search(query, kinds=("fact", "preference", "skill"),
                            limit=limit) if normalize(query) else \
            self.recent(limit=limit, kinds=("fact", "preference", "skill"))
        # Личность уже подставлена отдельной строкой в system-промпт.
        # Не дублируем её старую служебную запись и чужое имя модели.
        items = [item for item in items
                 if not _is_persona_text(item.get("text"))]
        summary = self.latest_summary()
        return {"items": items, "summary": summary,
                "ids": [item["id"] for item in items]}

    @staticmethod
    def render_context(context: dict | None) -> str:
        if not context:
            return ""
        items = context.get("items") or []
        summary = context.get("summary")
        lines: list[str] = []
        if items:
            lines.append(
                "Релевантная память (используй только если это уместно; "
                "не пересказывай весь список):")
            for item in items:
                label = KIND_LABELS.get(item["kind"], item["kind"])
                lines.append(
                    f"- {label} ({item['created']}, источник: "
                    f"{item['source']}): {_clip(item['text'], 220)}")
        if summary:
            lines.append(
                f"Краткая сводка прошлой сессии ({summary['created']}, "
                f"источник: {summary['source']}): "
                + _clip(summary["text"], 650))
        return "\n".join(lines)

    # --- сводки и сессии ----------------------------------------------------
    def latest_summary(self) -> dict | None:
        rows = self._rows(kinds=("summary",), limit=1)
        return _as_item(rows[0]) if rows else None

    def begin_session(self, session_id: str | None = None) -> str:
        sid = session_id or (time.strftime("%Y%m%d-%H%M%S")
                             + "-" + uuid.uuid4().hex[:6])
        now = time.time()
        with self._db() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sessions(id,started_at,updated_at) "
                "VALUES(?,?,?)", (sid, now, now))
        return sid

    def append_message(self, session_id: str, role: str, text: str) -> None:
        if role not in ("user", "assistant") or not session_id:
            return
        cleaned = clean_text(text, 4000)
        if not cleaned:
            return
        now = time.time()
        with self._db() as conn:
            conn.execute(
                "INSERT INTO session_messages(session_id,role,text,created_at) "
                "VALUES(?,?,?,?)", (session_id, role, cleaned, now))
            conn.execute(
                "UPDATE sessions SET updated_at=?, "
                "message_count=message_count+1 WHERE id=?",
                (now, session_id))

    def session_messages(self, session_id: str, limit: int = 20,
                         newest_first: bool = True) -> list[dict]:
        if not session_id:
            return []
        limit = max(1, min(int(limit), 500))
        with self._db() as conn:
            rows = list(conn.execute(
                "SELECT role,text,created_at FROM session_messages "
                "WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (session_id, limit)))
        rows.reverse()
        out = [{"role": r["role"], "text": r["text"],
                "created": _stamp(float(r["created_at"]))} for r in rows]
        return out if not newest_first else out[-limit:]

    def save_summary(self, session_id: str, text: str,
                     source: str = "auto:summary") -> dict | None:
        text = clean_text(text, 1200)
        if not text:
            return None
        now = time.time()
        with self._db() as conn:
            # У сессии должна быть одна актуальная сводка; старые удаляем.
            old = conn.execute(
                "SELECT id FROM memories WHERE kind='summary' AND session_id=?",
                (session_id,)).fetchall()
            for row in old:
                conn.execute("DELETE FROM memories WHERE id=?",
                             (int(row["id"]),))
            cur = conn.execute(
                "INSERT INTO memories(kind,text,norm,source,created_at,"
                "updated_at,session_id,importance) VALUES(?,?,?,?,?,?,?,?)",
                ("summary", text, normalize(text), source, now, now,
                 session_id, .6))
            conn.execute(
                "UPDATE sessions SET summary=?, summary_at=?, "
                "summary_count=message_count, ended_at=? WHERE id=?",
                (text, now, now, session_id))
            item_id = int(cur.lastrowid)
            row = conn.execute(
                f"SELECT {self._SELECT_ITEM} FROM memories WHERE id=?",
                (item_id,)).fetchone()
        return _as_item(row) if row else None

    @staticmethod
    def summarize_messages(messages: list[dict], max_chars: int = 850) -> str:
        """Локальная экстрактивная сводка: без облака и без задержки LLM."""
        parts: list[str] = []
        selected = messages[-26:]
        for msg in selected:
            text = _clip(msg.get("text", ""), 190)
            if not text:
                continue
            who = ("Пользователь" if msg.get("role") == "user"
                   else "Ассистент")
            parts.append(f"{who}: {text}")
        if not parts:
            return ""
        out = " | ".join(parts)
        if len(out) <= max_chars:
            return out
        # Обрезаем по границе предложения/фрагмента, сохраняя начало и конец.
        head = out[:max_chars - 120].rsplit(" | ", 1)[0]
        tail = out[-100:]
        return (head + " … " + tail).strip()

    def ensure_summary(self, session_id: str, force: bool = False) -> str | None:
        if not session_id:
            return None
        with self._db() as conn:
            row = conn.execute(
                "SELECT summary,summary_count,message_count FROM sessions "
                "WHERE id=?", (session_id,)).fetchone()
        if not row or int(row["message_count"] or 0) <= 0:
            return None
        summary = row["summary"] or ""
        if (summary and not force
                and int(row["message_count"]) <= int(row["summary_count"] or 0)):
            return summary
        messages = self.session_messages(session_id,
                                         limit=120, newest_first=False)
        summary = self.summarize_messages(messages)
        if summary:
            self.save_summary(session_id, summary)
        return summary or None

    def maybe_summarize(self, session_id: str, every: int = 8) -> str | None:
        if not session_id:
            return None
        with self._db() as conn:
            row = conn.execute(
                "SELECT summary_count,message_count FROM sessions WHERE id=?",
                (session_id,)).fetchone()
        if not row:
            return None
        count = int(row["message_count"] or 0)
        done = int(row["summary_count"] or 0)
        if count > 0 and count >= done + max(2, int(every)):
            return self.ensure_summary(session_id, force=True)
        return None

    def previous_session(self, exclude: str | None = None) -> str | None:
        with self._db() as conn:
            if exclude:
                row = conn.execute(
                    "SELECT id FROM sessions WHERE id<>? AND message_count>0 "
                    "ORDER BY updated_at DESC LIMIT 1", (exclude,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT id FROM sessions WHERE message_count>0 "
                    "ORDER BY updated_at DESC LIMIT 1").fetchone()
        return str(row["id"]) if row else None

    def startup_context(self, exclude: str | None = None,
                        messages: int = 4, limit: int = 4) -> dict | None:
        sid = self.previous_session(exclude=exclude)
        if not sid:
            return None
        summary = self.ensure_summary(sid)
        restored = self.session_messages(sid, limit=messages,
                                         newest_first=True)
        if not summary and not restored:
            return None
        # На старте нет запроса, поэтому берём недавние/важные факты,
        # а не весь файл памяти.
        core = [item for item in self.recent(
            limit=limit, kinds=("fact", "preference"))
            if not _is_persona_text(item.get("text"))]
        summary_item = self.latest_summary()
        return {"session_id": sid, "summary": summary,
                "summary_item": summary_item, "messages": restored,
                "items": core}

    # --- обслуживание -------------------------------------------------------
    def counts(self) -> dict:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT kind,COUNT(*) AS n FROM memories GROUP BY kind").fetchall()
        data = {kind: 0 for kind in KINDS}
        data.update({row["kind"]: int(row["n"]) for row in rows})
        return data

    def all_items(self, kind: str | None = None, limit: int = 200) -> list[dict]:
        if kind and kind not in KINDS:
            kind = None
        return self.recent(limit=limit, kind=kind)

    def forget_query(self, query: str, limit: int = 3) -> list[dict]:
        hits = self.search(query, limit=limit)
        return self.delete_many([item["id"] for item in hits])

    def cleanup(self, keep_sessions: int = 40) -> None:
        """Оставить последние сессии, чтобы база не росла бесконечно."""
        with self._db() as conn:
            rows = conn.execute(
                "SELECT id FROM sessions ORDER BY updated_at DESC "
                "LIMIT -1 OFFSET ?", (max(1, int(keep_sessions)),)).fetchall()
            for row in rows:
                sid = row["id"]
                conn.execute("DELETE FROM session_messages WHERE session_id=?",
                             (sid,))
                conn.execute("DELETE FROM memories WHERE session_id=?",
                             (sid,))
                conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
