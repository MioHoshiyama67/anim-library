"""Живой показ эмоций на аватаре через эффект собственного набора персонажа.

Как это работает (проверено вживую на calmelo, POC-3)
-----------------------------------------------------
Движок аватара берёт лицо и значки только из **эффектов** основного набора
персонажа (``animpacks/<id>/animpack.toml``).  Одного блока
``[effects.lib_emotion_<эмоция>]`` с ``pet_states`` мало: эффект должен ещё
играть — его подключает граф взаимодействий:

* если ``[interactions.none]`` ничего не играет (нет ``clip``), библиотека
  ставит туда ``clip = "lib_emotion_<эмоция>"``;
* если ``[interactions.none]`` играет какой-то эффект (или у других состояний
  ``[interactions.*]`` есть ``clip = "<эффект>"``), библиотека добавляет наш
  эффект в ``with = [...]`` этих эффектов (как это делает копия «Anim Studio
  Плюс» для своих ``as_fx_*``).

Сам блок эффекта стоит **перед** FX-заголовком копии
(``# ── Контроллер Animation: faces and icons …``): копия при «Применить» вырезает
только свой блок от FX_BEGIN до FX_END, а всё, что стоит до него, сохраняет.
Правки-подключения (``clip`` в ``[interactions.none]`` и ``with`` у эффектов)
обёрнуты маркерами ``# anim-library-emotion-hook: begin … end``; в строке
``# anim-library-emotion-hook-prev: "…"`` хранится прежняя строка ``with``,
чтобы удаление вернуло текст байт-в-байт.

Содержимое блока эффекта:
* ``kind = "emit"``, ``prop = "<значок>"``, ``pet_states = [все состояния набора]``;
* ``fade_in`` / ``fade_out`` — плавность слоя лица 0,2–0,3 с;
* ``.emit`` — значок над головой;
* ``.face`` — только для режима «лицо»: ``preset = "<эмоция>"`` (happy /
  angry / sad / relaxed / surprised), ``weight`` из плана эмоции (0,4–0,8);
* для модели без лица (режим «поза и значок») секция ``.face`` не пишется:
  остаётся значок, а позу и сообщение даёт план эмоции.

Таймаут и нейтраль
------------------
Показ запоминается в ``<папка плагина>/data/emotion_fx.json`` с
``expires_at = сейчас + timeout``.  Движок читает наборы только при старте,
поэтому переключение лица на аватаре делает перезапуск движка (см. main.py:
``ui_emotion_test`` перезапускает аватар и заводит фоновый таймер возврата в
нейтраль; ``ui_emotion_reset`` снимает блок и тоже перезапускает аватар).
Функции ``check_expiry`` / ``reapply`` / ``deactivate`` убирают блок из файла
(после таймаута, сброса, смены модели, выключения плагина, синка набора).

Безопасность
------------
* Под тестами (``unittest`` в ``sys.modules``) все функции — no-op: живые файлы
  Astra unit-тесты не трогают.
* Запись атомарная, перед каждой записью создаётся ``animpack.toml.bak``
  (штатный ``atomic_write_text`` из ``setfile.py``).
* Чужие строки набора не меняются; удаление блока и правок-подключений
  возвращает исходный текст байт-в-байт.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import tomllib
from pathlib import Path

from . import emotions as emo
from .setfile import SetFileError, atomic_write_text, read_text_exact, validate_toml

BEGIN_MARK = "# anim-library-emotion: begin"
END_MARK = "# anim-library-emotion: end"
HOOK_BEGIN = "# anim-library-emotion-hook: begin"
HOOK_END = "# anim-library-emotion-hook: end"
HOOK_PREV = "# anim-library-emotion-hook-prev: "
STORE_NAME = "emotion_fx.json"
FADE_DEFAULT = 0.25
TIMEOUT_DEFAULT = 4.0

_FX_HEADER_RE = re.compile(r"^[ \t]*#[ \t]*─+[ \t]*Anim Studio[^\r\n]*faces and icons[^\r\n]*\r?$", re.M)
_PROP_RE = re.compile(r'\[\[props\]\][ \t]*\r?\n[ \t]*name[ \t]*=[ \t]*"([^"]+)"')
_STATE_RE = re.compile(r"^[ \t]*\[states\.([A-Za-z0-9_]+)\][ \t]*\r?$", re.M)
_CLIP_RE = re.compile(r'^[ \t]*clip[ \t]*=[ \t]*"([^"]+)"[ \t]*\r?$')
_WITH_RE = re.compile(r'^[ \t]*with[ \t]*=[ \t]*\[([^\]]*)\][ \t]*\r?$')

EMOTION_PROPS = {
    "happy": ("call_mark", "heart"),
    "angry": ("call_mark", "cross_mark"),
    "sad": ("rain_drop", "call_mark"),
    "relaxed": ("call_mark", "heart"),
    "surprised": ("call_mark",),
}
FALLBACK_PROP = "call_mark"

EMIT_LINES = [
    "[effects.{name}.emit]",
    'bone = "head"',
    "offset = [0.32, 0.0, 0.05]",
    "radius = 0.0",
    "depth = 0.0",
    "rate = [0.8, 0.8]",
    "burst = 1",
    "max = 3",
    "life = [1.25, 1.25]",
    "speed = [0.0, 0.0]",
    "rise = 0.02",
    "size = [0.16, 0.16]",
    "pop = 0.2",
    "fade = 0.3",
]


def is_test_env() -> bool:
    """Под unit-тестами живой набор не трогаем (no-op)."""
    if os.environ.get("ANIM_LIBRARY_NO_LIVE") == "1":
        return True
    return "unittest" in sys.modules


def store_path(paths) -> Path:
    return Path(paths.data_dir) / STORE_NAME


def effect_name(emotion: str) -> str:
    return f"lib_emotion_{emotion}"


# ── Блок эффекта и правки-подключения в тексте набора ───────────────────────


def has_block(text: str) -> bool:
    return any(line.strip() == BEGIN_MARK for line in (text or "").splitlines())


def remove_block(text: str) -> str:
    """Убрать наш блок эффекта (вместе с добавленным после него переводом строки)."""
    if not has_block(text):
        return text
    out: list[str] = []
    pos = 0
    lines = text.splitlines(keepends=True)
    offsets = []
    total = 0
    for line in lines:
        offsets.append(total)
        total += len(line)
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].strip() != BEGIN_MARK:
            i += 1
            continue
        start = offsets[i]
        j = i
        while j < n and lines[j].strip() != END_MARK:
            j += 1
        if j >= n:
            end = len(text)
            next_i = n
        else:
            end = offsets[j] + len(lines[j])
            next_i = j + 1
            if next_i < n and lines[next_i] in ("\n", "\r\n"):
                end += len(lines[next_i])
                next_i += 1
        out.append(text[pos:start])
        pos = end
        i = next_i
    out.append(text[pos:])
    return "".join(out)


def has_hooks(text: str) -> bool:
    return any(line.strip() in (HOOK_BEGIN, HOOK_PREV.rstrip()) or line.strip().startswith(HOOK_PREV)
               for line in (text or "").splitlines())


def remove_hooks(text: str) -> str:
    """Убрать правки-подключения (маркеры hook) и вернуть прежние строки with."""
    if not text or (HOOK_BEGIN not in text and HOOK_PREV not in text):
        return text
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    n = len(lines)
    prev: str | None = None
    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        nl = raw[len(raw.rstrip("\r\n")):] or "\n"
        if stripped.startswith(HOOK_PREV):
            try:
                value = json.loads(stripped[len(HOOK_PREV):])
                prev = value if isinstance(value, str) else None
            except (ValueError, TypeError):
                prev = None
            i += 1
            continue
        if stripped == HOOK_BEGIN:
            j = i + 1
            while j < n and lines[j].strip() != HOOK_END:
                j += 1
            if prev is not None:
                out.append(prev + nl)
            prev = None
            i = j + 1 if j < n else n
            continue
        if prev is not None:
            out.append(prev + nl)
            prev = None
        out.append(raw)
        i += 1
    if prev is not None:
        out.append(prev + "\n")
    return "".join(out)


def header_index(text: str) -> int:
    match = _FX_HEADER_RE.search(text or "")
    return match.start() if match else -1


def available_props(text: str) -> set[str]:
    return set(_PROP_RE.findall(text or ""))


def pick_prop(text: str, emotion: str) -> str:
    props = available_props(text)
    for candidate in EMOTION_PROPS.get(emotion, ()) + (FALLBACK_PROP, "heart"):
        if candidate in props:
            return candidate
    return next(iter(sorted(props)), FALLBACK_PROP)


def state_names(text: str) -> list[str]:
    out: list[str] = []
    for name in _STATE_RE.findall(text or ""):
        if name != "default" and name not in out:
            out.append(name)
    return out


def build_block(
    emotion: str,
    *,
    mode: str = "face",
    weight: float = emo.WEIGHT_DEFAULT,
    fade: float = FADE_DEFAULT,
    prop: str | None = None,
    pet_states: list[str] | None = None,
) -> str:
    """Собрать маркированный блок эффекта эмоции (без пустой строки в конце)."""
    name = effect_name(emotion)
    title = emo.EMOTION_TITLES.get(emotion, emotion)
    weight = emo.clamp_weight(weight)
    fade = emo.clamp_fade(fade)
    prop = prop or FALLBACK_PROP
    states = list(pet_states or ["idle"])
    states_line = "[" + ", ".join(json.dumps(s, ensure_ascii=False) for s in states) + "]"
    L: list[str] = [
        BEGIN_MARK,
        f"# Живой показ эмоции «{title}» (Библиотека Animation). Создан автоматически;",
        "# блок стоит перед FX-заголовком «Контроллер Animation» и переписывается библиотекой.",
        f"# Плавность {fade:.2f} с; возврат в нейтраль по таймауту.",
        f"[effects.{name}]",
        'kind = "emit"',
        f'prop = "{prop}"',
        f"pet_states = {states_line}",
        f"fade_in = {fade:.2f}",
        f"fade_out = {fade:.2f}",
        "",
        *[line.format(name=name) for line in EMIT_LINES],
    ]
    if mode == "face":
        L.extend([
            "",
            f"[effects.{name}.face]",
            f'preset = "{emotion}"',
            f"weight = {weight:.3f}",
        ])
    else:
        L.extend([
            "",
            f"# {emo.FALLBACK_MESSAGE}: секция .face не пишется, остаётся значок",
        ])
    L.append(END_MARK)
    return "\n".join(L)


def insert_block(text: str, block: str) -> str | None:
    """Вставить блок перед FX-заголовком копии; None — если заголовка нет."""
    cleaned = remove_hooks(remove_block(text))
    idx = header_index(cleaned)
    if idx < 0:
        return None
    blk = block.strip("\n") + "\n\n"
    return cleaned[:idx] + blk + cleaned[idx:]


def _find_table(lines: list[str], header: str) -> tuple[int, int] | None:
    """Найти таблицу [header] (без подтаблиц [[...]]): (строка заголовка, конец)."""
    for i, raw in enumerate(lines):
        if raw.strip() == header:
            j = i + 1
            while j < len(lines):
                if lines[j].lstrip().startswith("["):
                    break
                j += 1
            return i, j
    return None


def _newline_of(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _hook_block(lines_text: list[str], payload_line: str, nl: str) -> list[str]:
    return [HOOK_BEGIN + nl, payload_line + nl, HOOK_END + nl]


def _add_clip_to_none(lines: list[str], our_effect: str, nl: str) -> tuple[bool, str]:
    """В [interactions.none]: если clip нет — вставить clip = "<наш эффект>".
    Возвращает (изменено, имя эффекта в clip)."""
    span = _find_table(lines, "[interactions.none]")
    if span is None:
        return False, ""
    h, e = span
    for raw in lines[h + 1:e]:
        match = _CLIP_RE.match(raw)
        if match:
            return False, match.group(1)
    indent = ""
    block = [HOOK_BEGIN + nl, f'{indent}clip = "{our_effect}"' + nl, HOOK_END + nl]
    lines[h + 1:h + 1] = block
    return True, our_effect


def _add_with_to_effect(lines: list[str], effect: str, our_effect: str, nl: str) -> bool:
    """Добавить наш эффект в with = [...] таблицы [effects.<effect>] (обратимо)."""
    span = _find_table(lines, f"[effects.{effect}]")
    if span is None:
        return False
    h, e = span
    for i in range(h + 1, e):
        match = _WITH_RE.match(lines[i])
        if not match:
            continue
        names = re.findall(r'"([^"]*)"', match.group(1))
        if our_effect in names:
            return False
        names.append(our_effect)
        old = lines[i].rstrip("\r\n")
        new_line = "with = [" + ", ".join(json.dumps(n, ensure_ascii=False) for n in names) + "]"
        prev = HOOK_PREV + json.dumps(old, ensure_ascii=False)
        lines[i:i + 1] = [prev + nl, HOOK_BEGIN + nl, new_line + nl, HOOK_END + nl]
        return True
    # многострочный with = [ ... ] не трогаем (редкий случай), чтобы не дублировать ключ
    if any(line.lstrip().startswith("with") and "=" in line for line in lines[h + 1:e]):
        return False
    # строки with нет — вставляем сразу после заголовка таблицы
    block = _hook_block(lines, f'with = ["{our_effect}"]', nl)
    lines[h + 1:h + 1] = block
    return True


def apply_hooks(text: str, our_effect: str) -> str:
    """Подключить наш эффект к графу взаимодействий (обратимо, с маркерами)."""
    nl = _newline_of(text)
    lines = text.splitlines(keepends=True)
    if not lines or lines[-1].endswith(("\n", "\r")):
        pass
    changed_any = False
    changed, _hub = _add_clip_to_none(lines, our_effect, nl)
    changed_any = changed_any or changed
    try:
        data = tomllib.loads("".join(lines))
    except Exception:  # noqa: BLE001
        return text
    interactions = data.get("interactions") if isinstance(data.get("interactions"), dict) else {}
    effects = data.get("effects") if isinstance(data.get("effects"), dict) else {}
    targets: list[str] = []
    for key, value in interactions.items():
        if not isinstance(value, dict):
            continue
        clip = value.get("clip")
        if isinstance(clip, str) and clip and clip not in targets:
            targets.append(clip)
    for target in targets:
        if target == our_effect or target not in effects:
            continue
        if _add_with_to_effect(lines, target, our_effect, nl):
            changed_any = True
    return "".join(lines) if changed_any else "".join(lines)


def clean_emotion_text(text: str) -> str:
    """Убрать наш блок эффекта и все правки-подключения."""
    return remove_hooks(remove_block(text))


# ── Маленькое хранилище активного показа ────────────────────────────────────


def _read_store(paths, log: logging.Logger | None = None) -> dict | None:
    path = store_path(paths)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        if log:
            log.warning("anim-library: не удалось прочитать %s: %s", path, exc)
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or data.get("emotion") not in emo.EMOTION_TITLES:
        return None
    return data


def _write_store(paths, data: dict) -> None:
    path = store_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text, backup=False)


def _drop_store(paths) -> None:
    try:
        store_path(paths).unlink()
    except OSError:
        pass


def current(paths, now: float | None = None, log: logging.Logger | None = None) -> dict | None:
    """Текущий активный показ эмоции (или None), с оставшимся временем."""
    if is_test_env():
        return None
    data = _read_store(paths)
    if data is None:
        return None
    now = time.time() if now is None else now
    expires_at = float(data.get("expires_at") or 0.0)
    result = dict(data)
    result["remaining"] = max(0.0, round(expires_at - now, 2))
    result["expired"] = now >= expires_at
    return result


def extend(paths, timeout: float, *, now: float | None = None, log: logging.Logger | None = None) -> dict:
    """Продлить таймаут активного показа (например, после перезапуска движка)."""
    if is_test_env():
        return {"ok": True, "extended": False, "reason": "под тестами живой набор не трогается"}
    data = _read_store(paths, log)
    if data is None:
        return {"ok": True, "extended": False, "active": False}
    value = emo.clamp_timeout(timeout)
    now_ts = time.time() if now is None else now
    data["timeout"] = round(value, 2)
    data["expires_at"] = round(now_ts + value, 3)
    _write_store(paths, data)
    return {"ok": True, "extended": True, "active": True, "emotion": data.get("emotion"), "timeout": data["timeout"], "expires_at": data["expires_at"]}


# ── Показ, снятие, таймаут, переприменение ──────────────────────────────────


def _write_emotion_text(path: Path, new_text: str, bom: bool) -> dict:
    ok_toml, err = validate_toml(new_text)
    if not ok_toml:
        return {"ok": False, "changed": False, "error": f"набор с блоком эмоции получился некорректным TOML ({err}) — файл не изменён"}
    try:
        changed = atomic_write_text(path, new_text, bom=bom, backup=True)
    except SetFileError as exc:
        return {"ok": False, "changed": False, "error": str(exc)}
    return {"ok": True, "changed": bool(changed), "error": None}


def _compose(text: str, emotion: str, mode: str, weight: float, fade: float, prop: str) -> str | None:
    """Собрать новый текст набора: блок эффекта + подключения; None — нет FX-заголовка."""
    cleaned = clean_emotion_text(text)
    if header_index(cleaned) < 0:
        return None
    states = state_names(cleaned) or ["idle"]
    block = build_block(emotion, mode=mode, weight=weight, fade=fade, prop=prop, pet_states=states)
    with_block = cleaned[:header_index(cleaned)] + block.strip("\n") + "\n\n" + cleaned[header_index(cleaned):]
    return apply_hooks(with_block, effect_name(emotion))


def _strip_on_path(path: Path, log: logging.Logger | None = None) -> dict:
    """Убрать наш блок и правки-подключения из файла набора (если они там есть)."""
    try:
        text, bom = read_text_exact(path)
    except SetFileError as exc:
        return {"ok": False, "changed": False, "removed": False, "error": str(exc), "path": str(path)}
    if not has_block(text) and not has_hooks(text):
        return {"ok": True, "changed": False, "removed": False, "error": None, "path": str(path)}
    base = clean_emotion_text(text)
    if base == text:
        return {"ok": True, "changed": False, "removed": False, "error": None, "path": str(path)}
    written = _write_emotion_text(path, base, bom)
    if not written.get("ok"):
        return {"ok": False, "changed": False, "removed": False, "error": written.get("error"), "path": str(path)}
    if log:
        log.info("anim-library: блок эмоции убран из %s", path)
    return {"ok": True, "changed": bool(written.get("changed")), "removed": True, "error": None, "path": str(path)}


def activate(
    paths,
    pack_path: Path | str | None,
    emotion: str,
    plan: dict | None = None,
    *,
    timeout: float | None = None,
    weight: float | None = None,
    fade: float | None = None,
    now: float | None = None,
    log: logging.Logger | None = None,
) -> dict:
    """Показать эмоцию: записать блок эффекта и подключить его к графу взаимодействий."""
    if is_test_env():
        return {"ok": True, "applied": False, "changed": False, "reason": "под тестами живой набор не трогается"}
    if emotion not in emo.EMOTION_TITLES:
        return {"ok": False, "applied": False, "changed": False, "error": f"неизвестная эмоция: {emotion!r}"}
    if not pack_path:
        return {"ok": True, "applied": False, "changed": False, "reason": "у активного персонажа нет собственного набора анимаций"}
    path = Path(str(pack_path))
    if not path.is_file():
        return {"ok": False, "applied": False, "changed": False, "error": f"не найден набор персонажа: {path}"}
    plan = plan if isinstance(plan, dict) else {}
    mode = "face" if plan.get("mode", "face") == "face" and plan.get("morph") else "pose_icon"
    try:
        weight_val = emo.clamp_weight(weight if weight is not None else (plan.get("final") or plan.get("weight") or emo.WEIGHT_DEFAULT))
        fade_val = emo.clamp_fade(fade if fade is not None else plan.get("fade", FADE_DEFAULT))
        timeout_val = emo.clamp_timeout(timeout if timeout is not None else plan.get("timeout", TIMEOUT_DEFAULT))
    except Exception:  # noqa: BLE001
        weight_val, fade_val, timeout_val = emo.WEIGHT_DEFAULT, FADE_DEFAULT, TIMEOUT_DEFAULT
    try:
        text, bom = read_text_exact(path)
    except SetFileError as exc:
        return {"ok": False, "applied": False, "changed": False, "error": str(exc)}
    prop = pick_prop(clean_emotion_text(text), emotion)
    new_text = _compose(text, emotion, mode, weight_val, fade_val, prop)
    if new_text is None:
        return {
            "ok": True, "applied": False, "changed": False,
            "reason": "в наборе персонажа нет FX-раздела «Контроллер Animation» — живой показ не пишем",
        }
    written = _write_emotion_text(path, new_text, bom)
    if not written.get("ok"):
        return {"ok": False, "applied": False, "changed": False, "error": written.get("error")}
    now_ts = time.time() if now is None else now
    entry = {
        "emotion": emotion,
        "effect": effect_name(emotion),
        "mode": mode,
        "preset": emotion if mode == "face" else "",
        "weight": round(weight_val, 3),
        "fade": round(fade_val, 3),
        "prop": prop,
        "timeout": round(timeout_val, 2),
        "started_at": round(now_ts, 3),
        "expires_at": round(now_ts + timeout_val, 3),
        "path": str(path),
        "fallback": plan.get("fallback"),
    }
    _write_store(paths, entry)
    if log:
        log.info(
            "anim-library: эмоция %s показана через эффект %s (%s, вес %.2f, таймаут %.1f с) в %s",
            emotion, entry["effect"], mode, weight_val, timeout_val, path,
        )
    return {
        "ok": True, "applied": True, "changed": bool(written.get("changed")), "error": None,
        "effect": entry["effect"], "emotion": emotion, "mode": mode,
        "preset": entry["preset"], "weight": entry["weight"], "fade": entry["fade"],
        "timeout": entry["timeout"], "expires_at": entry["expires_at"],
        "remaining": entry["timeout"], "path": str(path),
        "fallback": plan.get("fallback"), "message": plan.get("message"),
    }


def deactivate(paths, pack_path: Path | str | None = None, *, now: float | None = None, log: logging.Logger | None = None) -> dict:
    """Убрать блок эмоции и подключения (возврат к нейтрали) и очистить запомненный показ."""
    if is_test_env():
        return {"ok": True, "changed": False, "removed": False, "expired": False, "reason": "под тестами живой набор не трогается"}
    saved = _read_store(paths)
    target = pack_path or (saved.get("path") if saved else None)
    result: dict = {"ok": True, "changed": False, "removed": False, "expired": False, "error": None}
    if target:
        path = Path(str(target))
        if path.is_file():
            res = _strip_on_path(path, log)
            result.update(res)
            if not res.get("ok"):
                return result
            result["path"] = str(path)
    _drop_store(paths)
    return result


def check_expiry(paths, pack_path: Path | str | None = None, *, now: float | None = None, log: logging.Logger | None = None) -> dict:
    """Проверить таймаут показа: истёк — убрать блок и подключения из файла."""
    if is_test_env():
        return {"ok": True, "closed": False, "expired": False, "reason": "под тестами живой набор не трогается"}
    now_ts = time.time() if now is None else now
    saved = _read_store(paths)
    if saved is None:
        return {"ok": True, "closed": False, "expired": False, "active": False}
    expires_at = float(saved.get("expires_at") or 0.0)
    remaining = max(0.0, expires_at - now_ts)
    if now_ts < expires_at:
        return {
            "ok": True, "closed": False, "expired": False, "active": True,
            "emotion": saved.get("emotion"), "effect": saved.get("effect"),
            "remaining": round(remaining, 2), "expires_at": expires_at,
        }
    res = deactivate(paths, pack_path or saved.get("path"), now=now_ts, log=log)
    res.update({"active": False, "closed": True, "expired": True, "emotion": saved.get("emotion")})
    if log:
        log.info("anim-library: таймаут эмоции %s истёк — блок снят, лицо возвращается в нейтраль", saved.get("emotion"))
    return res


def reapply(paths, pack_path: Path | str | None = None, *, now: float | None = None, log: logging.Logger | None = None) -> dict:
    """Переприменить активный блок после синка/«Применить» копии (или снять истёкший)."""
    if is_test_env():
        return {"ok": True, "applied": False, "changed": False, "expired": False, "reason": "под тестами живой набор не трогается"}
    now_ts = time.time() if now is None else now
    saved = _read_store(paths)
    if saved is None:
        return {"ok": True, "applied": False, "changed": False, "expired": False, "active": False}
    if now_ts >= float(saved.get("expires_at") or 0.0):
        res = deactivate(paths, pack_path or saved.get("path"), now=now_ts, log=log)
        res.update({"applied": False, "active": False, "expired": True})
        return res
    target = pack_path or saved.get("path")
    if not target:
        return {"ok": True, "applied": False, "changed": False, "expired": False, "active": True, "reason": "неизвестен набор персонажа"}
    path = Path(str(target))
    if not path.is_file():
        return {"ok": True, "applied": False, "changed": False, "expired": False, "active": True, "reason": f"набор не найден: {path}"}
    try:
        text, bom = read_text_exact(path)
    except SetFileError as exc:
        return {"ok": False, "applied": False, "changed": False, "error": str(exc)}
    emotion = str(saved.get("emotion"))
    prop = saved.get("prop") or pick_prop(clean_emotion_text(text), emotion)
    new_text = _compose(
        text, emotion, str(saved.get("mode") or "face"),
        float(saved.get("weight", emo.WEIGHT_DEFAULT)), float(saved.get("fade", FADE_DEFAULT)), prop,
    )
    if new_text is None:
        return {"ok": True, "applied": False, "changed": False, "expired": False, "active": True, "reason": "в наборе нет FX-раздела «Контроллер Animation»"}
    if new_text != text:
        written = _write_emotion_text(path, new_text, bom)
        if not written.get("ok"):
            return {"ok": False, "applied": False, "changed": False, "error": written.get("error")}
        if written.get("changed") and log:
            log.info("anim-library: блок эмоции %s переприменён в %s", emotion, path)
    if str(saved.get("path") or "") != str(path):
        entry = dict(saved)
        entry["path"] = str(path)
        _write_store(paths, entry)
    return {
        "ok": True, "applied": True, "changed": bool(new_text != text), "expired": False, "active": True,
        "effect": saved.get("effect"), "emotion": emotion, "path": str(path),
        "remaining": max(0.0, round(float(saved.get("expires_at") or 0.0) - now_ts, 2)),
    }
