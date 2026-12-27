"""Tolerant import of plain-text / CSV word lists.

Accepted layouts (one word per line, fields separated by TAB or ``|``):

    abandon    /əˈbændən/    放弃；抛弃
    abandon | /əˈbændən/ | 放弃；抛弃 | They abandoned the plan.
    abandon, 放弃, 抛弃                 (2 or 3+ comma fields)

``word<TAB>meaning`` is the minimum.  A single-space split is used as a last
resort for lines like ``abandon 放弃``.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

PHONETIC_HINTS = ("/", "[", "ˈ", "ˌ", "ə", "ɪ", "ʊ", "æ", "ɑ", "ɔ", "ɜ", "θ", "ð", "ʃ", "ʒ", "ŋ")
HEADER_WORDS = {"word", "term", "单词", "词汇", "英文", "phrase", "vocabulary"}
NUMBER_PREFIX = re.compile(r"^\s*(?:\d{1,3}[.、)．]|[-*•])\s*")


@dataclass
class ParsedRow:
    term: str
    meaning: str
    phonetic: str = ""
    example: str = ""


@dataclass
class ParseReport:
    rows: list[ParsedRow]
    errors: list[tuple[int, str, str]]
    total_lines: int = 0

    @property
    def ok(self) -> int:
        return len(self.rows)


def decode_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            text = data.decode(enc)
            if "\ufffd" not in text:
                return text
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def read_file(path: str | Path) -> str:
    return decode_bytes(Path(path).read_bytes())


def _looks_phonetic(value: str) -> bool:
    value = value.strip()
    if not value:
        return False
    if value.startswith(("/", "[", "（", "(")) and value.endswith(("/", "]", "）", ")")):
        return True
    return sum(ch in value for ch in PHONETIC_HINTS) >= 1 and not _has_cjk(value)


def _has_cjk(value: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in value)


def _is_header(fields: list[str]) -> bool:
    first = fields[0].strip().lower()
    return first in HEADER_WORDS and any(
        field.strip().lower() in {"音标", "释义", "词义", "中文", "意思", "翻译", "含义",
                                  "meaning", "phonetic", "definition", "translation"}
        for field in fields[1:]
    )


def _clean_term(term: str) -> str:
    term = NUMBER_PREFIX.sub("", term.strip())
    return term.strip().strip("\"'").strip()


def _split_line(line: str) -> list[str]:
    if "\t" in line:
        return [p.strip() for p in line.split("\t")]
    if "|" in line:
        return [p.strip() for p in line.split("|")]
    if "｜" in line:
        return [p.strip() for p in line.split("｜")]
    if "," in line or "，" in line:
        delim = "," if "," in line else "，"
        fields = next(csv.reader([line], delimiter=delim))
        return [p.strip() for p in fields]
    if re.search(r"\s{2,}", line.strip()):
        return [p.strip() for p in re.split(r"\s{2,}", line.strip(), maxsplit=3)]
    # "word /phonetic/ meaning" with single spaces.
    m = re.match(
        r"^([A-Za-z][A-Za-z0-9'’.\- ]*?)\s+(/[^/\s]+/|\[[^\]\s]+\])\s+(.+)$",
        line.strip(),
    )
    if m:
        return [m.group(1).strip(), m.group(2).strip(), m.group(3).strip()]
    # "word bare-phonetic meaning" (hyphen, stress mark or IPA character).
    m = re.match(r"^([A-Za-z][A-Za-z0-9'’.\-]*)\s+([^\s]{1,30})\s+(.+)$", line.strip())
    if (
        m
        and _has_cjk(m.group(3))
        and re.search(r"[əˈˌɪʊæɑɔɜθðʃʒŋː\-]", m.group(2))
    ):
        return [m.group(1).strip(), m.group(2).strip(), m.group(3).strip()]
    m = re.match(r"^([A-Za-z][A-Za-z0-9'’.\- ]*?)\s+(.+)$", line.strip())
    if m:
        head, tail = m.group(1).strip(), m.group(2).strip()
        parts = tail.split()
        if len(parts) >= 2 and all(_has_cjk(p) for p in parts):
            return [head, *parts]
        return [head, tail]
    return [line.strip()]


def _to_row(fields: list[str], comma: bool = False,
            join_meanings: bool = False) -> ParsedRow:
    fields = [f for f in fields]
    while fields and not fields[-1]:
        fields.pop()
    if fields:
        # An empty phonetic/example column should not shift the meaning.
        fields = [fields[0]] + [f for f in fields[1:] if f.strip()]
    if not fields:
        raise ValueError("空行")
    term = _clean_term(fields[0])
    if not term:
        raise ValueError("缺少单词")
    rest = fields[1:]
    if not rest:
        raise ValueError("缺少释义")

    # "abandon,放弃,抛弃" - commas are meaning separators, not columns.
    if comma and not _looks_phonetic(rest[0]):
        phonetic = ""
        if (
            len(rest) >= 2
            and not _has_cjk(rest[0])
            and _has_cjk(rest[1])
            and len(rest[0]) <= 24
        ):
            phonetic = rest[0].strip().strip("[]")
            rest = rest[1:]
        meaning = "，".join(f for f in rest if f)
        if not meaning:
            raise ValueError("缺少释义")
        return ParsedRow(term=term, meaning=meaning[:200], phonetic=phonetic)

    phonetic = ""
    example = ""
    if _looks_phonetic(rest[0]):
        phonetic = rest[0].strip().strip("[]")
        rest = rest[1:]
    elif (
        len(rest) >= 2
        and not _has_cjk(rest[0])
        and _has_cjk(rest[1])
        and len(rest[0]) <= 24
    ):
        # A bare phonetic without slashes, followed by a Chinese meaning.
        phonetic = rest[0].strip().strip("[]")
        rest = rest[1:]
    if not rest:
        raise ValueError("缺少释义")
    if join_meanings and not phonetic and len(rest) >= 2 and all(
        _has_cjk(f) for f in rest
    ):
        # Space-separated Chinese meanings, e.g. "abandon 2 放弃 抛弃".
        return ParsedRow(term=term, meaning="，".join(rest)[:200], phonetic=phonetic)
    if len(rest) == 1:
        meaning = rest[0]
    elif len(rest) == 2:
        meaning, example = rest[0], rest[1]
    else:
        meaning = rest[0]
        example = " ".join(rest[1:])
    meaning = meaning.strip()
    if not meaning:
        raise ValueError("缺少释义")
    if len(meaning) > 200:
        meaning = meaning[:200]
    return ParsedRow(term=term, meaning=meaning, phonetic=phonetic,
                     example=example.strip()[:400])


def parse_text(text: str) -> ParseReport:
    rows: list[ParsedRow] = []
    errors: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    count = 0
    header_checked = False
    for lineno, raw in enumerate(lines, start=1):
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        count += 1
        fields = _split_line(line)
        if not header_checked:
            header_checked = True
            if _is_header(fields):
                continue
        comma = not any(sep in line for sep in ("\t", "|", "｜"))
        structured = any(sep in line for sep in ("\t", "|", "｜"))
        try:
            row = _to_row(fields, comma=comma, join_meanings=not structured)
        except ValueError as exc:
            errors.append((lineno, raw.strip(), str(exc)))
            continue
        key = row.term.lower()
        if key in seen:
            errors.append((lineno, raw.strip(), "列表内重复"))
            continue
        seen.add(key)
        rows.append(row)
    return ParseReport(rows=rows, errors=errors, total_lines=count)


def parse_csv_file(path: str | Path) -> ParseReport:
    text = read_file(path)
    rows: list[ParsedRow] = []
    errors: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    exported = False
    try:
        reader = csv.reader(io.StringIO(text))
        for lineno, fields in enumerate(reader, start=1):
            fields = [f.strip() for f in fields]
            if not any(fields):
                continue
            if lineno == 1 and _is_header(fields):
                exported = fields[:4] == ["单词", "音标", "释义", "例句"]
                continue
            try:
                if exported:
                    # Preserve empty phonetic/example columns and never append
                    # the exported statistics to the example or definition.
                    if len(fields) < 3 or not fields[0] or not fields[2]:
                        raise ValueError("缺少单词或释义")
                    row = ParsedRow(fields[0], fields[2], fields[1],
                                    fields[3] if len(fields) > 3 else "")
                else:
                    row = _to_row(fields, comma=True)
            except ValueError as exc:
                errors.append((lineno, ",".join(fields), str(exc)))
                continue
            key = row.term.lower()
            if key in seen:
                errors.append((lineno, row.term, "列表内重复"))
                continue
            seen.add(key)
            rows.append(row)
    except csv.Error as exc:
        errors.append((0, "", f"CSV 解析失败：{exc}"))
    return ParseReport(rows=rows, errors=errors)


def parse_file(path: str | Path) -> ParseReport:
    path = Path(path)
    if path.suffix.lower() in (".csv",):
        return parse_csv_file(path)
    return parse_text(read_file(path))


def to_tsv(rows: Iterable[ParsedRow]) -> str:
    out = []
    for row in rows:
        parts = [row.term, row.phonetic, row.meaning, row.example]
        out.append("\t".join(parts).rstrip("\t"))
    return "\n".join(out)
