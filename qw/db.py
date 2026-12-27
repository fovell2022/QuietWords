"""SQLite persistence for the word library, review history and stats."""
from __future__ import annotations

import random
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS words (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    term           TEXT    NOT NULL,
    phonetic       TEXT    NOT NULL DEFAULT '',
    homophone      TEXT    NOT NULL DEFAULT '',
    meaning        TEXT    NOT NULL,
    example        TEXT    NOT NULL DEFAULT '',
    tag            TEXT    NOT NULL DEFAULT '',
    created_at     REAL    NOT NULL,
    updated_at     REAL    NOT NULL,
    seen_count     INTEGER NOT NULL DEFAULT 0,
    learned_at     REAL,
    pass_count     INTEGER NOT NULL DEFAULT 0,
    fail_count     INTEGER NOT NULL DEFAULT 0,
    weight         REAL    NOT NULL DEFAULT 1.0,
    last_review_at REAL,
    step           INTEGER NOT NULL DEFAULT 0,
    next_due_at    REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_words_term ON words(term COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS book_entries (
    book     TEXT NOT NULL,
    word_id  INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    phonetic TEXT,
    meaning  TEXT,
    example  TEXT,
    PRIMARY KEY (book, word_id)
);
CREATE INDEX IF NOT EXISTS ix_book_word ON book_entries(word_id);

CREATE TABLE IF NOT EXISTS reviews (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    word_id      INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    passed       INTEGER NOT NULL,
    weight_after REAL    NOT NULL,
    ts           REAL    NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_reviews_ts ON reviews(ts);
CREATE INDEX IF NOT EXISTS ix_reviews_word ON reviews(word_id);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

WEIGHT_DEFAULT = 1.0


class DuplicateWord(ValueError):
    def __init__(self, term: str):
        super().__init__(f"单词已存在：{term}")
        self.term = term


@dataclass(frozen=True)
class Word:
    id: int
    term: str
    phonetic: str
    meaning: str
    example: str
    tag: str
    created_at: float
    updated_at: float
    seen_count: int
    learned_at: float | None
    pass_count: int
    fail_count: int
    weight: float
    last_review_at: float | None
    homophone: str = ""
    step: int = 0
    next_due_at: float | None = None

    @property
    def learned(self) -> bool:
        return self.learned_at is not None

    @property
    def review_count(self) -> int:
        return self.pass_count + self.fail_count

    @property
    def status_text(self) -> str:
        if self.learned:
            return "已背"
        return "在学" if self.next_due_at is not None else "未背"

    @property
    def accuracy(self) -> float | None:
        if self.review_count == 0:
            return None
        return self.pass_count / self.review_count


@dataclass
class Stats:
    total: int = 0
    learned: int = 0
    new: int = 0
    passes: int = 0
    fails: int = 0
    today_reviews: int = 0
    today_passes: int = 0
    today_learned: int = 0

    @property
    def accuracy(self) -> float | None:
        if not self.passes + self.fails:
            return None
        return self.passes / (self.passes + self.fails)

    @property
    def learned_ratio(self) -> float:
        return self.learned / self.total if self.total else 0.0

    @property
    def today_accuracy(self) -> float | None:
        if not self.today_reviews:
            return None
        return self.today_passes / self.today_reviews


def local_midnight(ts: float | None = None) -> float:
    base = datetime.fromtimestamp(ts if ts is not None else time.time())
    return base.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        columns = {row["name"] for row in
                   self.conn.execute("PRAGMA table_info(words)")}
        if "homophone" not in columns:
            # Older databases: add the editable reading hint in place.
            self.conn.execute(
                "ALTER TABLE words ADD COLUMN homophone TEXT NOT NULL DEFAULT ''"
            )
        if "step" not in columns:
            self.conn.execute(
                "ALTER TABLE words ADD COLUMN step INTEGER NOT NULL DEFAULT 0"
            )
        if "next_due_at" not in columns:
            self.conn.execute("ALTER TABLE words ADD COLUMN next_due_at REAL")
            # Words learned before the ladder existed are due right away.
            self.conn.execute(
                "UPDATE words SET step=1, next_due_at=? "
                "WHERE learned_at IS NOT NULL", (time.time(),)
            )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_due ON words(next_due_at, id)"
        )
        if not self.meta_get("books_v1"):
            self.conn.execute(
                "INSERT OR IGNORE INTO book_entries(book,word_id) "
                "SELECT 'mine',id FROM words WHERE tag NOT IN ('ielts','starter')"
            )
            self._set_meta("books_v1", "1")
        self.conn.commit()
        self._refresh_scope()

    # ------------------------------------------------------------ meta
    def meta_get(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def meta_set(self, key: str, value: str) -> None:
        with self.conn:
            self._set_meta(key, value)

    def _set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    # ------------------------------------------------------------ books
    def _refresh_scope(self) -> None:
        # A connection-local view keeps drawing, search, review and stats on
        # the same selection. Only the lexical fields can vary across books.
        self.book = self.meta_get("active_book") or "all"
        self.conn.execute("DROP VIEW IF EXISTS temp.study_words")
        if self.book == "all":
            sql = "SELECT * FROM words"
        else:
            columns = [
                f"COALESCE(b.{key}, w.{key}) AS {key}"
                if key in ("phonetic", "meaning", "example") else f"w.{key}"
                for key in Word.__dataclass_fields__
            ]
            sql = (
                "SELECT " + ", ".join(columns) +
                " FROM book_entries b JOIN words w ON w.id=b.word_id "
                "WHERE b.book=(SELECT value FROM meta WHERE key='active_book')"
            )
        self.conn.execute("CREATE TEMP VIEW study_words AS " + sql)

    def select_book(self, book: str) -> None:
        if book == self.book:
            return
        if book not in ("all", "mine") and not self.meta_get("installed:" + book):
            raise ValueError("请先载入词库")
        with self.conn:
            self._set_meta("active_book", book)
            self._set_meta("round_state", "")
        self._refresh_scope()

    def book_counts(self) -> dict[str, tuple[int, int]]:
        rows = self.conn.execute(
            "SELECT book,COUNT(*),SUM(learned_at IS NOT NULL) FROM book_entries "
            "JOIN words ON word_id=id GROUP BY book"
        )
        counts = {r[0]: (r[1], r[2]) for r in rows}
        total, learned = self.conn.execute(
            "SELECT COUNT(*),COUNT(learned_at) FROM words"
        ).fetchone()
        counts["all"] = (total, learned)
        return counts

    def install_book(self, book: str, rows: Sequence[tuple[str, str, str, str]],
                     *, previous: Sequence[tuple[str, str, str, str]] | None = None) -> int:
        """Reuse the spelling's progress, keeping any book-specific senses.

        During v1 migration only link surviving words. Correct a field only
        if its content still matches the shipped v1 value exactly.
        """
        old = {term.lower(): (_clean(ph), _clean(meaning))
               for term, ph, meaning, _ in previous or ()}
        now = time.time()
        added = 0
        with self.conn:
            for term, ph, meaning, example in rows:
                word = self.conn.execute(
                    "SELECT id,tag,phonetic,meaning,example FROM words "
                    "WHERE term=? COLLATE NOCASE", (term,)
                ).fetchone()
                overrides = (None, None, None)
                if word is None:
                    if previous is not None:
                        continue
                    wid = self.conn.execute(
                        "INSERT INTO words(term,phonetic,meaning,example,tag,"
                        "created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                        (term, ph, meaning, example, book, now, now),
                    ).lastrowid
                    added += 1
                else:
                    wid = word["id"]
                    if word["tag"] == book:
                        before = old.get(term.lower())
                        if before:
                            self.conn.execute(
                                "UPDATE words SET phonetic=CASE WHEN phonetic=? "
                                "THEN ? ELSE phonetic END, meaning=CASE WHEN meaning=? "
                                "THEN ? ELSE meaning END WHERE id=?",
                                (before[0], ph, before[1], meaning, wid),
                            )
                    elif previous is None and not (book == "ielts" and word["tag"] == "starter"):
                        overrides = (ph or word["phonetic"], meaning, example)
                self.conn.execute(
                    "INSERT OR IGNORE INTO book_entries(book,word_id,phonetic,"
                    "meaning,example) VALUES(?,?,?,?,?)", (book, wid, *overrides)
                )
            self._set_meta("installed:" + book, "1")
            if book == "ielts":
                self._set_meta("ielts_imported", "1")
        return added

    def exclude_starters(self, rows: Sequence[tuple[str, str, str, str]]) -> None:
        """v1 seeded untagged examples, some of which did not join IELTS."""
        with self.conn:
            self.conn.executemany(
                "DELETE FROM book_entries WHERE book='mine' AND word_id IN "
                "(SELECT id FROM words WHERE term=? COLLATE NOCASE AND tag='' "
                "AND meaning=? AND example=?)",
                [(term, _clean(meaning), example) for term, _, meaning, example in rows],
            )

    def _insert_custom(self, term: str, phonetic: str, meaning: str, example: str,
                       tag: str, now: float, homophone: str = "") -> int | None:
        """Link an existing spelling if it is only a duplicate in another book."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO words(term,phonetic,homophone,meaning,example,"
            "tag,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (term, phonetic, homophone, meaning, example, tag, now, now),
        )
        if cur.rowcount:
            wid = cur.lastrowid
            overrides = (None, None, None)
        else:
            if self.book == "all" or self.get_by_term(term):
                return None
            word = self.conn.execute(
                "SELECT id,phonetic FROM words WHERE term=? COLLATE NOCASE", (term,)
            ).fetchone()
            wid = word["id"]
            overrides = (phonetic or word["phonetic"], meaning, example)
            if homophone:
                self.conn.execute(
                    "UPDATE words SET homophone=? WHERE id=? AND homophone=''",
                    (homophone, wid),
                )
        for book in {"mine", self.book} - {"all"}:
            self.conn.execute(
                "INSERT OR IGNORE INTO book_entries(book,word_id,phonetic,meaning,example) "
                "VALUES(?,?,?,?,?)", (book, wid, *overrides),
            )
        return wid

    # ------------------------------------------------------------ words
    def add_word(
        self,
        term: str,
        meaning: str,
        phonetic: str = "",
        example: str = "",
        tag: str = "",
        ts: float | None = None,
        homophone: str = "",
    ) -> int:
        term = _clean(term)
        meaning = _clean(meaning)
        if not term:
            raise ValueError("单词不能为空")
        if not meaning:
            raise ValueError("释义不能为空")
        now = ts if ts is not None else time.time()
        with self.conn:
            wid = self._insert_custom(term, _clean(phonetic), meaning, example.strip(),
                                      _clean(tag), now, _clean(homophone))
            if wid is None:
                raise DuplicateWord(term)
        return wid

    def bulk_add(
        self,
        rows: Sequence[tuple[str, str, str, str]],
        tag: str = "",
        ts: float | None = None,
    ) -> tuple[int, int, int]:
        """Insert many words in one transaction; duplicates are skipped."""
        now = ts if ts is not None else time.time()
        added = skipped = failed = 0
        with self.conn:
            for term, phonetic, meaning, example in rows:
                term = _clean(term)
                meaning = _clean(meaning)
                if not term or not meaning:
                    failed += 1
                    continue
                wid = self._insert_custom(term, _clean(phonetic), meaning, (example or "").strip(),
                                          _clean(tag), now)
                if wid is not None:
                    added += 1
                else:
                    skipped += 1
        return added, skipped, failed

    def apply_lexicon_update(
        self,
        ielts_rows: dict[str, tuple[str, str]],
        starter_rows: dict[str, str],
    ) -> int:
        """Refresh bundled phonetics/meanings while keeping learning state."""
        updated = 0
        with self.conn:
            rows = self.conn.execute(
                "SELECT id, term, tag, phonetic, meaning FROM words"
            ).fetchall()
            for row in rows:
                key = str(row["term"]).lower()
                if key in starter_rows:
                    phone = _clean(starter_rows[key])
                    if phone and phone != row["phonetic"]:
                        self.conn.execute(
                            "UPDATE words SET phonetic=? WHERE id=?",
                            (phone, row["id"]),
                        )
                        updated += 1
                    continue
                if row["tag"] != "ielts" or key not in ielts_rows:
                    continue
                phone, meaning = ielts_rows[key]
                phone, meaning = _clean(phone), _clean(meaning)
                if not phone and not meaning:
                    continue
                if ((phone and phone != row["phonetic"])
                        or (meaning and meaning != row["meaning"])):
                    self.conn.execute(
                        "UPDATE words SET phonetic=?, meaning=? WHERE id=?",
                        (phone or row["phonetic"],
                         meaning or row["meaning"], row["id"]),
                    )
                    updated += 1
        return updated

    def update_word(
        self,
        word_id: int,
        *,
        term: str | None = None,
        meaning: str | None = None,
        phonetic: str | None = None,
        example: str | None = None,
        tag: str | None = None,
        homophone: str | None = None,
    ) -> None:
        fields: dict[str, object] = {}
        if term is not None:
            fields["term"] = _clean(term)
        if meaning is not None:
            fields["meaning"] = _clean(meaning)
        if phonetic is not None:
            fields["phonetic"] = _clean(phonetic)
        if homophone is not None:
            fields["homophone"] = _clean(homophone)
        if example is not None:
            fields["example"] = example.strip()
        if tag is not None:
            fields["tag"] = _clean(tag)
        if not fields:
            return
        if "term" in fields and not fields["term"]:
            raise ValueError("单词不能为空")
        if "meaning" in fields and not fields["meaning"]:
            raise ValueError("释义不能为空")
        fields["updated_at"] = time.time()
        try:
            with self.conn:
                if self.book != "all" and self.conn.execute(
                    "SELECT 1 FROM book_entries WHERE book=? AND word_id=? "
                    "AND meaning IS NOT NULL", (self.book, word_id)
                ).fetchone():
                    # Edits to a specialist definition stay in this book.
                    local = {key: fields.pop(key) for key in ("phonetic", "meaning", "example")
                             if key in fields}
                    if local:
                        changes = ", ".join(f"{key}=?" for key in local)
                        self.conn.execute(
                            f"UPDATE book_entries SET {changes} WHERE book=? AND word_id=?",
                            (*local.values(), self.book, word_id),
                        )
                assigns = ", ".join(f"{k}=?" for k in fields)
                self.conn.execute(
                    f"UPDATE words SET {assigns} WHERE id=?",
                    (*fields.values(), word_id),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateWord(fields.get("term", "")) from exc

    def delete_words(self, ids: Iterable[int]) -> int:
        ids = [int(i) for i in ids]
        if not ids:
            return 0
        marks = ",".join("?" for _ in ids)
        with self.conn:
            cur = self.conn.execute(f"DELETE FROM words WHERE id IN ({marks})", ids)
        return cur.rowcount

    def get(self, word_id: int) -> Word | None:
        row = self.conn.execute("SELECT * FROM study_words WHERE id=?", (word_id,)).fetchone()
        return Word(**dict(row)) if row else None

    def get_by_term(self, term: str) -> Word | None:
        row = self.conn.execute(
            "SELECT * FROM study_words WHERE term=? COLLATE NOCASE", (_clean(term),)
        ).fetchone()
        return Word(**dict(row)) if row else None

    def list_words(self, search: str = "", status: str = "all",
                   tag: str | None = None) -> list[Word]:
        where, args = [], []
        search = search.strip()
        if search:
            escaped = search.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            like = f"%{escaped}%"
            where.append("(term LIKE ? ESCAPE '!' OR meaning LIKE ? ESCAPE '!' "
                         "OR phonetic LIKE ? ESCAPE '!')")
            args += [like, like, like]
        if status == "learned":
            where.append("learned_at IS NOT NULL")
        elif status == "new":
            where.append("learned_at IS NULL")
        elif status == "due":
            where.append("(next_due_at<=? OR (learned_at IS NOT NULL AND next_due_at IS NULL))")
            args.append(time.time())
        if tag:
            where.append("tag=?")
            args.append(tag)
        sql = "SELECT * FROM study_words"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY term COLLATE NOCASE ASC"
        return [Word(**dict(r)) for r in self.conn.execute(sql, args).fetchall()]

    def count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM study_words").fetchone()[0])

    def new_count(self) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM study_words WHERE learned_at IS NULL AND next_due_at IS NULL"
        ).fetchone()[0])

    def new_ids(self) -> list[int]:
        return [
            int(r[0])
            for r in self.conn.execute(
                "SELECT id FROM study_words WHERE learned_at IS NULL AND next_due_at IS NULL ORDER BY id"
            ).fetchall()
        ]

    def pick_new_ids(self, limit: int, rng: random.Random | None = None) -> list[int]:
        """New words for one round: never shown first, then random."""
        rng = rng or random
        rows = self.conn.execute(
            "SELECT id, seen_count FROM study_words WHERE learned_at IS NULL AND next_due_at IS NULL"
        ).fetchall()
        fresh = [int(r["id"]) for r in rows if int(r["seen_count"]) == 0]
        used = [int(r["id"]) for r in rows if int(r["seen_count"]) > 0]
        rng.shuffle(fresh)
        rng.shuffle(used)
        return (fresh + used)[:max(0, int(limit))]

    def unseen_ids(self, ids: Iterable[int]) -> set[int]:
        """The subset of ``ids`` that has never been shown before."""
        ids = [int(i) for i in ids]
        if not ids:
            return set()
        marks = ",".join("?" for _ in ids)
        rows = self.conn.execute(
            f"SELECT id FROM words WHERE seen_count=0 AND id IN ({marks})", ids
        ).fetchall()
        return {int(r[0]) for r in rows}

    def learned_ids(self, today: bool = False) -> list[int]:
        """Learned word ids; ``today`` limits them to since local midnight."""
        if today:
            rows = self.conn.execute(
                "SELECT id FROM study_words WHERE learned_at IS NOT NULL "
                "AND learned_at>=? ORDER BY id", (local_midnight(),)
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT id FROM study_words WHERE learned_at IS NOT NULL ORDER BY id"
            ).fetchall()
        return [int(r[0]) for r in rows]

    def due_ids(self, now: float | None = None) -> list[int]:
        """Include timed checks of unfinished words, oldest deadline first."""
        now = time.time() if now is None else now
        rows = self.conn.execute(
            "SELECT id FROM study_words WHERE next_due_at <= ? "
            "OR (learned_at IS NOT NULL AND next_due_at IS NULL) "
            "ORDER BY next_due_at, id", (now,)
        ).fetchall()
        return [int(r["id"]) for r in rows]

    def due_count(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM study_words WHERE next_due_at <= ? "
            "OR (learned_at IS NOT NULL AND next_due_at IS NULL)", (now,)
        ).fetchone()[0])

    def upcoming(self, limit: int = 5, now: float | None = None):
        """Rows the panel shows under "接下来要复习"."""
        now = time.time() if now is None else now
        return self.conn.execute(
            "SELECT term, weight, fail_count, pass_count, step, next_due_at "
            "FROM study_words WHERE learned_at IS NOT NULL OR next_due_at IS NOT NULL "
            "ORDER BY next_due_at, id LIMIT ?", (int(limit),)
        ).fetchall()

    def hardest(self, ids: list[int], limit: int = 3):
        """The most troublesome words among ``ids`` (by weight)."""
        ids = [int(i) for i in ids]
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        return self.conn.execute(
            f"SELECT term, weight, fail_count FROM words WHERE id IN ({marks}) "
            "ORDER BY weight DESC, fail_count DESC, term LIMIT ?",
            (*ids, int(limit)),
        ).fetchall()

    def daily_used(self, day: str) -> int:
        """How many new words were started on ``day`` (YYYY-MM-DD)."""
        if self.meta_get("new_day") != day:
            return 0
        try:
            return int(self.meta_get("new_count") or 0)
        except ValueError:
            return 0

    def bump_daily(self, day: str, count: int = 1) -> int:
        """Add to the day's counter, starting from zero on a new day."""
        if count <= 0:
            return self.daily_used(day)
        used = self.daily_used(day)
        with self.conn:
            self._set_meta("new_day", day)
            self._set_meta("new_count", str(used + count))
        return used + count

    # ------------------------------------------------------------ learning
    def start_learning(self, word_id: int, weight: float, now: float,
                       next_due_at: float) -> None:
        """Save a real deadline even if the current round is interrupted."""
        with self.conn:
            self.conn.execute(
                "UPDATE words SET seen_count=seen_count+1, weight=?, "
                "next_due_at=?, updated_at=? WHERE id=? AND learned_at IS NULL",
                (weight, next_due_at, now, word_id),
            )

    def mark_learned(self, word_id: int, ts: float | None = None,
                     next_due_at: float | None = None,
                     step: int = 1,
                     weight: float | None = None) -> None:
        now = ts if ts is not None else time.time()
        if next_due_at is None:
            # First rung of the ladder: a word learned now comes back tomorrow.
            next_due_at = now + 86400
        weight = WEIGHT_DEFAULT if weight is None else float(weight)
        with self.conn:
            self.conn.execute(
                "UPDATE words SET learned_at=COALESCE(learned_at, ?), "
                "last_review_at=CASE WHEN learned_at IS NULL THEN NULL ELSE last_review_at END, "
                "weight=?, step=?, next_due_at=?, seen_count=seen_count+1, "
                "updated_at=? WHERE id=?",
                (now, weight, int(step), next_due_at, now, word_id),
            )

    def mark_unlearned(self, word_id: int) -> None:
        now = time.time()
        with self.conn:
            self.conn.execute(
                "UPDATE words SET learned_at=NULL, weight=?, step=0, "
                "next_due_at=NULL, updated_at=? WHERE id=?",
                (WEIGHT_DEFAULT, now, word_id),
            )

    def bump_seen(self, word_id: int) -> None:
        now = time.time()
        with self.conn:
            self.conn.execute(
                "UPDATE words SET seen_count=seen_count+1, updated_at=? WHERE id=?",
                (now, word_id),
            )

    def set_weight(self, word_id: int, weight: float) -> None:
        """Update only the difficulty weight (used by new-word checks)."""
        now = time.time()
        with self.conn:
            self.conn.execute(
                "UPDATE words SET weight=?, updated_at=? WHERE id=?",
                (float(weight), now, word_id),
            )

    def record_review(
        self,
        word_id: int,
        passed: bool,
        weight_after: float,
        ts: float | None = None,
        step: int | None = None,
        next_due_at: float | None = None,
        *,
        practice: bool = False,
    ) -> None:
        now = ts if ts is not None else time.time()
        with self.conn:
            # Short-term relearning updates the schedule, but must not
            # inflate the review count or turn a lapse into a success.
            if passed:
                self.conn.execute(
                    "UPDATE words SET learned_at=? WHERE id=? AND learned_at IS NULL",
                    (now, word_id),
                )
            self.conn.execute(
                "UPDATE words SET pass_count=pass_count+?, fail_count=fail_count+?, "
                "weight=?, last_review_at=?, step=COALESCE(?, step), "
                "next_due_at=COALESCE(?, next_due_at), updated_at=? WHERE id=?",
                (int(passed and not practice), int(not passed and not practice), float(weight_after),
                 now, step, next_due_at, now, word_id),
            )
            if practice:
                return
            self.conn.execute(
                "INSERT INTO reviews(word_id, passed, weight_after, ts) VALUES(?,?,?,?)",
                (word_id, 1 if passed else 0, float(weight_after), now),
            )

    # ------------------------------------------------------------ stats
    def stats(self, ts: float | None = None) -> Stats:
        today = local_midnight(ts)
        row = self.conn.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(learned_at IS NOT NULL), 0) AS learned, "
            "COALESCE(SUM(pass_count), 0) AS passes, "
            "COALESCE(SUM(fail_count), 0) AS fails "
            "FROM study_words"
        ).fetchone()
        today_row = self.conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(passed), 0) AS p "
            "FROM reviews JOIN study_words w ON w.id=reviews.word_id WHERE ts>=?",
            (today,),
        ).fetchone()
        today_learned = self.conn.execute(
            "SELECT COUNT(*) FROM study_words WHERE learned_at>=?", (today,)
        ).fetchone()[0]
        total = int(row["total"])
        learned = int(row["learned"])
        return Stats(
            total=total,
            learned=learned,
            new=total - learned,
            passes=int(row["passes"]),
            fails=int(row["fails"]),
            today_reviews=int(today_row["n"]),
            today_passes=int(today_row["p"]),
            today_learned=int(today_learned),
        )

    def daily(self, days: int = 7, ts: float | None = None) -> list[dict]:
        """Review counts for the trailing `days` days, oldest first."""
        today_dt = datetime.fromtimestamp(local_midnight(ts))
        start_dt = today_dt - timedelta(days=days - 1)
        start = start_dt.timestamp()
        rows = self.conn.execute(
            "SELECT date(ts,'unixepoch','localtime') AS day, "
            "COUNT(*) AS n, COALESCE(SUM(passed),0) AS p "
            "FROM reviews JOIN study_words w ON w.id=reviews.word_id WHERE ts>=? GROUP BY day",
            (start,),
        ).fetchall()
        bucket = {r["day"]: (int(r["n"]), int(r["p"])) for r in rows}
        out = []
        names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
        for i in range(days):
            day = start_dt + timedelta(days=i)
            key = day.strftime("%Y-%m-%d")
            n, p = bucket.get(key, (0, 0))
            out.append(
                {
                    "date": day,
                    "label": names[day.weekday()],
                    "total": n,
                    "passed": p,
                    "failed": n - p,
                }
            )
        return out

    def recent_reviews(self, limit: int = 30) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT r.ts, r.passed, w.term, w.meaning FROM reviews r "
            "JOIN study_words w ON w.id=r.word_id ORDER BY r.ts DESC LIMIT ?",
            (limit,),
        ).fetchall()

    # ------------------------------------------------------------ maintenance
    def reset_progress(self) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM reviews")
            self.conn.execute(
                "UPDATE words SET learned_at=NULL, pass_count=0, fail_count=0, "
                "seen_count=0, weight=?, last_review_at=NULL, step=0, "
                "next_due_at=NULL",
                (WEIGHT_DEFAULT,),
            )
            # The saved round and today's counter no longer mean anything.
            self.conn.execute(
                "DELETE FROM meta WHERE key IN "
                "('round_state', 'new_day', 'new_count')"
            )

    def reset_word_progress(self, ids: list[int]) -> None:
        """Send learned words back to the first step, due right away."""
        now = time.time()
        with self.conn:
            for wid in ids:
                self.conn.execute(
                    "UPDATE words SET pass_count=0, fail_count=0, weight=?, "
                    "last_review_at=NULL, step=1, next_due_at=?, updated_at=? "
                    "WHERE id=? AND learned_at IS NOT NULL",
                    (WEIGHT_DEFAULT, now, now, int(wid)),
                )
                self.conn.execute(
                    "UPDATE words SET pass_count=0, fail_count=0, weight=?, "
                    "last_review_at=NULL, step=0, next_due_at=NULL, seen_count=0, "
                    "updated_at=? WHERE id=? AND learned_at IS NULL",
                    (WEIGHT_DEFAULT, now, int(wid)),
                )
                self.conn.execute("DELETE FROM reviews WHERE word_id=?",
                                  (int(wid),))

    def backup_to(self, dest: Path) -> Path:
        """Snapshot the live database into ``dest`` (WAL-safe)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        target = sqlite3.connect(str(dest))
        try:
            with target:
                self.conn.backup(target)
        finally:
            target.close()
        return dest

    def replace_from(self, candidate: Database) -> None:
        candidate.conn.backup(self.conn)
        self._refresh_scope()

    def reset_library(self) -> None:
        """Wipe words, reviews and meta so the bundled list can be re-seeded."""
        with self.conn:
            self.conn.execute("DELETE FROM reviews")
            self.conn.execute("DELETE FROM words")
            self.conn.execute("DELETE FROM meta")
            self._set_meta("books_v1", "1")
        self._refresh_scope()
        try:
            self.conn.execute("VACUUM")
        except sqlite3.Error:
            pass

    def export_rows(self) -> list[tuple]:
        return [
            (
                w.term, w.phonetic, w.meaning, w.example, w.tag,
                w.status_text, w.pass_count, w.fail_count,
                round(w.weight, 3), w.seen_count,
                datetime.fromtimestamp(w.learned_at).strftime("%Y-%m-%d %H:%M")
                if w.learned_at else "",
            )
            for w in self.list_words()
        ]

    def seed(self, rows: Sequence[tuple[str, str, str, str]]) -> int:
        """Import the bundled starter list exactly once."""
        if self.meta_get("seeded") == "1":
            return 0
        added = 0
        with self.conn:
            if self.count() == 0:
                now = time.time()
                added = self.conn.executemany(
                    "INSERT OR IGNORE INTO words(term,phonetic,meaning,example,tag,"
                    "created_at,updated_at) VALUES(?,?,?,?,'starter',?,?)",
                    [(term, ph, meaning, ex, now, now)
                     for term, ph, meaning, ex in rows if term and meaning],
                ).rowcount
            self._set_meta("seeded", "1")
        return added

    def close(self) -> None:
        try:
            self.conn.commit()
            try:
                # Keep words.db self-contained, so copying just that one file works.
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            self.conn.close()
        except Exception:
            pass
