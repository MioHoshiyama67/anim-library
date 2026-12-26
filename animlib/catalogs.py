"""Каталоги пакетов анимаций: разбор, проверка, осмотр GLB/VRMA.

Расположение: `<папка данных плагина>/packs/<pack>/catalog.json` и папки категорий.
Свои пакеты пользователя лежат в `packs/local/<pack>/` и всегда получают
`local_only: true`. Битые записи каталога пропускаются с записью в журнал и в
список предупреждений — загрузка библиотеки из-за них не падает.
"""

from __future__ import annotations

import json
import logging
import re
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import bindings as bnd

# Порядок известных категорий; новые категории добавляются после них по алфавиту.
KNOWN_CATEGORIES = (
    "dances", "idle", "sitting", "walking", "workout", "work",
    "combat", "sleep", "greeting", "emotions", "spawn",
)
CATEGORY_FALLBACK_TITLE = "Прочее"
CLIP_EXTENSIONS = (".glb", ".vrma", ".fbx")
MAX_JSON_CHUNK = 32 * 1024 * 1024

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")
_CATEGORY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_STATE_RE = re.compile(r"^as_lib_[a-z0-9_]+$")

_INSPECT_CACHE: dict[tuple[str, int, int], dict] = {}
_INSPECT_LOCK = threading.Lock()


class GlbError(ValueError):
    """Файл не удалось разобрать как GLB/VRMA."""


# ── Чтение GLB и список анимаций ────────────────────────────────────────────


