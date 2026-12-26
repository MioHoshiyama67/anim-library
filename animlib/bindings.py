"""Поля `when` каталога, подписи для карточек и блок библиотеки в наборе.

В версии 0.3 привязки библиотеки простые:

- «включено» (галочка на карточке) — состояние `as_lib_<id>` есть в наборе
  «Контроллер Animation»;
- `fade` — плавность перехода;
- для танцев (`category == "dances"`): темп музыки (`music`: slow/mid/fast) и
  частота смены (`reroll_secs`);
- для остальных: «сама от скуки» (`on_bored`, `bored_rate`).

Всё остальное (прогулки, работа, приветствие, появление, время суток) живёт в
окнах «Контроллер Animation». Старые поля `when` (`walk`, `work`, `greeting`,
`spawn`, `time_of_day`) по-прежнему читаются из `catalog.json`, но в интерфейсе
не показываются и в блок не попадают.

Сам блок `# anim-library: begin` … `# anim-library: end` содержит только клипы
и состояния `as_lib_*` (и временную замену `greet` для показа на модели).
Варианты `idle` и `dance_slow|mid|fast`, а также `reroll_secs` собирает
«Контроллер Animation» из `studio.json` (поле `lib`) — здесь они не дублируются.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Iterable

PERIODS = ("morning", "day", "evening", "night")
PERIOD_TITLES = {"morning": "утро", "day": "день", "evening": "вечер", "night": "ночь"}
PERIOD_HOURS = {"morning": (5, 12), "day": (12, 18), "evening": (18, 24), "night": (0, 5)}
MUSIC_BANDS = ("slow", "mid", "fast")
MUSIC_TITLES = {"slow": "медленная", "mid": "средняя", "fast": "быстрая"}
WHEN_FLAGS = ("walk", "work", "greeting", "spawn")
WHEN_FLAG_TITLES = {
    "walk": "прогулки",
    "work": "работа",
    "greeting": "приветствие",
    "spawn": "появление",
}
BORED_RATE_MIN = 0.05
BORED_RATE_MAX = 1.0
BORED_RATE_DEFAULT = 0.15
FADE_MIN = 0.0
FADE_MAX = 2.0
FADE_DEFAULT = 0.35
# Скорость воспроизведения клипа: 0.25 — вчетверо медленнее, 2.0 — вдвое быстрее.
SPEED_MIN = 0.25
SPEED_MAX = 2.0
SPEED_DEFAULT = 1.0
DANCE_REROLL = (20, 35)
REROLL_MIN = 5
REROLL_MAX = 600

DANCES_CATEGORY = "dances"
STUDIO_PACK_ID = "anim-studio-plus"
STUDIO_PACK_TITLE = "Контроллер Animation"

# \r? — потому что файлы наборов Astra бывают с переводами строк CRLF.
_STATE_RE = re.compile(r"^[ \t]*\[states\.([A-Za-z0-9_]+)\][ \t]*\r?$", re.M)


# ── Время суток ─────────────────────────────────────────────────────────────


def period_for_hour(hour: int) -> str:
    """Часть суток по часу: утро 5–12, день 12–18, вечер 18–24, ночь 0–5."""
    hour = int(hour) % 24
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 18:
        return "day"
    if 18 <= hour < 24:
        return "evening"
    return "night"


def current_period(now: float | None = None) -> str:
    stamp = time.time() if now is None else now
    return period_for_hour(time.localtime(stamp).tm_hour)


def period_matches(when: dict, period: str) -> bool:
    tod = when.get("time_of_day", "any")
    if tod == "any" or tod is None:
        return True
    if isinstance(tod, str):
        return tod == period
    return period in tod


# ── Нормализация when / fade ────────────────────────────────────────────────


def default_when() -> dict:
    return {
        "on_bored": False,
        "bored_rate": None,
        "music": [],
        "reroll_secs": list(DANCE_REROLL),
        "time_of_day": "any",
        "walk": False,
        "work": False,
        "greeting": False,
        "spawn": False,
    }


def _to_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "да")
    return bool(value)


def clamp_reroll(value: Any, default: tuple[int, int] = DANCE_REROLL) -> list[int]:
    """Интервал смены танца [мин, макс] в секундах (5–600)."""
    lo_d, hi_d = default
    if isinstance(value, dict):
        value = [value.get("min", value.get("lo", lo_d)), value.get("max", value.get("hi", hi_d))]
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return [int(lo_d), int(hi_d)]
    out: list[int] = []
    for item in value:
        try:
            num = float(item)
        except (TypeError, ValueError):
            num = float("nan")
        if num != num or num in (float("inf"), float("-inf")):
            return [int(lo_d), int(hi_d)]
        out.append(int(round(num)))
    lo = min(REROLL_MAX, max(REROLL_MIN, out[0]))
    hi = min(REROLL_MAX, max(REROLL_MIN, out[1]))
    if hi <= lo:
        hi = min(REROLL_MAX, lo + 1)
    return [lo, hi]


def normalize_when(raw: Any) -> tuple[dict, list[str]]:
    """Привести `when` к каноническому виду; вернуть (when, предупреждения)."""
    warnings: list[str] = []
    when = default_when()
    if raw is None:
        return when, warnings
    if not isinstance(raw, dict):
        warnings.append("поле when не объект — взяты значения по умолчанию")
        return when, warnings

    known = {"on_bored", "bored_rate", "music", "reroll_secs", "time_of_day", "walk", "work", "greeting", "spawn"}
    for key in raw:
        if key not in known:
            warnings.append(f"неизвестное поле when.{key} пропущено")

    when["on_bored"] = _to_bool(raw.get("on_bored", False))

    rate = raw.get("bored_rate", None)
    if rate is not None and not isinstance(rate, bool):
        try:
            rate_f = float(rate)
        except (TypeError, ValueError):
            warnings.append(f"when.bored_rate={rate!r} не число — пропущено")
            rate_f = None
        if rate_f is not None:
            if rate_f != rate_f:  # NaN
                rate_f = None
            if rate_f is not None:
                clamped = min(BORED_RATE_MAX, max(BORED_RATE_MIN, rate_f))
                if abs(clamped - rate_f) > 1e-9:
                    warnings.append(f"when.bored_rate={rate_f} ограничен до {clamped}")
                when["bored_rate"] = round(clamped, 4)
    if when["on_bored"] and when["bored_rate"] is None:
        when["bored_rate"] = BORED_RATE_DEFAULT
    if not when["on_bored"]:
        when["bored_rate"] = None

    music_raw = raw.get("music", None)
    bands: list[str] = []
    if isinstance(music_raw, str):
        music_raw = [music_raw]
    if isinstance(music_raw, (list, tuple)):
        for item in music_raw:
            name = str(item).strip().lower()
            if name in MUSIC_BANDS:
                if name not in bands:
                    bands.append(name)
            else:
                warnings.append(f"when.music: неизвестная полоса {item!r} пропущена")
    elif music_raw not in (None, False):
        warnings.append("when.music не список — пропущено")
    when["music"] = [b for b in MUSIC_BANDS if b in bands]

    if "reroll_secs" in raw and raw.get("reroll_secs") is not None:
        when["reroll_secs"] = clamp_reroll(raw.get("reroll_secs"))
    else:
        when["reroll_secs"] = list(DANCE_REROLL)

    tod_raw = raw.get("time_of_day", "any")
    if tod_raw is None or tod_raw == "any" or tod_raw == []:
        when["time_of_day"] = "any"
    elif isinstance(tod_raw, str):
        name = tod_raw.strip().lower()
        if name == "any":
            when["time_of_day"] = "any"
        elif name in PERIODS:
            when["time_of_day"] = [name]
        else:
            warnings.append(f"when.time_of_day={tod_raw!r} неизвестно — взято «any»")
            when["time_of_day"] = "any"
    elif isinstance(tod_raw, (list, tuple)):
        chosen: list[str] = []
        for item in tod_raw:
            name = str(item).strip().lower()
            if name in PERIODS:
                if name not in chosen:
                    chosen.append(name)
            else:
                warnings.append(f"when.time_of_day: неизвестная часть суток {item!r} пропущена")
        chosen = [p for p in PERIODS if p in chosen]
        when["time_of_day"] = "any" if (not chosen or len(chosen) == len(PERIODS)) else chosen
    else:
        warnings.append("when.time_of_day не строка и не список — взято «any»")
        when["time_of_day"] = "any"

    for flag in WHEN_FLAGS:
        when[flag] = _to_bool(raw.get(flag, False))
    return when, warnings


def clamp_speed(value: Any, default: float = SPEED_DEFAULT) -> float:
    """Скорость клипа в допустимых пределах 0.25–2.0 (иначе — значение по умолчанию)."""
    try:
        speed = float(value)
    except (TypeError, ValueError):
        return default
    if speed != speed:  # NaN
        return default
    return round(min(SPEED_MAX, max(SPEED_MIN, speed)), 3)


def clamp_fade(value: Any) -> float:
    try:
        fade = float(value)
    except (TypeError, ValueError):
        return FADE_DEFAULT
    if fade != fade:  # NaN
        return FADE_DEFAULT
    return round(min(FADE_MAX, max(FADE_MIN, fade)), 2)


def default_when_for_category(category: str) -> dict:
    """Привязки по умолчанию для своего импорта, если выбрано «авто по категории»."""
    cat = (category or "").strip().lower()
    when = default_when()
    if cat in ("idle", "sitting", "emotions", "workout"):
        when["on_bored"] = True
        when["bored_rate"] = BORED_RATE_DEFAULT
    elif cat == DANCES_CATEGORY:
        when["music"] = list(MUSIC_BANDS)
        when["reroll_secs"] = list(DANCE_REROLL)
    elif cat == "walking":
        when["walk"] = True
    elif cat == "work":
        when["work"] = True
    elif cat == "greeting":
        when["greeting"] = True
    elif cat == "spawn":
        when["spawn"] = True
    return when


def when_for_binding(binding: str, category: str = "") -> dict:
    """Привязка из формы импорта → when."""
    binding = (binding or "auto").strip().lower()
    if binding == "auto":
        return default_when_for_category(category)
    when = default_when()
    if binding == "bored":
        when["on_bored"] = True
        when["bored_rate"] = BORED_RATE_DEFAULT
    elif binding == "music":
        when["music"] = list(MUSIC_BANDS)
    elif binding == "walk":
        when["walk"] = True
    elif binding == "work":
        when["work"] = True
    elif binding == "greeting":
        when["greeting"] = True
    elif binding == "spawn":
        when["spawn"] = True
    elif binding == "emotion":
        when["on_bored"] = True
        when["bored_rate"] = BORED_RATE_DEFAULT
    return when


def _time_text(when: dict) -> str:
    tod = when.get("time_of_day", "any")
    if tod == "any":
        return "любое"
    return ", ".join(PERIOD_TITLES.get(p, p) for p in tod)


def describe_when(when: dict) -> str:
    """Короткая русская подпись привязок для комментария в блоке."""
    parts: list[str] = []
    if when.get("on_bored"):
        rate = when.get("bored_rate")
        rate_s = f" ({round(rate * 100)}%)" if isinstance(rate, (int, float)) else ""
        parts.append("от скуки" + rate_s)
    if when.get("music"):
        parts.append("под музыку: " + ", ".join(MUSIC_TITLES[b] for b in when["music"]))
    for flag in WHEN_FLAGS:
        if when.get(flag):
            parts.append(WHEN_FLAG_TITLES[flag])
    parts.append("время: " + _time_text(when))
    return "; ".join(parts)


def when_badges(when: dict) -> list[str]:
    """Короткие русские значки привязок для карточки клипа."""
    out: list[str] = []
    if when.get("on_bored"):
        rate = when.get("bored_rate")
        if isinstance(rate, (int, float)):
            out.append(f"от скуки · {round(rate * 100)}%")
        else:
            out.append("от скуки")
    music = [b for b in MUSIC_BANDS if b in (when.get("music") or [])]
    if music:
        out.append("под музыку: " + ", ".join(MUSIC_TITLES[b] for b in music))
    for flag in WHEN_FLAGS:
        if when.get(flag):
            out.append(WHEN_FLAG_TITLES[flag])
    if when.get("time_of_day", "any") != "any":
        out.append("время: " + _time_text(when))
    return out


def studio_fields(when: dict) -> dict:
    """Поля `when` в виде, привычном окнам «Контроллер Animation»."""
    tod = when.get("time_of_day", "any")
    return {
        "when_bored": bool(when.get("on_bored")),
        "bored_rate": when.get("bored_rate"),
        "music": list(when.get("music") or []),
        "time_of_day": tod if tod is not None else "any",
        "walk": bool(when.get("walk")),
        "work": bool(when.get("work")),
        "greeting": bool(when.get("greeting")),
        "spawn": bool(when.get("spawn")),
    }


# ── Момент воспроизведения: слоты Anim Studio, команды и автозапуск ─────────

# Порядок и подписи пунктов, к которым можно привязать клип библиотеки.
STUDIO_SLOT_MODES = (
    "manual", "bored", "music", "greet",
    "mouse.near", "mouse.shake",
    "life.morning", "life.back", "life.evening", "life.night",
    "drag", "custom",
)
MODE_TITLES = {
    "manual": "Только вручную",
    "bored": "Сама от скуки",
    "music": "Под музыку",
    "greet": "При появлении",
    "mouse.near": "Курсор на ней",
    "mouse.shake": "Курсор трясёт её",
    "life.morning": "Утро",
    "life.back": "Возвращение",
    "life.evening": "Вечер",
    "life.night": "После полуночи",
    "drag": "При перетаскивании",
    "custom": "Своя команда",
}
# Слоты, которые занимают поле в studio.json или собственное состояние персонажа:
# им нужен собственный набор персонажа (не встроенный).
MODE_NEEDS_BASE = {
    "manual": False,
    "bored": False,
    "music": False,
    "greet": False,
    "custom": False,
    "drag": True,
    "mouse.near": True,
    "mouse.shake": True,
    "life.morning": True,
    "life.back": True,
    "life.evening": True,
    "life.night": True,
}
# Слоты-поля studio.json: id -> (раздел, поле).
STUDIO_SLOT_FIELDS = {
    "mouse.near": ("mouse", "near"),
    "mouse.shake": ("mouse", "shake"),
    "life.morning": ("life", "morning"),
    "life.back": ("life", "back"),
    "life.evening": ("life", "evening"),
    "life.night": ("life", "night"),
}
# Слоты, которые можно занять клипом (поле studio.json, drag или greet).
CLIP_SLOTS = tuple(STUDIO_SLOT_FIELDS) + ("drag", "greet")


def normalize_mode(mode: Any) -> str:
    """Привести момент воспроизведения к известному id (иначе — «manual»)."""
    name = str(mode or "").strip().lower()
    return name if name in STUDIO_SLOT_MODES else "manual"


def slot_for_mode(mode: Any) -> str:
    """Слот, который занимает режим (пусто для автозапуска/команды)."""
    name = normalize_mode(mode)
    if name in STUDIO_SLOT_FIELDS or name in ("drag", "greet"):
        return name
    return ""


def mode_for_clip(when: dict, slot: Any = "") -> str:
    """Итоговый момент воспроизведения: непустой слот важнее when."""
    slot_name = str(slot or "").strip().lower()
    if slot_name in CLIP_SLOTS:
        return slot_name
    if when.get("on_bored"):
        return "bored"
    if when.get("music"):
        return "music"
    return "manual"


def studio_slots_doc() -> list[dict]:
    """Список пунктов для окон «Контроллера Animation»: id, подпись, нужен ли набор."""
    return [
        {"id": mode, "title": MODE_TITLES[mode], "needs_base": bool(MODE_NEEDS_BASE[mode])}
        for mode in STUDIO_SLOT_MODES
    ]


def badges_for(when: dict, mode: Any = "") -> list[str]:
    """Значки карточки с учётом выбранного момента воспроизведения."""
    name = normalize_mode(mode)
    if slot_for_mode(name):
        title = MODE_TITLES[name]
        return [title[:1].lower() + title[1:]]
    return when_badges(when)


def auto_text(when: dict) -> str:
    """Понятная строка на карточке: когда клип играет сам."""
    parts: list[str] = []
    music = [b for b in MUSIC_BANDS if b in (when.get("music") or [])]
    if music:
        parts.append("играет: под музыку (" + ", ".join(MUSIC_TITLES[b] for b in music) + ")")
    if when.get("on_bored"):
        rate = when.get("bored_rate")
        if isinstance(rate, (int, float)):
            parts.append(f"играет: сама от скуки (частота {round(rate * 100)}%)")
        else:
            parts.append("играет: сама от скуки")
    if not parts:
        return "не запускается сама, только вручную"
    return " · ".join(parts)


# ── Имена файлов и состояний ────────────────────────────────────────────────


def lib_state_name(state: str) -> str:
    """Имя состояния в собственном наборе персонажа для команд «Контроллера Animation».

    Не начинается с `as_` намеренно: команды «сыграть анимацию» ищут состояние
    в основном наборе персонажа.
    """
    stem = state[len("as_lib_"):] if state.startswith("as_lib_") else state
    stem = re.sub(r"[^A-Za-z0-9_]+", "_", stem).strip("_") or "clip"
    return "lib_" + stem


def clip_file_name(state: str, ext: str) -> str:
    """Имя файла клипа внутри `clips/anim-library/` набора."""
    stem = state[len("as_lib_"):] if state.startswith("as_lib_") else state
    stem = re.sub(r"[^A-Za-z0-9_]+", "_", stem).strip("_") or "clip"
    ext = ext if ext.startswith(".") else "." + ext
    return stem + ext.lower()


# ── Сборка блока набора ─────────────────────────────────────────────────────


def toml_str(value: Any) -> str:
    """Строка TOML в кавычках (JSON-экранирование совместимо с TOML)."""
    text = str(value).replace("\r", " ").replace("\n", " ").replace("\x00", "")
    return json.dumps(text, ensure_ascii=False)


def _comment(value: Any) -> str:
    return str(value).replace("\r", " ").replace("\n", " ").strip()


def state_names(text: str) -> set[str]:
    """Имена состояний `[states.<имя>]`, определённых в тексте набора."""
    return set(_STATE_RE.findall(text or ""))


def greet_defined(text: str) -> bool:
    return "greet" in state_names(text)


def lib_block_lines(
    clips: Iterable[dict],
    *,
    speed_of=None,
    base_states: Iterable[str] | None = None,
) -> list[str]:
    """Тело блока библиотеки: клипы и состояния `as_lib_*`.

    ``clips`` — список словарей: ``state``, ``title``, ``file``
    (``clips/anim-library/...``), ``source``, ``loop``, ``fade``,
    ``pack_title``. ``speed_of`` — необязательная функция ``state -> float``
    для скорости клипа из настроек копии (``studio.json``).
    ``base_states`` — имена состояний, уже определённых в наборе: переходы
    ``clip_finished → idle`` и ``dragged → drag`` пишутся только к ним.
    Формат совпадает с ``libBlockToml`` в ``dist/index.js`` копии.
    """
    items = [c for c in clips if c.get("state")]
    items.sort(key=lambda c: str(c["state"]))
    states = set(base_states) if base_states is not None else {"idle", "drag"}
    has_idle = "idle" in states
    has_drag = "drag" in states
    L: list[str] = [
        "# Блок плагина «Библиотека Animation» (anim-library). Создан автоматически;",
        "# ручные правки внутри блока будут перезаписаны, остальной набор не меняется.",
        f"# Состояний: {len(items)}.",
        "# Состояния as_lib_* — обычные состояния набора: Astra → Модель → Анимации.",
        "",
    ]
    for clip in items:
        state = str(clip["state"])
        title = _comment(clip.get("title") or state)
        pack_title = _comment(clip.get("pack_title") or "")
        fade = clamp_fade(clip.get("fade", FADE_DEFAULT))
        loop = bool(clip.get("loop", False))
        comment = f"# {state} — {title}"
        if pack_title:
            comment += f" ({pack_title})"
        L.append(comment)
        L.append("[[clips]]")
        L.append(f"name = {toml_str(state)}")
        L.append(f"file = {toml_str(clip['file'])}")
        source = clip.get("source")
        if source:
            L.append(f"source = {toml_str(source)}")
        L.append(f"loop = {'true' if loop else 'false'}")
        L.append(f"fade = {fade:.2f}")
        speed = 1.0
        if speed_of is not None:
            speed = clamp_speed(speed_of(state))
        if abs(speed - 1.0) > 1e-6:
            L.append(f"speed = {speed:.3f}")
        L.append("")
        L.append(f"[states.{state}]")
        L.append(f"clip = {toml_str(state)}")
        L.append(f"loop = {'true' if loop else 'false'}")
        L.append(f"fade = {fade:.2f}")
        if not loop and has_idle:
            L.append(f"[[states.{state}.transitions]]")
            L.append('on = "clip_finished"')
            L.append('to = "idle"')
        if has_drag:
            L.append(f"[[states.{state}.transitions]]")
            L.append('on = "dragged"')
            L.append('to = "drag"')
        L.append("")
    while L and L[-1] == "":
        L.pop()
    return L


def _greet_lines(
    clip: dict,
    *,
    has_idle: bool,
    has_drag: bool,
    loop: bool,
    preview: bool,
) -> list[str]:
    fade = clamp_fade(clip.get("fade", FADE_DEFAULT))
    L: list[str] = [""]
    if preview:
        L.append(
            "# Проверка на модели: временно играет вместо приветствия (greet) после перезапуска аватара"
            + (" — по кругу до остановки показа." if loop else " — один раз, затем обычная стойка idle.")
        )
    else:
        L.append("# Привязка «при появлении»: играет вместо приветствия (greet)")
    L.append("[states.greet]")
    L.append('merge = "replace"')
    L.append(f"clip = {toml_str(clip['state'])}")
    L.append(f"loop = {'true' if loop else 'false'}")
    L.append(f"fade = {fade:.2f}")
    if not loop and has_idle:
        L.append("[[states.greet.transitions]]")
        L.append('on = "clip_finished"')
        L.append('to = "idle"')
    if has_drag:
        L.append("[[states.greet.transitions]]")
        L.append('on = "dragged"')
        L.append('to = "drag"')
    return L


def build_block(
    clips: Iterable[dict],
    *,
    base_text: str,
    preview_state: str | None = None,
    preview_loop: bool = False,
    speed_of=None,
    period: str | None = None,
    include_auto: bool | None = None,
) -> str:
    """Собрать тело блока библиотеки (без маркеров).

    ``preview_state`` — клип показа на модели (временно играет вместо
    приветствия); ``preview_loop`` — показывать его по кругу до остановки.
    ``period`` — часть суток: варианты `idle` и `dance_*` пишутся только для
    привязок, подходящих к этому времени; состояния `as_lib_*` есть всегда.
    ``include_auto`` — писать ли автозапуск (варианты idle/dance_*).
    """
    clips = [c for c in clips if c.get("state")]
    if include_auto is None:
        # Автозапуск (idle/dance_*) пишем, только если у клипа он задан явно
        # или режим не указан; слоты Anim Studio и «при появлении» его не включают.
        include_auto = any(
            (bool((c.get("when") or {}).get("on_bored")) or bool((c.get("when") or {}).get("music")))
            and str(c.get("mode") or "") in ("", "bored", "music")
            for c in clips if isinstance(c.get("when") or {}, dict)
        )
    if preview_state:
        # На время показа на модели клип играет по кругу (preview_loop) или один раз.
        adjusted = []
        for c in clips:
            if str(c.get("state")) == preview_state:
                c = dict(c, loop=bool(preview_loop))
            adjusted.append(c)
        clips = adjusted
    existing = state_names(base_text)
    has_idle = "idle" in existing
    has_drag = "drag" in existing
    has_greet = greet_defined(base_text)
    if period is None:
        period = current_period()

    L = list(lib_block_lines(clips, speed_of=speed_of, base_states=existing))

    # ── Автозапуск: варианты idle и dance_slow|mid|fast (по времени суток) ──
    auto: list[str] = []
    idle_table = False
    made_tables: set[str] = set()

    def _blank() -> None:
        if auto and auto[-1] != "":
            auto.append("")

    if include_auto:
        for c in clips:
            state = str(c["state"])
            when = c.get("when") or {}
            if not isinstance(when, dict):
                continue
            if c.get("slot") == "greet":
                continue
            if not period_matches(when, period):
                continue
            if when.get("on_bored"):
                rate = when.get("bored_rate")
                try:
                    weight = float(rate) if rate is not None else BORED_RATE_DEFAULT
                except (TypeError, ValueError):
                    weight = BORED_RATE_DEFAULT
                weight = min(BORED_RATE_MAX, max(BORED_RATE_MIN, weight))
                if not has_idle and not idle_table:
                    idle_table = True
                    auto.extend(["[states.idle]", 'merge = "extend"'])
                auto.extend([
                    "[[states.idle.variants]]",
                    f"clip = {toml_str(state)}",
                    f"weight = {weight:.3f}",
                ])
                _blank()
            bands = [b for b in MUSIC_BANDS if b in (when.get("music") or [])]
            for band in bands:
                name = f"dance_{band}"
                if name not in existing and name not in made_tables:
                    made_tables.add(name)
                    auto.extend([
                        f"[states.{name}]",
                        'merge = "extend"',
                        'pick = "random"',
                        f"reroll_secs = [{DANCE_REROLL[0]}, {DANCE_REROLL[1]}]",
                    ])
                auto.extend([f"[[states.{name}.variants]]", f"clip = {toml_str(state)}"])
                _blank()

    # ──greet: привязка «при появлении» и показ на модели ──
    greet_lines: list[str] = []
    preview_clip = next((c for c in clips if c.get("state") == preview_state), None) if preview_state else None
    greet_clip = next((c for c in clips if c.get("slot") == "greet"), None)
    if preview_clip is not None:
        if not has_greet:
            greet_lines = _greet_lines(preview_clip, has_idle=has_idle, has_drag=has_drag, loop=bool(preview_loop), preview=True)
    elif greet_clip is not None and not has_greet:
        greet_lines = _greet_lines(greet_clip, has_idle=has_idle, has_drag=has_drag, loop=bool(greet_clip.get("loop", False)), preview=False)

    if auto or greet_lines:
        while L and L[-1] == "":
            L.pop()
        L.append("")
        L.extend(auto)
        while L and L[-1] == "":
            L.pop()
        L.extend(greet_lines)

    while L and L[-1] == "":
        L.pop()
    return "\n".join(L)


def build_character_block(clips: Iterable[dict], *, base_text: str) -> str:
    """Собрать блок собственного набора персонажа: состояния lib_* для команд.

    ``clips`` — список словарей ``state`` (``lib_<id>``), ``title``, ``file``,
    ``source``, ``fade``. Состояния однократные: после клипа — обычная стойка idle.
    """
    clips = [c for c in clips if c.get("state")]
    existing = state_names(base_text)
    has_idle = "idle" in existing
    has_drag = "drag" in existing
    L: list[str] = [
        "# Блок плагина «Библиотека Animation» (anim-library): состояния персонажа lib_* для окон",
        "# «Контроллер Animation» («Мышь и сон», «Время суток») и своих команд/триггеров. Создан автоматически;",
        f"# ручные правки внутри блока будут перезаписаны. Состояний: {len(clips)}.",
        "",
    ]
    for clip in sorted(clips, key=lambda c: str(c["state"])):
        state = str(clip["state"])
        title = _comment(clip.get("title") or state)
        fade = clamp_fade(clip.get("fade", FADE_DEFAULT))
        L.append(f"# {state} — {title}; один раз, затем обычная стойка ожидания")
        L.append("[[clips]]")
        L.append(f"name = {toml_str(state)}")
        L.append(f"file = {toml_str(clip['file'])}")
        source = clip.get("source")
        if source:
            L.append(f"source = {toml_str(source)}")
        L.append("loop = false")
        L.append(f"fade = {fade:.2f}")
        speed = clamp_speed(clip.get("speed", 1.0))
        if abs(speed - 1.0) > 1e-6:
            L.append(f"speed = {speed:.3f}")
        L.append("")
        L.append(f"[states.{state}]")
        L.append(f"clip = {toml_str(state)}")
        L.append("loop = false")
        L.append(f"fade = {fade:.2f}")
        if has_idle:
            L.append(f"[[states.{state}.transitions]]")
            L.append('on = "clip_finished"')
            L.append('to = "idle"')
        if has_drag:
            L.append(f"[[states.{state}.transitions]]")
            L.append('on = "dragged"')
            L.append('to = "drag"')
        L.append("")
    while L and L[-1] == "":
        L.pop()
    return "\n".join(L)
