"""Запись состояний библиотеки в набор персонажа и переприменение блока.

Что делает менеджер набора:
- находит набор, который носит активный персонаж: дополнение Anim Studio
  (`animpacks/anim-studio/animpack.toml` или `anim-studio-<персонаж>`), а если
  Anim Studio ещё не подключён — его общий набор или собственный набор персонажа;
- кладёт в конец набора свой блок между маркерами `# anim-library: begin` /
  `# anim-library: end`, копируя выбранные клипы в `clips/anim-library/` набора;
- переписывает блок после того, как Anim Studio перезаписал набор («Применить»),
  после смены набора/персонажа, при смене части суток и при старте плагина;
- выключение плагина (`restore`) убирает только свой блок и свои файлы клипов.

Чужие строки набора не меняются: блок всегда добавляется в конец, а удаление
блока возвращает исходный текст байт-в-байт (см. `setfile.py`).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from . import bindings as bnd
from .paths import Paths
from .setfile import (
    SetFileError,
    atomic_write_text,
    backup_path,
    block_body,
    has_block,
    insert_block,
    read_text_exact,
    remove_blocks,
    validate_toml,
)

ENGINE_PROCESS = "astra-avatar-engine.exe"
STUDIO_PACK_ID = "anim-studio-plus"
STUDIO_PACK_TITLE = "Контроллер Animation"
CLIPS_SUBDIR = ("clips", "anim-library")
PREVIEW_WAIT_SECONDS = 40.0
# После строки "[manifest] model swap ok" движок ещё лениво читает клип первого состояния
# (greet): даём ему время и смотрим журнал на ошибки чтения клипа.
PREVIEW_GRACE_SECONDS = 1.8
# Если строки о загрузке модели так и нет — не ждём дольше этого после "[manifest] loaded".
PREVIEW_MODEL_WAIT_SECONDS = 10.0

_CHARACTER_RE = re.compile(r'^\s*character\s*=\s*"([^"]*)"', re.M)
_LOADED_RE = re.compile(r"\[manifest\] loaded .*?playing '([^']*)' \((\d+) clips\)")
_MODEL_READY_RE = re.compile(r"\[manifest\] model swap ok|\[character\] generation \d+:|\[proto\] VRM loaded")
_PROBLEM_WORDS = re.compile(
    r"(warn\w*|error\w*|invalid|unknown|cannot|can't|refused|missing|skipped|dropped|not a state|failed|ignored"
    r"|already defined|unreadable|not loaded|no variant has a clip|not found|does not read|keeping current playback)",
    re.I,
)
_PROBLEM_SOURCE = re.compile(r"(anim-library|as_lib_|animpack\.toml|anim-studio-plus|\[manifest\]|no variant has a clip|\[anim\] state 'greet')", re.I)
_CLIP_FAIL_RE = re.compile(
    r"(unreadable|not loaded|no variant has a clip|not found|does not read|container has no clips"
    r"|not in container|is a sprite sheet|keeping current playback)",
    re.I,
)


# ── Разбор character.toml и журнала ─────────────────────────────────────────


def _get_str(text: str, key: str) -> str:
    match = re.search(rf'^\s*{re.escape(key)}\s*=\s*"([^"]*)"', text, re.M)
    return match.group(1) if match else ""


def parse_character_toml(text: str) -> dict:
    addons_line = re.search(r"^\s*addons\s*=\s*\[([^\]]*)\]", text, re.M)
    addons = re.findall(r'"([^"]*)"', addons_line.group(1)) if addons_line else []
    return {
        "kind": _get_str(text, "kind"),
        "name": _get_str(text, "name"),
        "animpack": _get_str(text, "animpack"),
        "model": _get_str(text, "model"),
        "addons": addons,
    }


def parse_manifest_loaded(text: str) -> dict | None:
    """Найти в журнале строку загрузки набора аватаром и подозрительные строки."""
    matches = list(_LOADED_RE.finditer(text or ""))
    if not matches:
        return None
    last = matches[-1]
    problems: list[str] = []
    for line in (text or "").splitlines():
        if "[bridge]" in line:
            continue
        if not _PROBLEM_SOURCE.search(line):
            continue
        if _PROBLEM_WORDS.search(line):
            clean = line.strip()
            if len(clean) > 280:
                clean = clean[-280:]
            if clean not in problems:
                problems.append(clean)
    return {"pack": last.group(1), "clips": int(last.group(2)), "problems": problems[:20]}


def clip_problem(problems: list[str] | None, state: str | None = None) -> str:
    """Первая строка журнала о том, что клип не прочитался/не играет (или '')."""
    for line in problems or []:
        if not _CLIP_FAIL_RE.search(line):
            continue
        low = line.lower()
        if state and state.lower() not in low and "greet" not in low and "no variant" not in low:
            continue
        return line
    return ""


_ANIM_LINE_RE = re.compile(r"\[anim\] ([A-Za-z0-9_]+)\s*:\s*\S+\s*->\s*(\S+)")
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)")


def _line_epoch(line: str) -> tuple[float | None, str]:
    match = _TS_RE.match(line or "")
    if not match:
        return None, ""
    iso = match.group(1)
    try:
        from datetime import datetime

        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp(), iso
    except ValueError:
        return None, iso


def parse_playback(text: str) -> dict:
    """Что играет сейчас на аватаре и когда движок последний раз загружал набор.

    Смотрит хвост журнала Astra: строки `[manifest] loaded …` (перезапуск
    движка и загруженный набор) и `[anim] событие : было -> стало`.
    """
    out = {
        "state": "", "event": "", "at": None, "at_iso": "",
        "loaded_at": None, "loaded_iso": "",
        "pack": "", "clips": 0,
        "music_band": "", "music_stopped": False,
    }
    for line in (text or "").splitlines():
        if "[manifest] loaded" in line:
            match = _LOADED_RE.search(line)
            if match:
                at, iso = _line_epoch(line)
                out.update({
                    "loaded_at": at, "loaded_iso": iso,
                    "pack": match.group(1), "clips": int(match.group(2)),
                    "state": "greet", "event": "loaded", "at": at, "at_iso": iso,
                    "music_band": "", "music_stopped": False,
                })
        anim = _ANIM_LINE_RE.search(line)
        if anim:
            event, to_state = anim.group(1), anim.group(2)
            at, iso = _line_epoch(line)
            out.update({"state": to_state, "event": event, "at": at, "at_iso": iso})
            if event in ("music_slow", "music_mid", "music_fast"):
                out["music_band"] = event.split("_", 1)[1]
                out["music_stopped"] = False
            elif event == "music_stop":
                out["music_band"] = ""
                out["music_stopped"] = True
    return out


def _latest_log(logs_dir: Path) -> Path | None:
    try:
        files = [p for p in logs_dir.iterdir() if p.is_file() and p.name.startswith("daemon.log")]
    except OSError:
        return None
    if not files:
        return None
    try:
        return max(files, key=lambda p: (p.stat().st_mtime_ns, p.name))
    except OSError:
        return None


# ── Менеджер набора ─────────────────────────────────────────────────────────


class SetManager:
    def __init__(self, paths: Paths, log: logging.Logger | None = None):
        self.paths = paths
        self.log = log or logging.getLogger("animlib.set")
        self._lock = threading.RLock()
        self._last_target: str | None = None
        self._last_base_target: str | None = None
        self.last_error: str | None = None
        self.preview_wait = PREVIEW_WAIT_SECONDS
        self.preview_grace = PREVIEW_GRACE_SECONDS
        self.preview_model_wait = PREVIEW_MODEL_WAIT_SECONDS

    # ── поиск набора ──
    def active_character_id(self) -> str:
        try:
            text = self.paths.companion_toml.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""
        match = _CHARACTER_RE.search(text)
        return match.group(1) if match else ""

    def read_character(self, char_id: str) -> dict | None:
        if not char_id:
            return None
        file = self.paths.characters_dir / char_id / "character.toml"
        try:
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        info = parse_character_toml(text)
        info["id"] = char_id
        info["file"] = str(file)
        info["dir"] = str(file.parent)
        return info

    def resolve_target(self) -> dict:
        """Набор, в который пишет библиотека, и причина такого выбора."""
        result: dict[str, Any] = {
            "kind": "none",
            "path": None,
            "character_id": None,
            "character_name": None,
            "character_kind": None,
            "animpack": None,
            "model": None,
            "model_path": None,
            "attached": False,
            "reason": "",
        }
        pack_root = self.paths.pack_root
        if not pack_root.is_dir():
            result["reason"] = f"Не найдена папка персонажей Astra: {pack_root}"
            return result
        char_id = self.active_character_id()
        char = self.read_character(char_id)
        if char:
            result.update({
                "character_id": char["id"],
                "character_name": char["name"] or char["id"],
                "character_kind": char["kind"],
                "animpack": char["animpack"],
                "model": char["model"],
                "model_path": str(Path(char["dir"]) / char["model"]) if char["model"] else None,
            })
        animpacks = self.paths.animpacks_dir
        if char:
            addon = next((a for a in char["addons"] if a == STUDIO_PACK_ID or a.startswith(STUDIO_PACK_ID + "-")), "")
            if addon:
                candidate = animpacks / addon / "animpack.toml"
                if candidate.is_file():
                    result.update({"kind": STUDIO_PACK_ID, "path": str(candidate), "attached": True, "addon": addon})
                    return result
        default_studio = animpacks / STUDIO_PACK_ID / "animpack.toml"
        if default_studio.is_file():
            result.update({"kind": STUDIO_PACK_ID, "path": str(default_studio), "attached": False})
            if char:
                result["reason"] = (
                    f"Персонаж «{result['character_name']}» не подключён к «Контроллеру Animation»: состояния библиотеки "
                    "появятся в наборе, когда персонаж будет отмечен на вкладке «Контроллер Animation»."
                )
            else:
                result["reason"] = "Активный персонаж не найден — блок пишется в общий набор «Контроллер Animation»."
            return result
        result["reason"] = (
            "Не найден набор «Контроллер Animation» (animpacks/anim-studio-plus/animpack.toml). "
            "Включите «Контроллер Animation» в Мастерской и нажмите в нём «Применить»."
        )
        return result

    def set_exists(self) -> bool:
        return self.resolve_target()["kind"] != "none"

    def resolve_base_target(self) -> dict:
        """Собственный набор персонажа на диске (для состояний lib_* под команды Anim Studio)."""
        result: dict[str, Any] = {
            "ok": False, "path": None, "character_id": None, "character_name": None,
            "animpack": None, "reason": "",
        }
        if not self.paths.pack_root.is_dir():
            result["reason"] = f"Не найдена папка персонажей Astra: {self.paths.pack_root}"
            return result
        char = self.read_character(self.active_character_id())
        if not char:
            result["reason"] = "Активный персонаж не найден — привязать анимацию к пунктам «Контроллера Animation» нельзя."
            return result
        result.update({
            "character_id": char["id"],
            "character_name": char["name"] or char["id"],
            "animpack": char["animpack"],
        })
        animpack = char["animpack"]
        if not animpack or ":" in animpack:
            result["reason"] = (
                f"У персонажа «{result['character_name']}» встроенный набор анимаций ({animpack or 'без набора'}). "
                "Чтобы привязать анимацию к пунктам «Контроллера Animation» «Мышь и сон», «Время суток» или к своему пункту, "
                "сделайте персонажу собственный набор в «Контроллере Animation» и повторите."
            )
            return result
        file = self.paths.animpacks_dir / animpack / "animpack.toml"
        if not file.is_file():
            result["reason"] = f"Собственный набор персонажа «{animpack}» не найден на диске."
            return result
        result.update({"ok": True, "path": str(file)})
        return result

    # ── чтение и запись файла набора ──
    def _clips_dir(self, set_path: Path) -> Path:
        return set_path.parent.joinpath(*CLIPS_SUBDIR)

    def _sync_clip_files(self, set_path: Path, clips: list[dict]) -> list[str]:
        """Скопировать клипы включённых состояний в `clips/anim-library/` набора.

        Файлы клипов отсюда не удаляются: движок читает клип лениво, когда состояние
        начинает играть (после загрузки модели), — в том числе клип показа на модели,
        которого уже нет в блоке. Папка `clips/anim-library/` целиком убирается только
        при выключении плагина (`restore`).
        """
        dest_dir = self._clips_dir(set_path)
        wanted: dict[str, Path] = {}
        for clip in clips:
            ext = clip.get("ext") or Path(str(clip.get("source_path") or "")).suffix or ".glb"
            file_name = bnd.clip_file_name(str(clip["state"]), str(ext))
            src = Path(str(clip.get("source_path") or ""))
            wanted[file_name] = src
        copied: list[str] = []
        if wanted:
            dest_dir.mkdir(parents=True, exist_ok=True)
        for file_name, src in wanted.items():
            if not src.is_file():
                raise SetFileError(f"файл клипа не найден: {src}")
            dst = dest_dir / file_name
            need = True
            try:
                if dst.is_file():
                    s_stat, d_stat = src.stat(), dst.stat()
                    need = s_stat.st_size != d_stat.st_size or s_stat.st_mtime_ns > d_stat.st_mtime_ns + 1_000_000_000
            except OSError:
                need = True
            if need:
                tmp = dst.with_name(dst.name + ".copy.tmp")
                try:
                    shutil.copyfile(src, tmp)
                    os.replace(tmp, dst)
                finally:
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
                copied.append(file_name)
        return copied

    def _remove_clip_files(self, set_path: Path) -> bool:
        dest_dir = self._clips_dir(set_path)
        removed = False
        if dest_dir.is_dir():
            for item in dest_dir.iterdir():
                if item.is_file():
                    try:
                        item.unlink()
                        removed = True
                    except OSError:
                        pass
            try:
                if not any(dest_dir.iterdir()):
                    dest_dir.rmdir()
            except OSError:
                pass
        return removed

    def _block_clips(self, clips: Iterable[dict]) -> list[dict]:
        out: list[dict] = []
        for clip in clips:
            state = str(clip.get("state") or "")
            if not state:
                continue
            ext = str(clip.get("ext") or Path(str(clip.get("source_path") or "")).suffix or ".glb")
            file_name = bnd.clip_file_name(state, ext)
            out.append({
                "state": state,
                "title": clip.get("title") or state,
                "pack_title": clip.get("pack_title") or "",
                "file": "/".join(CLIPS_SUBDIR) + "/" + file_name,
                "source": clip.get("anim") or clip.get("source") or None,
                "loop": bool(clip.get("loop", False)),
                "fade": clip.get("fade", bnd.FADE_DEFAULT),
                "speed": clip.get("speed", 1.0),
                "when": clip.get("when") or bnd.default_when(),
                "slot": clip.get("slot") or "",
                "mode": clip.get("mode") or "",
            })
        return out

    def _block_clips_base(self, clips: Iterable[dict]) -> list[dict]:
        """Клипы блока собственного набора персонажа (состояния lib_*)."""
        out: list[dict] = []
        for clip in clips:
            state = str(clip.get("state") or "")
            if not state:
                continue
            ext = str(clip.get("ext") or Path(str(clip.get("source_path") or "")).suffix or ".glb")
            file_name = bnd.clip_file_name(state, ext)
            out.append({
                "state": state,
                "title": clip.get("title") or state,
                "pack_title": clip.get("pack_title") or "",
                "file": "/".join(CLIPS_SUBDIR) + "/" + file_name,
                "source": clip.get("anim") or clip.get("source") or None,
                "fade": clip.get("fade", bnd.FADE_DEFAULT),
            })
        return out

    def _write_set(self, path: Path, text: str, bom: bool) -> bool:
        return atomic_write_text(path, text, bom=bom, backup=True)

    def _strip_our_block(self, path: Path) -> bool:
        """Убрать наш блок и файлы клипов из файла набора (без ошибок наружу)."""
        if not path.is_file():
            return False
        changed = False
        try:
            text, bom = read_text_exact(path)
            base = remove_blocks(text)
            if base != text:
                changed = self._write_set(path, base, bom)
        except (OSError, SetFileError) as exc:
            self.log.warning("anim-library: не удалось убрать блок из %s: %s", path, exc)
        self._remove_clip_files(path)
        return changed

    # ── применение, синхронизация, откат ──
    def apply(self, clips: list[dict], *, preview_state: str | None = None, preview_loop: bool = False) -> dict:
        """Записать блок библиотеки-дополнения (идемпотентно: без изменений — без записи)."""
        with self._lock:
            target = self.resolve_target()
            if target["kind"] == "none" or not target.get("path"):
                self.last_error = target["reason"] or "Набор персонажа не найден"
                return {"ok": False, "error": self.last_error, "target": target, "changed": False}
            path = Path(target["path"])
            try:
                text, bom = read_text_exact(path)
            except SetFileError as exc:
                self.last_error = str(exc)
                return {"ok": False, "error": self.last_error, "target": target, "changed": False}
            base = remove_blocks(text)

            if preview_state and bnd.greet_defined(base):
                message = (
                    "В наборе уже есть собственное состояние приветствия (greet) — показ клипа "
                    "через приветствие сейчас недоступен. Повторите через пару секунд."
                )
                self.last_error = message
                return {"ok": False, "error": message, "target": target, "changed": False}

            try:
                self._sync_clip_files(path, clips)
            except (OSError, SetFileError) as exc:
                self.last_error = f"Не удалось скопировать клипы в набор: {exc}"
                self.log.error("anim-library: %s", self.last_error)
                return {"ok": False, "error": self.last_error, "target": target, "changed": False}

            if not clips and not preview_state:
                # Ничего не включено — своего блока в наборе быть не должно.
                new_text = base
            else:
                block_clips = self._block_clips(clips)
                speed_map = {str(c["state"]): float(c.get("speed", 1.0) or 1.0) for c in block_clips}
                include_auto = any(str(c.get("mode") or "") in ("bored", "music") for c in clips)
                body = bnd.build_block(
                    block_clips,
                    base_text=base,
                    preview_state=preview_state,
                    preview_loop=bool(preview_loop),
                    speed_of=lambda state: speed_map.get(state, 1.0),
                    include_auto=include_auto,
                )
                new_text = insert_block(base, body) if body.strip() else base
            if new_text != text:
                ok_toml, err = validate_toml(new_text)
                if not ok_toml:
                    self.last_error = f"Блок библиотеки получился некорректным TOML ({err}) — набор не изменён."
                    self.log.error("anim-library: %s", self.last_error)
                    return {"ok": False, "error": self.last_error, "target": target, "changed": False}
            changed = False
            if new_text != text:
                try:
                    changed = self._write_set(path, new_text, bom)
                except SetFileError as exc:
                    self.last_error = str(exc)
                    self.log.error("anim-library: %s", self.last_error)
                    return {"ok": False, "error": self.last_error, "target": target, "changed": False}
            self._last_target = str(path)
            self.last_error = None
            return {
                "ok": True,
                "error": None,
                "changed": changed,
                "path": str(path),
                "target": self._public_target(target),
                "states": [str(c["state"]) for c in clips if c.get("state")],
                "preview": bool(preview_state),
                "preview_loop": bool(preview_loop),
            }

    def apply_base(self, clips: list[dict]) -> dict:
        """Записать/убрать блок состояний lib_* в собственном наборе персонажа."""
        with self._lock:
            target = self.resolve_base_target()
            if not clips:
                changed_any = False
                candidates: list[str] = []
                cur = target.get("path")
                if cur:
                    candidates.append(str(cur))
                if self._last_base_target and self._last_base_target not in candidates:
                    candidates.append(self._last_base_target)
                for cand in candidates:
                    if self._strip_our_block(Path(cand)):
                        changed_any = True
                self._last_base_target = None
                return {"ok": True, "changed": changed_any, "error": None, "states": [], "path": None}
            if not target["ok"]:
                return {"ok": False, "changed": False, "error": target["reason"], "states": [], "path": None}
            path = Path(target["path"])
            if self._last_base_target and self._last_base_target != str(path):
                # персонаж/набор сменился — убрать наш блок из прежнего собственного набора
                self._strip_our_block(Path(self._last_base_target))
                self._last_base_target = None
            try:
                text, bom = read_text_exact(path)
            except SetFileError as exc:
                return {"ok": False, "changed": False, "error": str(exc), "states": [], "path": str(path)}
            base = remove_blocks(text)
            own = {str(c["state"]) for c in clips if c.get("state")}
            clash = sorted(bnd.state_names(base) & own)
            if clash:
                return {
                    "ok": False, "changed": False, "states": [], "path": str(path),
                    "error": (
                        f"В наборе персонажа «{target.get('animpack')}» уже есть состояния с именами "
                        f"{', '.join(clash)} — выберите другой клип."
                    ),
                }
            try:
                self._sync_clip_files(path, clips)
            except (OSError, SetFileError) as exc:
                return {"ok": False, "changed": False, "error": f"Не удалось скопировать клипы в набор персонажа: {exc}", "states": [], "path": str(path)}
            body = bnd.build_character_block(self._block_clips_base(clips), base_text=base)
            new_text = insert_block(base, body) if body.strip() else base
            if new_text != text:
                ok_toml, err = validate_toml(new_text)
                if not ok_toml:
                    return {
                        "ok": False, "changed": False, "states": [], "path": str(path),
                        "error": f"Блок библиотеки в наборе персонажа получился некорректным TOML ({err}) — файл не изменён.",
                    }
            changed = False
            if new_text != text:
                try:
                    changed = self._write_set(path, new_text, bom)
                except SetFileError as exc:
                    return {"ok": False, "changed": False, "error": str(exc), "states": [], "path": str(path)}
            self._last_base_target = str(path)
            return {"ok": True, "changed": changed, "error": None, "states": sorted(own), "path": str(path)}

    def _public_target(self, target: dict) -> dict:
        keys = (
            "kind", "path", "character_id", "character_name", "character_kind",
            "animpack", "model", "model_path", "attached", "reason",
        )
        return {k: target.get(k) for k in keys}

    def sync(
        self,
        clips: list[dict],
        *,
        base_clips: list[dict] | None = None,
        preview_state: str | None = None,
        preview_loop: bool = False,
    ) -> dict:
        """Переприменить блоки, если Anim Studio перезаписал набор, сменился набор/персонаж или часть суток.

        ``preview_state`` / ``preview_loop`` — активный показ на модели: его временный
        ``[states.greet]`` сохраняется и при синке, иначе движок по library_changed
        перезагрузит набор и прервёт показ (зацикливание перестаёт работать).
        """
        with self._lock:
            target = self.resolve_target()
            base_part = self.apply_base(list(base_clips or []))
            if target["kind"] == "none" or not target.get("path"):
                self._last_target = None
                self.last_error = target["reason"] or None
                return {
                    "ok": False, "error": target["reason"], "changed": False, "reapplied": False,
                    "moved_from": None, "target": self._public_target(target),
                    "base": {"ok": bool(base_part.get("ok")), "changed": bool(base_part.get("changed")), "error": base_part.get("error"), "states": base_part.get("states") or []},
                }
            path = Path(target["path"])
            moved_from = None
            if self._last_target and self._last_target != str(path):
                old = Path(self._last_target)
                if old.is_file() and self._strip_our_block(old):
                    moved_from = str(old)
            result = self.apply(clips, preview_state=preview_state, preview_loop=bool(preview_loop))
            result["reapplied"] = bool(result.get("changed") or base_part.get("changed"))
            result["changed"] = bool(result.get("changed") or base_part.get("changed"))
            result["moved_from"] = moved_from
            result["base"] = {
                "ok": bool(base_part.get("ok")),
                "changed": bool(base_part.get("changed")),
                "error": base_part.get("error"),
                "states": base_part.get("states") or [],
                "path": base_part.get("path"),
            }
            if result.get("ok") and not base_part.get("ok"):
                result["ok"] = False
                result["error"] = base_part.get("error")
            return result

    def restore(self) -> dict:
        """Убрать блоки библиотеки и её клипы из наборов (выключение плагина)."""
        with self._lock:
            target = self.resolve_target()
            candidates: list[str] = []
            if target.get("path"):
                candidates.append(str(target["path"]))
            if self._last_target and self._last_target not in candidates:
                candidates.append(self._last_target)
            changed_any = False
            processed: list[str] = []
            errors: list[str] = []
            for cand in candidates:
                path = Path(cand)
                if not path.is_file():
                    continue
                processed.append(cand)
                try:
                    text, bom = read_text_exact(path)
                except SetFileError as exc:
                    errors.append(str(exc))
                    continue
                if not has_block(text):
                    self._remove_clip_files(path) or None
                    continue
                base = remove_blocks(text)
                try:
                    if self._write_set(path, base, bom):
                        changed_any = True
                except SetFileError as exc:
                    errors.append(str(exc))
                    continue
                self._remove_clip_files(path)
            self._last_target = None
            # Собственный набор персонажа: блок lib_* и файлы клипов.
            base_target = self.resolve_base_target()
            base_candidates: list[str] = []
            if base_target.get("path"):
                base_candidates.append(str(base_target["path"]))
            if self._last_base_target and self._last_base_target not in base_candidates:
                base_candidates.append(self._last_base_target)
            for cand in base_candidates:
                bp = Path(cand)
                if not bp.is_file():
                    continue
                processed.append(cand)
                if self._strip_our_block(bp):
                    changed_any = True
            self._last_base_target = None
            self.last_error = "; ".join(errors) if errors else None
            return {
                "ok": not errors,
                "changed": changed_any,
                "error": self.last_error,
                "paths": processed,
                "target": self._public_target(target),
                "base": {"ok": bool(base_target.get("ok")), "path": base_target.get("path"), "reason": base_target.get("reason") or ""},
            }

    def status(self) -> dict:
        target = self.resolve_target()
        public = self._public_target(target)
        path = Path(target["path"]) if target.get("path") else None
        present = False
        states: list[str] = []
        signature = ""
        if path is not None and path.is_file():
            try:
                stat = path.stat()
                signature = f"{path}|{stat.st_mtime_ns}|{stat.st_size}"
                text, _bom = read_text_exact(path)
                present = has_block(text)
                body = block_body(text) or ""
                states = sorted(s for s in bnd.state_names(body) if s.startswith("as_lib_"))
            except (OSError, SetFileError):
                pass
        public.update({
            "exists": bool(path is not None and path.is_file()),
            "present": present,
            "block_states": states,
            "signature": signature,
            "backup": str(backup_path(path)) if path is not None and path.is_file() else None,
            "last_error": self.last_error,
        })
        base_target = self.resolve_base_target()
        base_public: dict[str, Any] = {
            "ok": bool(base_target.get("ok")),
            "path": base_target.get("path"),
            "character_id": base_target.get("character_id"),
            "character_name": base_target.get("character_name"),
            "animpack": base_target.get("animpack"),
            "reason": base_target.get("reason") or "",
            "present": False,
            "block_states": [],
        }
        if base_target.get("ok") and base_target.get("path"):
            bpath = Path(base_target["path"])
            try:
                btext, _bbom = read_text_exact(bpath)
                bbody = block_body(btext) or ""
                base_public["present"] = has_block(btext)
                base_public["block_states"] = sorted(s for s in bnd.state_names(bbody) if s.startswith("lib_"))
            except (OSError, SetFileError):
                pass
        public["base"] = base_public
        return public

    # ── что играет сейчас (для строки статуса на вкладке) ──
    def playback_status(self, max_bytes: int = 262144) -> dict:
        latest = _latest_log(self.paths.logs_dir)
        info: dict[str, Any] = {"ok": False, "log": None, "error": ""}
        info.update(parse_playback(""))
        if latest is None:
            info["error"] = f"Журнал Astra не найден в {self.paths.logs_dir}"
            return info
        try:
            size = latest.stat().st_size
            with open(latest, "rb") as handle:
                handle.seek(max(0, size - max_bytes))
                text = handle.read(max_bytes).decode("utf-8", "replace")
        except OSError as exc:
            info["error"] = f"не удалось прочитать журнал: {exc}"
            return info
        info.update(parse_playback(text))
        info["ok"] = True
        info["log"] = str(latest)
        return info

    # ── перезапуск аватара (показ клипа на модели) ──
    def log_mark(self) -> dict | None:
        latest = _latest_log(self.paths.logs_dir)
        if latest is None:
            return None
        try:
            return {"path": str(latest), "size": latest.stat().st_size}
        except OSError:
            return None

    def log_since(self, mark: dict | None, max_bytes: int = 512 * 1024) -> str:
        latest = _latest_log(self.paths.logs_dir)
        if latest is None:
            return ""
        parts: list[str] = []
        mark_path = mark.get("path") if mark else None
        if mark and mark_path and Path(mark_path) != latest:
            old = Path(mark_path)
            if old.is_file():
                try:
                    with open(old, "rb") as handle:
                        handle.seek(int(mark.get("size", 0)))
                        parts.append(handle.read(max_bytes).decode("utf-8", "replace"))
                except OSError:
                    pass
        try:
            size = latest.stat().st_size
            with open(latest, "rb") as handle:
                if mark and mark_path == str(latest):
                    start = int(mark.get("size", 0))
                    if size < start:
                        start = 0
                    start = max(start, size - max_bytes)
                else:
                    start = max(0, size - max_bytes)
                handle.seek(start)
                parts.append(handle.read(max_bytes).decode("utf-8", "replace"))
        except OSError:
            pass
        return "".join(parts)

    async def _kill_avatar(self) -> tuple[bool, str]:
        if os.name == "nt":
            cmd = ["taskkill", "/IM", ENGINE_PROCESS, "/F"]
        else:
            cmd = ["pkill", "-f", "astra-avatar-engine"]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=15)
            except asyncio.TimeoutError:
                proc.kill()
                return False, "taskkill не ответил вовремя"
            note = (out or b"").decode("utf-8", "replace") + (err or b"").decode("utf-8", "replace")
            return proc.returncode == 0, note.strip()[:240]
        except OSError as exc:
            return False, str(exc)

    async def restart_avatar(self, *, wait_seconds: float | None = None) -> dict:
        """Перезапустить движок аватара и дождаться, пока он загрузит набор и модель.

        После `[manifest] loaded` движок ещё несколько секунд загружает модель и только
        потом лениво читает клип стартового состояния (greet). Поэтому ждём строку о
        загрузке модели и ещё небольшой запас, собирая из журнала замечания (в том числе
        «file unreadable» / «no variant has a clip»), — иначе ошибку чтения клипа можно
        не заметить и принять неудачный показ за удачный.
        """
        wait = self.preview_wait if wait_seconds is None else float(wait_seconds)
        mark = self.log_mark()
        killed, kill_note = await self._kill_avatar()
        if mark is None:
            await asyncio.sleep(min(3.0, max(0.2, wait)))
            return {
                "ok": False,
                "loaded": False,
                "error": "Журнал Astra не найден — не удалось подтвердить перезапуск аватара.",
                "log_tail": "",
                "problems": [],
                "killed": killed,
                "kill_note": kill_note,
            }
        deadline = time.monotonic() + max(1.0, wait)
        tail = ""
        loaded_at: float | None = None
        model_at: float | None = None
        last_parsed: dict | None = None
        while time.monotonic() < deadline:
            await asyncio.sleep(0.4)
            text = self.log_since(mark)
            tail = text[-6000:]
            parsed = parse_manifest_loaded(text)
            if not parsed:
                continue
            last_parsed = parsed
            now = time.monotonic()
            if loaded_at is None:
                loaded_at = now
            if parsed["problems"]:
                return {
                    "ok": True, "loaded": True, "pack": parsed["pack"], "clips": parsed["clips"],
                    "problems": parsed["problems"], "killed": killed, "kill_note": kill_note,
                }
            if model_at is None and _MODEL_READY_RE.search(text):
                model_at = now
            if model_at is not None and now - model_at >= self.preview_grace:
                return {
                    "ok": True, "loaded": True, "pack": parsed["pack"], "clips": parsed["clips"],
                    "problems": [], "killed": killed, "kill_note": kill_note,
                }
            if model_at is None and loaded_at is not None and now - loaded_at >= self.preview_model_wait:
                return {
                    "ok": True, "loaded": True, "pack": parsed["pack"], "clips": parsed["clips"],
                    "problems": parsed["problems"], "killed": killed, "kill_note": kill_note,
                }
        return {
            "ok": False,
            "loaded": bool(last_parsed),
            "error": (
                f"Аватар не перезапустился за {wait:.0f} с: в журнале нет строки «[manifest] loaded»."
                if not last_parsed else
                f"Аватар загрузил набор, но модель не появилась за {wait:.0f} с."
            ),
            "log_tail": tail[-1500:],
            "problems": (last_parsed or {}).get("problems") or [],
            "killed": killed,
            "kill_note": kill_note,
        }
