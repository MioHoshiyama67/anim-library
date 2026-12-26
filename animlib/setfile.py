"""Работа с набором персонажа: свой блок между маркерами, .bak и атомарная запись.

Правила:
- библиотека меняет только свой блок `# anim-library: begin` … `# anim-library: end`;
  всё остальное содержимое файла остаётся байт-в-байт;
- перед любой записью существующего файла создаётся резервная копия `<имя>.bak`;
- запись атомарная: временный файл в той же папке → `os.replace`.
"""

from __future__ import annotations

import os
import tempfile
import tomllib
from pathlib import Path

BEGIN_MARK = "# anim-library: begin"
END_MARK = "# anim-library: end"


class SetFileError(Exception):
    """Ошибка чтения или записи файла набора."""


# ── Блок между маркерами ────────────────────────────────────────────────────


def find_blocks(text: str) -> list[tuple[int, int]]:
    """Найти блоки библиотеки.

    Возвращает пары ``(начало_строки_begin, конец_после_строки_end)`` в символах
    исходной строки. Незакрытый блок считается идущим до конца файла.
    """
    blocks: list[tuple[int, int]] = []
    offset = 0
    begin_at: int | None = None
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped == BEGIN_MARK:
            if begin_at is not None:
                blocks.append((begin_at, offset))
            begin_at = offset
        elif stripped == END_MARK and begin_at is not None:
            blocks.append((begin_at, offset + len(line)))
            begin_at = None
        offset += len(line)
    if begin_at is not None:
        blocks.append((begin_at, len(text)))
    return blocks


def has_block(text: str) -> bool:
    return bool(find_blocks(text))


def block_body(text: str) -> str | None:
    """Тело первого блока (строки между маркерами) или None."""
    blocks = find_blocks(text)
    if not blocks:
        return None
    start, end = blocks[0]
    chunk = text[start:end]
    lines = chunk.splitlines()
    inner = []
    seen_begin = False
    for line in lines:
        stripped = line.strip()
        if stripped == BEGIN_MARK:
            seen_begin = True
            continue
        if stripped == END_MARK:
            break
        if seen_begin:
            inner.append(line)
    return "\n".join(inner)


def remove_blocks(text: str) -> str:
    """Убрать все блоки библиотеки вместе с добавленным перед ними переводом строки.

    Если блока нет — возвращает строку без изменений. Вставка всегда добавляет
    ровно один ``\\n`` перед строкой `# anim-library: begin`, поэтому удаление
    этого перевода строки возвращает исходный текст байт-в-байт.
    """
    blocks = find_blocks(text)
    if not blocks:
        return text
    out: list[str] = []
    pos = 0
    for start, end in blocks:
        if start < pos:
            continue
        cut = start
        if cut > pos and text[cut - 1] == "\n":
            cut -= 1
        out.append(text[pos:cut])
        pos = end
    out.append(text[pos:])
    return "".join(out)


def make_block(body: str) -> str:
    """Собрать блок с маркерами. ``body`` — строки между маркерами."""
    body = body.strip("\n")
    return f"{BEGIN_MARK}\n{body}\n{END_MARK}\n"


def insert_block(base: str, body: str) -> str:
    """Вставить блок библиотеки в конец набора (старый свой блок заменяется)."""
    cleaned = remove_blocks(base)
    if not body.strip():
        return cleaned
    block = make_block(body)
    if not cleaned:
        return block
    return cleaned + "\n" + block


def validate_toml(text: str) -> tuple[bool, str]:
    """Проверка, что текст — корректный TOML (через стандартный tomllib)."""
    try:
        tomllib.loads(text)
        return True, ""
    except tomllib.TOMLDecodeError as exc:  # pragma: no cover - зависит от версии Python
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


# ── Чтение и запись ─────────────────────────────────────────────────────────


def decode_exact(raw: bytes) -> tuple[str, bool]:
    """Декодировать UTF-8, запомнив наличие BOM."""
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig" if bom else "utf-8")
    except UnicodeDecodeError as exc:
        raise SetFileError(f"файл не в кодировке UTF-8: {exc}") from exc
    return text, bom


def encode_exact(text: str, bom: bool = False) -> bytes:
    return text.encode("utf-8-sig" if bom else "utf-8")


def read_text_exact(path: Path) -> tuple[str, bool]:
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise SetFileError(f"не удалось прочитать {path}: {exc}") from exc
    return decode_exact(raw)


def backup_path(path: Path) -> Path:
    path = Path(path)
    return path.with_name(path.name + ".bak")


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".ani-lib.tmp", dir=str(parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, *, bom: bool = False, backup: bool = True) -> bool:
    """Атомарно записать текст; перед записью сделать `.bak` из текущего содержимого.

    Возвращает True, если файл изменился и был записан; False — если содержимое
    уже совпадало (тогда ничего не пишется и резервная копия не создаётся).
    """
    path = Path(path)
    data = encode_exact(text, bom)
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        current = None
    except OSError as exc:
        raise SetFileError(f"не удалось прочитать {path}: {exc}") from exc
    if current == data:
        return False
    if backup and current is not None:
        try:
            _atomic_write_bytes(backup_path(path), current)
        except OSError as exc:
            raise SetFileError(f"не удалось создать резервную копию {backup_path(path)}: {exc}") from exc
    try:
        _atomic_write_bytes(path, data)
    except OSError as exc:
        raise SetFileError(f"не удалось записать {path}: {exc}") from exc
    return True