def read_glb_json(path: Path, *, max_json_bytes: int = MAX_JSON_CHUNK) -> dict:
    """Прочитать JSON-чанк GLB (первый чанк после заголовка)."""
    try:
        with open(path, "rb") as handle:
            header = handle.read(12)
            if len(header) < 12:
                raise GlbError("файл слишком короткий для GLB")
            magic, version, _total = struct.unpack("<4sII", header)
            if magic != b"glTF":
                raise GlbError("нет сигнатуры glTF")
            if version != 2:
                raise GlbError(f"неподдерживаемая версия GLB: {version}")
            chunk_header = handle.read(8)
            if len(chunk_header) < 8:
                raise GlbError("нет первого чанка GLB")
            chunk_len, chunk_type = struct.unpack("<I4s", chunk_header)
            if chunk_type != b"JSON":
                raise GlbError("первый чанк GLB — не JSON")
            if chunk_len > max_json_bytes:
                raise GlbError("JSON-чанк GLB слишком большой")
            raw = handle.read(chunk_len)
            if len(raw) < chunk_len:
                raise GlbError("JSON-чанк GLB обрезан")
    except OSError as exc:
        raise GlbError(f"не удалось прочитать файл: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GlbError(f"JSON-чанк GLB повреждён: {exc}") from exc
    if not isinstance(data, dict):
        raise GlbError("JSON-чанк GLB — не объект")
    return data


def gltf_animations(gltf: dict) -> list[dict]:
    """Список анимаций glTF: имя и длительность (максимум по входам сэмплеров)."""
    out: list[dict] = []
    accessors = gltf.get("accessors") or []
    for index, anim in enumerate(gltf.get("animations") or []):
        if not isinstance(anim, dict):
            continue
        name = anim.get("name")
        if not isinstance(name, str) or not name.strip():
            name = f"animation_{index}"
        duration = 0.0
        for sampler in anim.get("samplers") or []:
            if not isinstance(sampler, dict):
                continue
            try:
                acc = accessors[int(sampler.get("input"))]
            except (IndexError, TypeError, ValueError):
                continue
            if isinstance(acc, dict):
                mx = acc.get("max")
                if isinstance(mx, list) and mx and isinstance(mx[0], (int, float)):
                    duration = max(duration, float(mx[0]))
        out.append({"index": index, "name": name.strip(), "duration": round(duration, 2) if duration > 0 else None})
    return out


def inspect_glb_animations(path: Path) -> dict:
    """Осмотреть файл .glb/.vrma: `{ok, animations, error}`; результат кешируется."""
    path = Path(path)
    try:
        stat = path.stat()
        key = (str(path), int(stat.st_size), int(stat.st_mtime_ns))
    except OSError as exc:
        return {"ok": False, "animations": [], "error": f"файл недоступен: {exc}"}
    with _INSPECT_LOCK:
        cached = _INSPECT_CACHE.get(key)
    if cached is not None:
        return dict(cached)
    try:
        gltf = read_glb_json(path)
        result = {"ok": True, "animations": gltf_animations(gltf), "error": ""}
    except GlbError as exc:
        result = {"ok": False, "animations": [], "error": str(exc)}
    with _INSPECT_LOCK:
        _INSPECT_CACHE[key] = dict(result)
    return result


# ── Модель данных ───────────────────────────────────────────────────────────


@dataclass
class Clip:
    uid: str
    pack: str
    pack_title: str
    id: str
    state: str
    title: str
    title_en: str
    file: str
    abs_path: str
    category: str
    category_title: str
    mood: str = ""
    energy: str = ""
    tags: list[str] = field(default_factory=list)
    duration: float | None = None
    loop: bool = False
    fade: float = bnd.FADE_DEFAULT
    when: dict = field(default_factory=bnd.default_when)
    dance_tempos: list[str] = field(default_factory=list)
    dance_reroll: list[int] = field(default_factory=lambda: list(bnd.DANCE_REROLL))
    license: str = ""
    author: str = ""
    source: str = ""
    local_only: bool = False
    anim: str | None = None
    available: bool = True
    size: int = 0

    def to_dict(self) -> dict:
        return {
            "uid": self.uid,
            "pack": self.pack,
            "pack_title": self.pack_title,
            "id": self.id,
            "state": self.state,
            "title": self.title,
            "title_en": self.title_en,
            "file": self.file,
            "category": self.category,
            "category_title": self.category_title,
            "mood": self.mood,
            "energy": self.energy,
            "tags": list(self.tags),
            "duration": self.duration,
            "loop": bool(self.loop),
            "fade": self.fade,
            "when": dict(self.when),
            "dance": {"tempo": list(self.dance_tempos), "reroll_secs": list(self.dance_reroll)},
            "license": self.license,
            "author": self.author,
            "source": self.source,
            "local_only": bool(self.local_only),
            "anim": self.anim,
            "available": bool(self.available),
            "size": int(self.size),
        }


@dataclass
class Library:
    clips: list[Clip] = field(default_factory=list)
    by_uid: dict[str, Clip] = field(default_factory=dict)
    by_state: dict[str, Clip] = field(default_factory=dict)
    categories: list[dict] = field(default_factory=list)
    packs: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    loaded_at: float = 0.0


# ── Проверка записей каталога ───────────────────────────────────────────────


def _folder_category_title(pack_dir: Path, category: str) -> str | None:
    """Название новой категории из её папки (title.txt / category.json), если есть."""
    folder = pack_dir / category
    if not folder.is_dir():
        return None
    title_file = folder / "title.txt"
    try:
        if title_file.is_file():
            line = title_file.read_text(encoding="utf-8").splitlines()
            if line and line[0].strip():
                return line[0].strip()
    except OSError:
        pass
    meta = folder / "category.json"
    try:
        if meta.is_file():
            data = json.loads(meta.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("title"), str) and data["title"].strip():
                return data["title"].strip()
    except (OSError, json.JSONDecodeError):
        pass
    return None


def _clean_category(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cat = value.strip().lower()
    return cat if _CATEGORY_RE.match(cat) else ""


def validate_clip(
    raw: Any,
    *,
    pack_dir: Path,
    pack: dict,
    is_local: bool,
    seen_states: set[str],
    warn,
) -> Clip | None:
    """Проверить одну запись каталога. Возвращает Clip или None (с записью причины)."""
    def skip(reason: str) -> None:
        label = raw.get("id") if isinstance(raw, dict) else None
        warn(f"пакет {pack['id']}: пропущен клип {label or '?'}: {reason}")

    if not isinstance(raw, dict):
        skip("запись не объект")
        return None
    clip_id = raw.get("id")
    if not isinstance(clip_id, str) or not _ID_RE.match(clip_id.strip()):
        skip("некорректный id")
        return None
    clip_id = clip_id.strip()

    state = raw.get("state")
    if not isinstance(state, str) or not _STATE_RE.match(state.strip()):
        fixed = f"as_lib_{clip_id}"
        if state not in (None, ""):
            warn(f"пакет {pack['id']}: клип {clip_id}: состояние {state!r} не по шаблону as_lib_<id> — взято {fixed}")
        state = fixed
    state = state.strip()
    if state in seen_states:
        skip(f"состояние {state} уже занято другим клипом")
        return None
    if state != f"as_lib_{clip_id}":
        warn(f"пакет {pack['id']}: клип {clip_id}: состояние {state} не совпадает с as_lib_<id>, оставлено как в каталоге")

    file_rel = raw.get("file")
    if not isinstance(file_rel, str) or not file_rel.strip():
        skip("не указан file")
        return None
    file_rel = file_rel.strip().replace("\\", "/")
    if file_rel.startswith("/") or re.match(r"^[A-Za-z]:", file_rel) or ".." in file_rel.split("/"):
        skip(f"недопустимый путь file: {file_rel}")
        return None
    abs_path = (pack_dir / file_rel).resolve()
    try:
        in_pack = abs_path.is_relative_to(pack_dir.resolve())
    except ValueError:  # pragma: no cover - старые Python
        in_pack = str(abs_path).startswith(str(pack_dir.resolve()))
    if not in_pack:
        skip(f"file выходит за папку пакета: {file_rel}")
        return None
    if not abs_path.is_file():
        skip(f"файл не найден: {file_rel}")
        return None
    suffix = abs_path.suffix.lower()
    if suffix not in CLIP_EXTENSIONS:
        skip(f"неподдерживаемое расширение файла: {suffix}")
        return None

    category = _clean_category(raw.get("category"))
    if not category:
        if raw.get("category") not in (None, ""):
            warn(f"пакет {pack['id']}: клип {clip_id}: категория {raw.get('category')!r} некорректна — отнесён в other")
        category = "other"

    title_en = raw.get("title_en") if isinstance(raw.get("title_en"), str) else ""
    title = raw.get("title") if isinstance(raw.get("title"), str) and raw.get("title").strip() else ""
    if not title:
        title = title_en.strip() or clip_id

    duration: float | None = None
    if isinstance(raw.get("duration"), (int, float)) and not isinstance(raw.get("duration"), bool):
        value = float(raw["duration"])
        if 0 <= value < 3600:
            duration = round(value, 2)

    loop = bool(raw.get("loop", False)) if isinstance(raw.get("loop"), (bool, int)) else False
    fade = bnd.clamp_fade(raw.get("fade", bnd.FADE_DEFAULT))

    when, when_warnings = bnd.normalize_when(raw.get("when"))
    for message in when_warnings:
        warn(f"пакет {pack['id']}: клип {clip_id}: {message}")

    # Танец: выбор темпа музыки (медленная / средняя / быстрая) и частота смены.
    dance_raw = raw.get("dance") if isinstance(raw.get("dance"), dict) else {}
    tempo_raw = dance_raw.get("tempo", dance_raw.get("music"))
    if tempo_raw is None:
        tempo_raw = when.get("music") or []
    if isinstance(tempo_raw, str):
        tempo_raw = [tempo_raw]
    tempos: list[str] = []
    if isinstance(tempo_raw, (list, tuple)):
        for item in tempo_raw:
            name = str(item).strip().lower()
            if name in bnd.MUSIC_BANDS and name not in tempos:
                tempos.append(name)
            elif name not in bnd.MUSIC_BANDS:
                warn(f"пакет {pack['id']}: клип {clip_id}: неизвестный темп танца {item!r} пропущен")
    tempos = [b for b in bnd.MUSIC_BANDS if b in tempos]
    reroll_raw = dance_raw.get("reroll_secs", when.get("reroll_secs"))
    dance_reroll = bnd.clamp_reroll(reroll_raw if reroll_raw is not None else bnd.DANCE_REROLL)
    if category == bnd.DANCES_CATEGORY:
        if not tempos:
            tempos = list(bnd.MUSIC_BANDS)
        when["music"] = list(tempos)
        when["reroll_secs"] = list(dance_reroll)
    else:
        dance_reroll = list(bnd.DANCE_REROLL)

    tags_raw = raw.get("tags")
    tags: list[str] = []
    if isinstance(tags_raw, list):
        for tag in tags_raw:
            if isinstance(tag, str) and tag.strip() and tag.strip() not in tags:
                tags.append(tag.strip())
    tags = tags[:12]

    anim = raw.get("anim") if isinstance(raw.get("anim"), str) and raw.get("anim").strip() else None
    anim_name = anim.strip() if anim else None
    if suffix in (".glb", ".vrma"):
        info = inspect_glb_animations(abs_path)
        if info["ok"] and info["animations"]:
            names = [a["name"] for a in info["animations"]]
            if anim_name and anim_name not in names:
                warn(f"пакет {pack['id']}: клип {clip_id}: анимация {anim_name!r} не найдена в файле — взята первая")
                anim_name = names[0]
            if not anim_name:
                anim_name = names[0]
            if duration is None and len(info["animations"]) == 1 and info["animations"][0]["duration"] is not None:
                duration = info["animations"][0]["duration"]
        elif info["ok"] and not info["animations"]:
            warn(f"пакет {pack['id']}: клип {clip_id}: в файле {file_rel} нет анимаций")
            return None
        elif not info["ok"]:
            warn(f"пакет {pack['id']}: клип {clip_id}: файл {file_rel} не читается как GLB ({info['error']})")
            return None
    elif anim_name is None:
        anim_name = None

    try:
        size = abs_path.stat().st_size
    except OSError:
        size = 0

    license_name = raw.get("license") if isinstance(raw.get("license"), str) else pack.get("license", "")
    author = raw.get("author") if isinstance(raw.get("author"), str) else pack.get("author", "")
    source = raw.get("source") if isinstance(raw.get("source"), str) else pack.get("source", "")

    local_only = True if is_local else bool(raw.get("local_only", False))

    return Clip(
        uid=f"{pack['id']}:{clip_id}",
        pack=pack["id"],
        pack_title=pack.get("name") or pack["id"],
        id=clip_id,
        state=state,
        title=title.strip(),
        title_en=title_en.strip() or (anim_name or ""),
        file=file_rel,
        abs_path=str(abs_path),
        category=category,
        category_title=category,  # заполняется после сбора категорий
        mood=raw.get("mood") if isinstance(raw.get("mood"), str) else "",
        energy=raw.get("energy") if isinstance(raw.get("energy"), str) else "",
        tags=tags,
        duration=duration,
        loop=loop,
        fade=fade,
        when=when,
        dance_tempos=tempos if category == bnd.DANCES_CATEGORY else [],
        dance_reroll=dance_reroll,
        license=license_name or "",
        author=author or "",
        source=source or "",
        local_only=local_only,
        anim=anim_name,
        available=True,
        size=size,
    )


# ── Загрузка библиотеки ─────────────────────────────────────────────────────


def _pack_dirs(packs_dir: Path, *, shipped_only: bool = False) -> list[tuple[Path, bool]]:
    """Папки пакетов: сначала встроенные (по имени), потом `local/<pack>`.

    ``shipped_only=True`` пропускает пользовательские пакеты из `packs/local/`
    (нужно проверкам поставляемой библиотеки: свои пакеты у каждого свои).
    """
    out: list[tuple[Path, bool]] = []
    if not packs_dir.is_dir():
        return out
    for child in sorted(packs_dir.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir():
            continue
        if child.name == "local":
            if shipped_only:
                continue
            for sub in sorted(child.iterdir(), key=lambda p: p.name.lower()):
                if sub.is_dir():
                    out.append((sub, True))
        else:
            out.append((child, False))
    return out


def load_library(paths, logger: logging.Logger | None = None, *, shipped_only: bool = False) -> Library:
    """Ленивая загрузка всех пакетов из `<папка плагина>/packs`."""
    log = logger or logging.getLogger("animlib.catalogs")
    lib = Library(loaded_at=time.time())
    warnings: list[str] = []

    def warn(message: str) -> None:
        warnings.append(message)
        log.warning("anim-library: %s", message)

    packs_dir = Path(paths.packs_dir)
    if not packs_dir.is_dir():
        message = f"Папка пакетов не найдена: {packs_dir}"
        lib.errors.append(message)
        warn(message)
        lib.warnings = warnings
        return lib

    declared_titles: dict[str, str] = {}
    declared_order: list[str] = []
    used_states: set[str] = set()
    used_uids: set[str] = set()
    category_counts: dict[str, int] = {}
    pack_dirs = _pack_dirs(packs_dir, shipped_only=shipped_only)
    if not pack_dirs:
        warn(f"В папке пакетов нет ни одного пакета: {packs_dir}")

    for pack_dir, is_local in pack_dirs:
        catalog_path = pack_dir / "catalog.json"
        if not catalog_path.is_file():
            warn(f"папка {pack_dir.name}: нет catalog.json — пакет пропущен")
            continue
        try:
            data = json.loads(catalog_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            warn(f"пакет {pack_dir.name}: catalog.json не читается ({exc}) — пакет пропущен")
            continue
        if not isinstance(data, dict):
            warn(f"пакет {pack_dir.name}: catalog.json — не объект, пакет пропущен")
            continue
        schema = data.get("schema")
        if schema != 1:
            warn(f"пакет {pack_dir.name}: схема каталога {schema!r} не поддерживается (нужна 1) — пакет пропущен")
            continue
        pack_id = pack_dir.name if is_local else (data.get("pack") if isinstance(data.get("pack"), str) and data.get("pack").strip() else pack_dir.name)
        # Для встроенных пакетов id пакета — имя папки (совпадает с catalog.pack в примерах).
        pack = {
            "id": pack_id,
            "name": data.get("name") if isinstance(data.get("name"), str) and data.get("name").strip() else pack_id,
            "author": data.get("author") if isinstance(data.get("author"), str) else "",
            "license": data.get("license") if isinstance(data.get("license"), str) else "",
            "source": data.get("source") if isinstance(data.get("source"), str) else "",
            "local_only": bool(is_local),
            "dir": str(pack_dir),
        }

        categories_raw = data.get("categories")
        pack_categories: dict[str, str] = {}
        if isinstance(categories_raw, dict):
            for cat_id, meta in categories_raw.items():
                cat = _clean_category(cat_id)
                if not cat:
                    continue
                title = meta.get("title") if isinstance(meta, dict) and isinstance(meta.get("title"), str) else ""
                pack_categories[cat] = title.strip() or _folder_category_title(pack_dir, cat) or cat
                if cat not in declared_order:
                    declared_order.append(cat)
                if cat not in declared_titles or (declared_titles[cat] == cat and pack_categories[cat] != cat):
                    declared_titles[cat] = pack_categories[cat]

        clips_raw = data.get("clips")
        if not isinstance(clips_raw, list):
            warn(f"пакет {pack_id}: поле clips не список — пакет пропущен")
            continue

        pack_clip_count = 0
        for raw in clips_raw:
            clip = validate_clip(
                raw, pack_dir=pack_dir, pack=pack, is_local=is_local,
                seen_states=used_states, warn=warn,
            )
            if clip is None:
                continue
            if clip.uid in used_uids:
                warn(f"пакет {pack_id}: клип {clip.id}: uid уже занят — пропущен")
                continue
            used_states.add(clip.state)
            used_uids.add(clip.uid)
            # Категория могла встретиться только в клипах и не быть объявленной.
            if clip.category not in declared_order:
                declared_order.append(clip.category)
            if clip.category not in declared_titles:
                declared_titles[clip.category] = _folder_category_title(pack_dir, clip.category) or clip.category
            clip.category_title = pack_categories.get(clip.category) or declared_titles.get(clip.category) or clip.category
            category_counts[clip.category] = category_counts.get(clip.category, 0) + 1
            lib.clips.append(clip)
            lib.by_uid[clip.uid] = clip
            lib.by_state[clip.state] = clip
            pack_clip_count += 1

        lib.packs.append({
            "id": pack_id,
            "name": pack["name"],
            "author": pack["author"],
            "license": pack["license"],
            "source": pack["source"],
            "local_only": pack["local_only"],
            "clips": pack_clip_count,
        })

    # Категории: сначала известные в привычном порядке, потом новые по алфавиту.
    all_cats = set(declared_order) | set(category_counts)
    known = [c for c in KNOWN_CATEGORIES if c in all_cats]
    extra = sorted(c for c in all_cats if c not in KNOWN_CATEGORIES)
    for cat in known + extra:
        title = declared_titles.get(cat) or cat
        if cat == "other" and title == "other":
            title = CATEGORY_FALLBACK_TITLE
        lib.categories.append({
            "id": cat,
            "title": title,
            "count": category_counts.get(cat, 0),
        })

    # Обновить название категории у клипов (если категория объявлена в другом пакете).
    titles = {c["id"]: c["title"] for c in lib.categories}
    for clip in lib.clips:
        clip.category_title = titles.get(clip.category, clip.category)

    lib.warnings = warnings
    return lib


def slugify(text: str, *, fallback: str = "clip", max_len: int = 32) -> str:
    """Латинский slug для id/папок (кириллица транслитерируется)."""
    table = {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
        "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
        "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
        "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
        "я": "ya",
    }
    out: list[str] = []
    for ch in (text or "").lower():
        if ch in table:
            out.append(table[ch])
        elif ch.isascii() and (ch.isalnum()):
            out.append(ch)
        else:
            out.append("_")
    slug = re.sub(r"_+", "_", "".join(out)).strip("_")
    slug = re.sub(r"[^a-z0-9_]", "_", slug)
    slug = slug[:max_len].strip("_")
    return slug or fallback
