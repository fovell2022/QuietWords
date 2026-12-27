"""Bundled books are installed locally on first selection, never over the network."""
from __future__ import annotations

from pathlib import Path

from .db import Database
from .importer import parse_file


EXAMS = {
    "cet4": "大学英语四级",
    "cet6": "大学英语六级",
    "ielts": "雅思 IELTS",
    "toefl": "托福 TOEFL",
}
FIELDS = {
    "cs": "计算机与人工智能",
    "finance": "经济金融",
    "medicine": "医学",
    "law": "法律",
    "engineering": "工程技术",
    "business": "商务职场",
}
BOOKS = {**EXAMS, **FIELDS}
TITLES = {"all": "全部已载入词库", "mine": "我的单词", **BOOKS}


def read_rows(path: Path) -> list[tuple[str, str, str, str]]:
    report = parse_file(path)
    if not report.rows or report.errors:
        raise ValueError(f"{path.name} 词表为空或有 {len(report.errors)} 行错误")
    return [(r.term, r.phonetic, r.meaning, r.example) for r in report.rows]


def install(db: Database, directory: Path, book: str, *,
            refill: bool = False) -> int:
    """Install a whole book atomically. Never re-add user deletions on launch."""
    if book not in BOOKS:
        raise ValueError("未知词库")
    if not refill and db.meta_get("installed:" + book):
        return 0
    return db.install_book(book, read_rows(directory / f"{book}.tsv"))


def initialize(db: Database, directory: Path) -> None:
    """Keep v1 word ids, custom readings, progress and deliberate deletions."""
    if not db.meta_get("installed:ielts"):
        if db.meta_get("ielts_imported") == "1":
            db.install_book("ielts", read_rows(directory / "ielts.tsv"),
                            previous=read_rows(directory / "ielts_previous.tsv"))
            db.exclude_starters(read_rows(directory / "starter.tsv"))
        else:
            if db.meta_get("seeded") != "1":
                db.seed(read_rows(directory / "starter.tsv"))
            install(db, directory, "ielts")
    if db.book not in TITLES:
        db.select_book("all")
    elif db.book in BOOKS:
        install(db, directory, db.book)
