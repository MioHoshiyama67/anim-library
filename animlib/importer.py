"""Импорт своих анимаций (.glb / .vrma / .fbx) в `packs/local/<id>/`.

Файл принимается по частям (base64-кусками), чтобы не упираться в лимит
gRPC-сообщения; для `.glb`/`.vrma` читается JSON-чанк и список анимаций внутри.
Всё импортированное получает `local_only: true` и остаётся только на этом
компьютере. Импорт не трогает набор персонажа и уже включённые состояния.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any

from . import bindings as bnd
from . import catalogs
from .setfile import atomic_write_text

CHUNK_SIZE = 384 * 1024
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
ALLOWED_EXTENSIONS = (".glb", ".vrma", ".fbx")
UPLOAD_TTL_SECONDS = 24 * 3600
MAX_TITLE = 120

# Все свои анимации живут в одной папке «Мои анимации» (packs/local/moi_animatsii)
# и в одной категории библиотеки «Мои анимации» — туда попадает только импорт.
MY_PACK_TITLE = "Мои анимации"
MY_PACK_ID = "moi_animatsii"
MY_CATEGORY = "my_animations"
MY_CATEGORY_TITLE = "Мои анимации"

_UPLOAD_ID_RE = re.compile(r"^[a-f0-9]{32}$")
# Категории, клипы которых по умолчанию зациклены.
LOOPING_CATEGORIES = ("idle", "walking", "dances", "sitting", "workout")


def _safe_file_name(name: str) -> str:
    raw = str(name or "").replace("\\", "/").split("/")[-1]
    raw = re.sub(r"[\x00-\x1f<>:\"|?*]+", "_", raw).strip(" .")
    if len(raw) > 120:
        stem, dot, ext = raw.rpartition(".")
        raw = (stem[: 110] + dot + ext[:8]) if dot else raw[:120]
    return raw or "file.glb"


def _stem(name: str) -> str:
    return Path(name).stem


def _fbx_has_animation(path: Path) -> bool:
    """Есть ли в FBX анимационные дорожки (AnimationStack + AnimationCurve)."""
    has_stack = False
    has_curve = False
    try:
        with open(path, "rb") as handle:
            tail = b""
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                data = tail + chunk
                if b"AnimationStack" in data or b"AnimStack" in data:
                    has_stack = True
                if b"AnimationCurve" in data:
                    has_curve = True
                if has_stack and has_curve:
                    return True
                tail = data[-32:]
    except OSError:
        return False
    return False


def inspect_upload(path: Path, ext: str, original_name: str) -> dict:
    """Что за клипы лежат в загруженном файле."""
    ext = ext.lower()
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        return {"ok": False, "kind": ext.lstrip("."), "clips": [], "error": f"файл недоступен: {exc}", "size": 0}
    if size <= 0:
        return {"ok": False, "kind": ext.lstrip("."), "clips": [], "error": "файл пустой", "size": 0}
    stem = _stem(original_name) or "clip"
    if ext in (".glb", ".vrma"):
        info = catalogs.inspect_glb_animations(path)
        if not info["ok"]:
            return {"ok": False, "kind": ext.lstrip("."), "clips": [], "error": f"файл не читается как GLB: {info['error']}", "size": size}
        animations = info["animations"]
        if ext == ".glb":
            if not animations:
                return {"ok": False, "kind": "glb", "clips": [], "error": "в GLB не найдено ни одной анимации", "size": size}
            clips = [
                {"index": a["index"], "name": a["name"], "title": a["name"], "duration": a["duration"]}
                for a in animations
            ]
            return {"ok": True, "kind": "glb", "clips": clips, "error": "", "size": size}
        # .vrma: обычно одна анимация; если список пуст — один клип по имени файла.
        if animations:
            clips = [
                {"index": a["index"], "name": a["name"], "title": a["name"], "duration": a["duration"]}
                for a in animations
            ]
        else:
            clips = [{"index": None, "name": stem, "title": stem, "duration": None}]
        return {"ok": True, "kind": "vrma", "clips": clips, "error": "", "size": size}
    if ext == ".fbx":
        try:
            head = path.read_bytes()[:64]
        except OSError as exc:
            return {"ok": False, "kind": "fbx", "clips": [], "error": f"файл недоступен: {exc}", "size": size}
        warning = ""
        if not (head.startswith(b"Kaydara FBX Binary") or b"FBX" in head):
            warning = "файл не похож на FBX — импорт возможен, но движок может его не прочитать"
        if not _fbx_has_animation(path):
            return {
                "ok": False, "kind": "fbx", "clips": [], "size": size,
                "error": "в FBX нет анимации (не найдено AnimationStack/AnimationCurve) — это статическая модель или файл без дорожек",
            }
        return {
            "ok": True, "kind": "fbx", "error": "", "size": size, "warning": warning,
            "clips": [{"index": None, "name": stem, "title": stem, "duration": None}],
        }
    return {"ok": False, "kind": ext.lstrip("."), "clips": [], "error": f"формат {ext or 'без расширения'} не поддерживается", "size": size}


class UploadManager:
    """Пошаговая загрузка файлов в `data/uploads/<upload_id>/`."""

    def __init__(self, paths, log: logging.Logger | None = None):
        self.paths = paths
        self.log = log or logging.getLogger("animlib.upload")
        self._locks: dict[str, float] = {}

    def _dir(self, upload_id: str) -> Path:
        return self.paths.uploads_dir / upload_id

    def cleanup(self, *, older_than: float = UPLOAD_TTL_SECONDS, now: float | None = None) -> int:
        now = time.time() if now is None else now
        removed = 0
        root = self.paths.uploads_dir
        if not root.is_dir():
            return 0
        for child in root.iterdir():
            if not child.is_dir():
                continue
            try:
                if now - child.stat().st_mtime > older_than:
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
            except OSError:
                pass
        return removed

    def begin(self, file_name: str, size: Any) -> dict:
        name = _safe_file_name(file_name)
        ext = Path(name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            return {"ok": False, "error": f"Формат {ext or 'без расширения'} не поддерживается. Нужны .glb, .vrma или .fbx."}
        try:
            size_i = int(size)
        except (TypeError, ValueError):
            return {"ok": False, "error": "Не указан размер файла."}
        if size_i <= 0:
            return {"ok": False, "error": "Файл пустой."}
        if size_i > MAX_UPLOAD_BYTES:
            limit = MAX_UPLOAD_BYTES // (1024 * 1024)
            return {"ok": False, "error": f"Файл больше {limit} МБ — такой импорт не поддерживается."}
        self.cleanup()
        import secrets

        upload_id = secrets.token_hex(16)
        folder = self._dir(upload_id)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            meta = {"name": name, "ext": ext, "size": size_i, "created_at": time.time(), "chunks": []}
            atomic_write_text(folder / "meta.json", json.dumps(meta, ensure_ascii=False), backup=False)
            (folder / "upload.part").write_bytes(b"")
        except OSError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            return {"ok": False, "error": f"Не удалось подготовить загрузку: {exc}"}
        return {"ok": True, "upload_id": upload_id, "chunk_size": CHUNK_SIZE, "name": name, "size": size_i}

    def _read_meta(self, upload_id: str) -> dict | None:
        if not _UPLOAD_ID_RE.match(str(upload_id or "")):
            return None
        meta_file = self._dir(upload_id) / "meta.json"
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def chunk(self, upload_id: str, index: Any, data_base64: Any) -> dict:
        meta = self._read_meta(upload_id)
        if meta is None:
            return {"ok": False, "error": "Загрузка не найдена или уже завершена."}
        try:
            idx = int(index)
        except (TypeError, ValueError):
            return {"ok": False, "error": "Неверный номер куска."}
        size = int(meta.get("size") or 0)
        max_index = (size + CHUNK_SIZE - 1) // CHUNK_SIZE + 1
        if idx < 0 or idx > max_index:
            return {"ok": False, "error": "Кусок за пределами файла."}
        if not isinstance(data_base64, str):
            return {"ok": False, "error": "Нет данных куска."}
        try:
            raw = base64.b64decode(data_base64, validate=False)
        except (binascii.Error, ValueError) as exc:
            return {"ok": False, "error": f"Кусок повреждён: {exc}"}
        offset = idx * CHUNK_SIZE
        if offset + len(raw) > size + CHUNK_SIZE:
            return {"ok": False, "error": "Кусок выходит за размер файла."}
        part = self._dir(upload_id) / "upload.part"
        try:
            with open(part, "r+b") as handle:
                handle.seek(offset)
                handle.write(raw)
                handle.flush()
            if idx not in meta.setdefault("chunks", []):
                meta["chunks"].append(idx)
                atomic_write_text(self._dir(upload_id) / "meta.json", json.dumps(meta, ensure_ascii=False), backup=False)
        except OSError as exc:
            return {"ok": False, "error": f"Не удалось записать кусок: {exc}"}
        return {"ok": True, "index": idx, "received": len(raw), "total": size}

    def finish(self, upload_id: str) -> dict:
        meta = self._read_meta(upload_id)
        if meta is None:
            return {"ok": False, "error": "Загрузка не найдена."}
        folder = self._dir(upload_id)
        part = folder / "upload.part"
        name = str(meta.get("name") or "file.glb")
        ext = str(meta.get("ext") or Path(name).suffix.lower())
        size = int(meta.get("size") or 0)
        try:
            actual = part.stat().st_size
        except OSError:
            return {"ok": False, "error": "Файл загрузки пропал."}
        if actual != size:
            return {"ok": False, "error": f"Файл получен не полностью ({actual} из {size} байт). Повторите выбор файла."}
        final = folder / name
        try:
            part.replace(final)
        except OSError as exc:
            return {"ok": False, "error": f"Не удалось сохранить файл: {exc}"}
        result = inspect_upload(final, ext, name)
        result.update({
            "upload_id": upload_id, "name": name, "ext": ext,
            "path": str(final) if result.get("ok") else "", "size": size,
        })
        try:
            atomic_write_text(folder / "result.json", json.dumps(result, ensure_ascii=False), backup=False)
        except OSError:
            pass
        return result

    def cancel(self, upload_id: str) -> dict:
        if not _UPLOAD_ID_RE.match(str(upload_id or "")):
            return {"ok": False, "error": "Загрузка не найдена."}
        shutil.rmtree(self._dir(upload_id), ignore_errors=True)
        return {"ok": True}

    def get(self, upload_id: str) -> dict | None:
        if not _UPLOAD_ID_RE.match(str(upload_id or "")):
            return None
        result_file = self._dir(upload_id) / "result.json"
        try:
            data = json.loads(result_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and data.get("ok") else None
        except (OSError, json.JSONDecodeError):
            return None


def _unique_pack_dir(local_root: Path, slug: str) -> tuple[Path, str]:
    """Папка локального пакета: существующий пакет с тем же названием дополняется."""
    base = slug or "pack"
    candidate = local_root / base
    if not candidate.exists():
        return candidate, base
    catalog_file = candidate / "catalog.json"
    if catalog_file.is_file():
        try:
            data = json.loads(catalog_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("schema") == 1 and isinstance(data.get("clips"), list):
                return candidate, base
        except (OSError, json.JSONDecodeError):
            pass
    n = 2
    while (local_root / f"{base}-{n}").exists():
        n += 1
    return local_root / f"{base}-{n}", f"{base}-{n}"


def commit_import(
    paths,
    library: catalogs.Library,
    uploads: UploadManager,
    pack_name: str,
    items: list[dict],
    log: logging.Logger | None = None,
) -> dict:
    """Перенести выбранные клипы в `packs/local/moi_animatsii/` («Мои анимации») и обновить каталог.

    Единственный выбор пользователя при импорте — название анимации в наборе
    (``items[].title``); папка, категория, лицензия и привязка фиксированы.
    """
    log = log or logging.getLogger("animlib.importer")
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "Не выбрано ни одного клипа для импорта."}
    pack_title = MY_PACK_TITLE
    local_root = paths.local_packs_dir
    local_root.mkdir(parents=True, exist_ok=True)
    pack_dir, pack_id = _unique_pack_dir(local_root, MY_PACK_ID)

    existing_catalog: dict | None = None
    if (pack_dir / "catalog.json").is_file():
        try:
            existing_catalog = json.loads((pack_dir / "catalog.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing_catalog = None
    else:
        pack_dir.mkdir(parents=True, exist_ok=True)
    if existing_catalog is None:
        catalog: dict = {
            "schema": 1,
            "pack": pack_id,
            "name": pack_title,
            "author": "Пользователь",
            "license": "local_only",
            "source": "",
            "categories": {},
            "clips": [],
        }
    else:
        catalog = existing_catalog
        catalog.setdefault("categories", {})
        catalog.setdefault("clips", [])

    used_states = set(library.by_state.keys())
    used_ids = {c.get("id") for c in catalog.get("clips", []) if isinstance(c, dict)}
    categories: dict = catalog.setdefault("categories", {})

    imported: list[dict] = []
    warnings: list[str] = []
    touched_uploads: set[str] = set()
    cached_uploads: dict[str, dict] = {}

    for item in items:
        if not isinstance(item, dict):
            warnings.append("пропущена некорректная строка импорта")
            continue
        upload_id = str(item.get("upload_id") or "")
        if upload_id not in cached_uploads:
            result = uploads.get(upload_id)
            cached_uploads[upload_id] = result or {}
        result = cached_uploads[upload_id]
        if not result.get("ok"):
            warnings.append(f"загрузка {upload_id[:8] or '?'} не найдена — пропущено")
            continue
        clips_info = result.get("clips") or []
        anim_index = item.get("index")
        anim = None
        if anim_index is not None and anim_index != "":
            try:
                wanted = int(anim_index)
            except (TypeError, ValueError):
                wanted = None
            for clip_info in clips_info:
                if clip_info.get("index") == wanted:
                    anim = clip_info
                    break
        elif len(clips_info) == 1:
            anim = clips_info[0]
        if anim is None:
            warnings.append(f"{result.get('name')}: анимация №{anim_index} не найдена — пропущено")
            continue

        upload_path = Path(str(result.get("path") or ""))
        if not upload_path.is_file():
            warnings.append(f"{result.get('name')}: загруженный файл пропал — пропущено")
            continue

        ext = str(result.get("ext") or upload_path.suffix).lower()
        source_file_stem = _stem(str(result.get("name") or upload_path.name)) or "clip"
        anim_name = str(anim.get("name") or source_file_stem)

        # Папка и категория у своих анимаций всегда одни: «Мои анимации».
        category = MY_CATEGORY
        category_title = MY_CATEGORY_TITLE
        if category not in categories:
            categories[category] = {"title": MY_CATEGORY_TITLE}
        elif isinstance(categories.get(category), dict):
            categories[category]["title"] = MY_CATEGORY_TITLE

        base_id = "local_" + catalogs.slugify(anim_name or source_file_stem, fallback="clip", max_len=30)
        clip_id = base_id
        n = 2
        while clip_id in used_ids or f"as_lib_{clip_id}" in used_states:
            clip_id = f"{base_id}_{n}"
            n += 1
        used_ids.add(clip_id)
        state = f"as_lib_{clip_id}"
        used_states.add(state)

        # Единственный выбор пользователя — название анимации в наборе.
        title = str(item.get("title") or "").strip()[:MAX_TITLE] or anim_name or source_file_stem
        when = bnd.default_when()
        license_name = "local_only"
        loop_default = False

        file_name = f"{catalogs.slugify(source_file_stem, fallback='file', max_len=28)}_{upload_id[:8]}{ext}"
        rel_file = f"{category}/{file_name}"
        dest = pack_dir / category / file_name
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.is_file():
                shutil.copyfile(upload_path, dest)
        except OSError as exc:
            warnings.append(f"{result.get('name')}: не удалось скопировать файл ({exc}) — пропущено")
            used_ids.discard(clip_id)
            used_states.discard(state)
            continue

        duration = anim.get("duration")
        if not isinstance(duration, (int, float)) or isinstance(duration, bool) or duration < 0:
            duration = None
        anim_field = None
        if ext in (".glb", ".vrma"):
            anim_field = anim_name

        clip_entry: dict[str, Any] = {
            "id": clip_id,
            "state": state,
            "title": title,
            "title_en": anim_name,
            "file": rel_file,
            "category": category,
            "mood": "neutral",
            "energy": "med",
            "tags": [category],
            "duration": round(float(duration), 2) if duration is not None else None,
            "loop": bool(loop_default),
            "when": when,
            "fade": bnd.FADE_DEFAULT,
            "license": license_name,
            "author": "Пользователь",
            "source": "",
            "local_only": True,
        }
        if anim_field and ext == ".glb":
            clip_entry["anim"] = anim_name
        catalog["clips"].append(clip_entry)
        touched_uploads.add(upload_id)
        imported.append({
            "uid": f"{pack_id}:{clip_id}",
            "id": clip_id,
            "state": state,
            "title": title,
            "category": category,
            "file": rel_file,
            "anim": anim_field,
        })

    if not imported:
        if existing_catalog is None:
            shutil.rmtree(pack_dir, ignore_errors=True)
        return {"ok": False, "error": "Ни один клип не импортирован: " + ("; ".join(warnings) if warnings else "нет подходящих данных."), "warnings": warnings}

    catalog["pack"] = pack_id
    catalog["name"] = pack_title
    catalog["license"] = "local_only"
    try:
        atomic_write_text(pack_dir / "catalog.json", json.dumps(catalog, ensure_ascii=False, indent=1) + "\n", backup=False)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"Не удалось записать каталог локального пакета: {exc}", "warnings": warnings}

    for upload_id in touched_uploads:
        uploads.cancel(upload_id)

    return {
        "ok": True,
        "pack_id": pack_id,
        "pack_name": pack_title,
        "dir": str(pack_dir),
        "count": len(imported),
        "imported": imported,
        "warnings": warnings,
        "local_only": True,
    }
