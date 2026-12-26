"""Эмоции и безопасная мимика (раздел 6 ТЗ).

Правила, которые здесь зашиты и проверяются тестами:

1. Карта выражений: VRM 1.0 — happy / angry / sad / relaxed / surprised;
   VRM 0.x — joy / angry / sorrow / fun / surprised (happy→joy, sad→sorrow и т. п.).
2. Нет морфа или модель не VRM — эмоция показывается позой костей и значком,
   пользователю прямо говорится: «на этой модели лицо не покажет, покажу позой и значком».
3. Мимика — отдельный слой с приоритетом поверх анимации, плавный вход/выход
   0,2–0,3 с; ключи эмоции — отдельная дорожка (слой не смешивается с клипом).
4. Свои названия морфов привязываются профилем по модели (какой морф считать радостью).
5. Вес покоя запоминается, применяется дельта (целевое минус базовое).
6. Вес морфов ограничен 0,4–0,8; калиброванное значение хранится в профиле.
7. Каналы глаз (моргание, взгляд) не трогаются; слоёв лица не больше двух.
8. У эмоции есть таймаут и обязательный возврат в нейтраль; при смене модели —
   сброс всех слоёв и пересчёт карты.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .vrm import (
    EMOTION_TITLES,
    EMOTIONS,
    VRM0_PRESET_FOR,
    VRM1_PRESET_FOR,
    ModelInfo,
    _looks_like_eye,
)

WEIGHT_MIN = 0.4
WEIGHT_MAX = 0.8
WEIGHT_DEFAULT = 0.6
FADE_MIN = 0.2
FADE_MAX = 0.3
FADE_DEFAULT = 0.25
TIMEOUT_MIN = 1.0
TIMEOUT_MAX = 30.0
TIMEOUT_DEFAULT = 4.0
MAX_FACE_LAYERS = 2
LAYER_PRIORITY = 10

FALLBACK_MESSAGE = "на этой модели лицо не покажет, покажу позой и значком"

FALLBACK_POSE = {
    "happy": ("pose_cheer", "руки вверх, лёгкий наклон"),
    "angry": ("pose_stomp", "наклон вперёд, кулаки"),
    "sad": ("pose_slump", "опущенные плечи, голова вниз"),
    "relaxed": ("pose_breathe", "спокойная стойка, рука на груди"),
    "surprised": ("pose_jump_back", "шаг назад, руки в стороны"),
}
FALLBACK_ICON = {
    "happy": "hearts",
    "angry": "anger",
    "sad": "tears",
    "relaxed": "zzz",
    "surprised": "question",
}
ICON_TITLES = {
    "hearts": "сердечки",
    "anger": "злость",
    "tears": "слёзки",
    "zzz": "Z z z",
    "question": "вопросики",
}


# ── Ограничения и дельта ────────────────────────────────────────────────────


def clamp_weight(value: Any) -> float:
    """Вес мимики: ползунок 0,4–0,8, по умолчанию 0,6."""
    try:
        weight = float(value)
    except (TypeError, ValueError):
        return WEIGHT_DEFAULT
    if weight != weight:
        return WEIGHT_DEFAULT
    return round(min(WEIGHT_MAX, max(WEIGHT_MIN, weight)), 3)


def clamp_fade(value: Any) -> float:
    """Плавность слоя лица: 0,2–0,3 с."""
    try:
        fade = float(value)
    except (TypeError, ValueError):
        return FADE_DEFAULT
    if fade != fade:
        return FADE_DEFAULT
    return round(min(FADE_MAX, max(FADE_MIN, fade)), 3)


def clamp_timeout(value: Any) -> float:
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        return TIMEOUT_DEFAULT
    if timeout != timeout:
        return TIMEOUT_DEFAULT
    return round(min(TIMEOUT_MAX, max(TIMEOUT_MIN, timeout)), 2)


def compute_delta(rest_weight: float, target_weight: float) -> float:
    """Дельта от позы покоя: целевое минус базовое."""
    return float(target_weight) - float(rest_weight)


def apply_delta(rest_weight: float, target_weight: float) -> float:
    """Итоговый вес морфа = вес покоя + дельта (не накапливается поверх покоя)."""
    final = float(rest_weight) + compute_delta(rest_weight, target_weight)
    return round(min(1.0, max(0.0, final)), 4)


# ── Карта морфов ────────────────────────────────────────────────────────────


def build_morph_map(model: ModelInfo, profile_map: dict | None = None) -> dict[str, dict]:
    """Карта «эмоция → морф модели» с учётом профиля по модели."""
    profile_map = profile_map if isinstance(profile_map, dict) else {}
    result: dict[str, dict] = {}
    for emotion in EMOTIONS:
        entry: dict[str, Any] = {"morph": None, "source": None, "preset": None, "reason": ""}
        custom = profile_map.get(emotion)
        if isinstance(custom, str) and custom.strip():
            custom_name = custom.strip()
            morph = model.by_name(custom_name)
            if custom_name == "__pose__":
                entry["source"] = "profile"
                entry["reason"] = "в профиле выбрано: поза и значок"
                result[emotion] = entry
                continue
            if morph is None:
                entry["source"] = "profile"
                entry["reason"] = f"морф «{custom_name}» из профиля не найден в модели"
                result[emotion] = entry
                continue
            if morph.is_eye or _looks_like_eye(morph.name):
                entry["source"] = "profile"
                entry["reason"] = f"морф «{morph.name}» — канал глаз, его трогать нельзя"
                result[emotion] = entry
                continue
            if not morph.usable:
                entry["source"] = "profile"
                entry["reason"] = f"морф «{morph.name}» не подходит для эмоции (губы или нейтраль)"
                result[emotion] = entry
                continue
            entry.update(morph=morph.name, source="profile", preset=morph.preset or None, reason="")
            result[emotion] = entry
            continue

        if not model.is_vrm:
            entry["reason"] = model.error or "модель не VRM — морфов лица нет"
            result[emotion] = entry
            continue
        preset = VRM1_PRESET_FOR[emotion] if model.vrm_version == "1.0" else VRM0_PRESET_FOR[emotion]
        morph = model.find_preset(preset)
        if morph is not None and morph.usable:
            entry.update(morph=morph.name, source="preset", preset=preset, reason="")
        else:
            version = "VRM 1.0" if model.vrm_version == "1.0" else "VRM 0.x"
            entry["preset"] = preset
            entry["reason"] = (
                f"у модели ({version}) нет морфа для эмоции «{EMOTION_TITLES[emotion]}» "
                f"(искали пресет {preset})"
            )
        result[emotion] = entry
    return result


def plan_emotion(
    emotion: str,
    model: ModelInfo,
    profile: dict | None = None,
    *,
    now: float | None = None,
) -> dict:
    """План показа эмоции на модели: мимика слоем или поза + значок."""
    if emotion not in EMOTIONS:
        raise ValueError(f"неизвестная эмоция: {emotion!r}")
    profile = profile if isinstance(profile, dict) else {}
    weight = clamp_weight(profile.get("weight", WEIGHT_DEFAULT))
    timeout = clamp_timeout(profile.get("timeout", TIMEOUT_DEFAULT))
    rest_all = profile.get("rest") if isinstance(profile.get("rest"), dict) else {}
    morph_map = build_morph_map(model, profile.get("morph_map"))
    entry = morph_map[emotion]
    now = time.time() if now is None else now

    plan: dict[str, Any] = {
        "ok": True,
        "emotion": emotion,
        "title": EMOTION_TITLES[emotion],
        "map": morph_map,
        "model": {
            "is_vrm": model.is_vrm,
            "vrm_version": model.vrm_version,
            "error": model.error,
        },
        "weight": weight,
        "timeout": timeout,
        "fade": FADE_DEFAULT,
        "max_layers": MAX_FACE_LAYERS,
        "eye_touched": [],
        "fallback": None,
        "morph": None,
        "rest": None,
        "target": None,
        "delta": None,
        "final": None,
        "layer": None,
        "mode": "face",
        "message": None,
        "reason": "",
    }
    morph_name = entry.get("morph")
    if not morph_name:
        pose_key, pose_title = FALLBACK_POSE[emotion]
        icon_key = FALLBACK_ICON[emotion]
        plan.update({
            "mode": "pose_icon",
            "message": FALLBACK_MESSAGE,
            "reason": entry.get("reason") or "морф лица не найден",
            "fallback": {
                "pose_key": pose_key,
                "pose_title": pose_title,
                "icon_key": icon_key,
                "icon_title": ICON_TITLES[icon_key],
            },
        })
        return plan

    rest = float(rest_all.get(morph_name, 0.0) or 0.0)
    rest = min(1.0, max(0.0, rest))
    target = weight
    delta = compute_delta(rest, target)
    final = apply_delta(rest, target)
    plan.update({
        "morph": morph_name,
        "rest": round(rest, 4),
        "target": round(target, 4),
        "delta": round(delta, 4),
        "final": round(final, 4),
        "layer": {
            "name": f"emotion:{emotion}",
            "emotion": emotion,
            "morph": morph_name,
            "rest": round(rest, 4),
            "target": round(target, 4),
            "delta": round(delta, 4),
            "final": round(final, 4),
            "fade": FADE_DEFAULT,
            "priority": LAYER_PRIORITY,
            "started_at": now,
            "expires_at": now + timeout,
            "timeout": timeout,
        },
    })
    return plan


# ── Слои лица ───────────────────────────────────────────────────────────────


@dataclass
class FaceLayer:
    name: str
    emotion: str
    morphs: dict[str, float] = field(default_factory=dict)
    priority: int = LAYER_PRIORITY
    fade: float = FADE_DEFAULT
    started_at: float = 0.0
    timeout: float = TIMEOUT_DEFAULT

    def expired(self, now: float) -> bool:
        return now - self.started_at >= self.timeout

    def to_dict(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        return {
            "name": self.name,
            "emotion": self.emotion,
            "morphs": {k: round(float(v), 4) for k, v in self.morphs.items()},
            "priority": self.priority,
            "fade": self.fade,
            "started_at": self.started_at,
            "timeout": self.timeout,
            "expires_at": self.started_at + self.timeout,
            "remaining": max(0.0, round(self.started_at + self.timeout - now, 2)),
            "expired": self.expired(now),
        }


class EmotionScheduler:
    """Слои мимики: приоритет, не больше двух слоёв, таймаут → нейтраль.

    Класс не знает про интерфейс и файлы: только расчёт весов и времени,
    поэтому проверяется тестами напрямую.
    """

    def __init__(self, *, weight: float = WEIGHT_DEFAULT, timeout: float = TIMEOUT_DEFAULT):
        self.layers: list[FaceLayer] = []
        self.rest: dict[str, float] = {}
        self.eye_morphs: set[str] = set()
        self.weight: float = clamp_weight(weight)
        self.timeout: float = clamp_timeout(timeout)
        self.model_key: str | None = None
        self.active_emotion: str | None = None
        self.last_event: str = "neutral"

    # ── модель ──
    def on_model_changed(
        self,
        model_key: str | None,
        *,
        rest: dict | None = None,
        eye_morphs: list[str] | tuple[str, ...] | None = None,
    ) -> bool:
        """Смена модели: полный сброс слоёв, весов покоя и каналов глаз."""
        changed = model_key != self.model_key
        self.layers.clear()
        self.active_emotion = None
        self.model_key = model_key
        self.rest = {}
        if isinstance(rest, dict):
            for name, value in rest.items():
                if isinstance(name, str) and isinstance(value, (int, float)) and not isinstance(value, bool):
                    self.rest[name] = min(1.0, max(0.0, float(value)))
        self.eye_morphs = {str(m).lower() for m in (eye_morphs or []) if str(m).strip()}
        self.last_event = "model_changed" if changed else "model_ready"
        return changed

    def is_eye(self, morph: str) -> bool:
        return str(morph).lower() in self.eye_morphs

    def set_weight(self, weight: Any) -> float:
        self.weight = clamp_weight(weight)
        return self.weight

    def set_timeout(self, timeout: Any) -> float:
        self.timeout = clamp_timeout(timeout)
        return self.timeout

    # ── слои ──
    def trigger(
        self,
        emotion: str,
        morphs: dict[str, float],
        *,
        now: float | None = None,
        fade: Any = FADE_DEFAULT,
        priority: int = LAYER_PRIORITY,
        timeout: Any = None,
        name: str | None = None,
    ) -> FaceLayer | None:
        """Добавить слой эмоции. Каналы глаз отбрасываются; слоёв не больше двух."""
        now = time.time() if now is None else now
        safe: dict[str, float] = {}
        for morph, weight in (morphs or {}).items():
            if not isinstance(morph, str) or not morph:
                continue
            if self.is_eye(morph):
                continue
            safe[morph] = clamp_weight(weight)
        if not safe:
            return None
        layer = FaceLayer(
            name=name or f"emotion:{emotion}",
            emotion=emotion,
            morphs=safe,
            priority=int(priority),
            fade=clamp_fade(fade),
            started_at=now,
            timeout=clamp_timeout(self.timeout if timeout is None else timeout),
        )
        self.layers = [l for l in self.layers if l.name != layer.name]
        self.layers.append(layer)
        self._enforce_limit()
        self.active_emotion = layer.emotion
        self.last_event = "triggered"
        return layer

    def _enforce_limit(self) -> None:
        while len(self.layers) > MAX_FACE_LAYERS:
            victim = min(self.layers, key=lambda l: (l.priority, l.started_at))
            self.layers.remove(victim)

    def tick(self, now: float | None = None) -> dict:
        """Проверить таймауты. Просроченные слои снимаются; пусто — нейтраль."""
        now = time.time() if now is None else now
        expired = [l for l in self.layers if l.expired(now)]
        if expired:
            self.layers = [l for l in self.layers if not l.expired(now)]
            if not self.layers:
                self.active_emotion = None
                self.last_event = "neutral_after_timeout"
                return {"neutral": True, "expired": len(expired), "layers": [], "event": self.last_event}
            self.last_event = "layer_expired"
        return {
            "neutral": not self.layers,
            "expired": len(expired),
            "layers": [l.to_dict(now) for l in self.layers],
            "event": self.last_event,
        }

    def return_to_neutral(self, now: float | None = None) -> dict:
        """Сбросить все слои и вернуть мимику к весам покоя."""
        now = time.time() if now is None else now
        plan = self.current_plan(now)
        self.layers.clear()
        self.active_emotion = None
        self.last_event = "neutral"
        return {
            "neutral": True,
            "at": now,
            "event": self.last_event,
            "was_active": bool(plan["layers"]),
            "morphs": plan["morphs"],
        }

    def current_plan(self, now: float | None = None) -> dict:
        """Текущие слои и итоговые веса: цель, вес покоя, дельта, итог."""
        now = time.time() if now is None else now
        merged: dict[str, dict] = {}
        for layer in sorted(self.layers, key=lambda l: (-l.priority, -l.started_at)):
            for morph, target in layer.morphs.items():
                if morph in merged:
                    continue  # морф уже задан слоем с более высоким приоритетом
                rest = float(self.rest.get(morph, 0.0))
                target = clamp_weight(target)
                delta = compute_delta(rest, target)
                merged[morph] = {
                    "morph": morph,
                    "rest": round(rest, 4),
                    "target": round(target, 4),
                    "delta": round(delta, 4),
                    "final": apply_delta(rest, target),
                    "fade": layer.fade,
                    "priority": layer.priority,
                    "layer": layer.name,
                    "emotion": layer.emotion,
                    "expires_in": max(0.0, round(layer.started_at + layer.timeout - now, 2)),
                }
        return {
            "neutral": not self.layers,
            "layers": [l.to_dict(now) for l in self.layers],
            "morphs": list(merged.values()),
            "active_count": len(self.layers),
            "max_layers": MAX_FACE_LAYERS,
            "weight": self.weight,
            "timeout": self.timeout,
            "rest": dict(self.rest),
            "event": self.last_event,
        }

    def trigger_from_plan(self, emotion: str, plan: dict, *, now: float | None = None) -> FaceLayer | None:
        """Взять готовый план эмоции (plan_emotion) и положить его слоем."""
        if plan.get("mode") != "face" or not plan.get("morph"):
            return None
        return self.trigger(
            emotion,
            {str(plan["morph"]): plan.get("target", self.weight)},
            now=now,
            fade=plan.get("fade", FADE_DEFAULT),
            priority=LAYER_PRIORITY,
            timeout=plan.get("timeout", self.timeout),
        )
