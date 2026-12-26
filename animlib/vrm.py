"""Чтение выражений лица модели (VRM 1.0 и VRM 0.x) без внешних библиотек.

VRM 1.0: `extensions.VRMC_vrm.expressions.preset` — happy / angry / sad / relaxed /
surprised (плюс blink, взгляд, гласные) и `custom` — свои морфы.
VRM 0.x: `extensions.VRM.blendShapeMaster.blendShapeGroups` — presetName
joy / angry / sorrow / fun / surprised / blink … и группы с presetName = unknown
(свои названия, например «Surprised» или «Brows up»).

Модель не VRM (FBX/GLB без расширения VRM) или файл не читается — это не ошибка
плагина: `is_vrm=False`, причина в `error`, эмоции показываются позой и значком.
"""

from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_VRM_JSON = 64 * 1024 * 1024

# Каналы глаз и губ: их мимика эмоций не трогает никогда.
EYE_PRESETS = {
    "blink", "blinkleft", "blinkright", "blink_l", "blink_r",
    "lookup", "lookdown", "lookleft", "lookright",
}
PHONEME_PRESETS = {"a", "i", "u", "e", "o", "aa", "ih", "ou", "ee", "oh"}
NEUTRAL_PRESETS = {"neutral"}

VRM1_PRESETS = ("happy", "angry", "sad", "relaxed", "surprised")
VRM0_PRESETS = ("joy", "angry", "sorrow", "fun", "surprised")

EMOTIONS = ("happy", "angry", "sad", "relaxed", "surprised")
EMOTION_TITLES = {
    "happy": "Радость",
    "angry": "Злость",
    "sad": "Грусть",
    "relaxed": "Спокойствие",
    "surprised": "Удивление",
}
# Каталог эмоции → пресет VRM 1.0 / VRM 0.x (раздел 6 ТЗ).
VRM1_PRESET_FOR = {e: e for e in EMOTIONS}
VRM0_PRESET_FOR = {
    "happy": "joy",
    "angry": "angry",
    "sad": "sorrow",
    "relaxed": "fun",
    "surprised": "surprised",
}


def _looks_like_eye(text: str) -> bool:
    low = (text or "").lower()
    return "blink" in low or low.startswith("look") or "eye" in low or "gaze" in low


@dataclass
class Morph:
    name: str          # имя, по которому морф адресуется в модели
    preset: str = ""   # пресет (happy, joy, …) или "" для своих
    kind: str = "preset"  # preset | custom | phoneme | eye | neutral
    is_eye: bool = False
    is_phoneme: bool = False
    binds: int = 0

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "preset": self.preset,
            "kind": self.kind,
            "is_eye": self.is_eye,
            "is_phoneme": self.is_phoneme,
            "binds": self.binds,
            "usable": self.usable,
        }

    @property
    def usable(self) -> bool:
        """Годится ли морф для привязки эмоции (не глаз, не губы, не neutral)."""
        return not self.is_eye and not self.is_phoneme and self.kind != "neutral"


@dataclass
class ModelInfo:
    exists: bool = False
    is_vrm: bool = False
    vrm_version: str | None = None  # "1.0" | "0.x" | None
    morphs: list[Morph] = field(default_factory=list)
    error: str = ""
    model_path: str = ""
    file_size: int = 0

    @property
    def usable_morphs(self) -> list[Morph]:
        return [m for m in self.morphs if m.usable]

    @property
    def eye_morphs(self) -> list[Morph]:
        return [m for m in self.morphs if m.is_eye]

    def by_name(self, name: str) -> Morph | None:
        for m in self.morphs:
            if m.name == name:
                return m
        low = (name or "").lower()
        for m in self.morphs:
            if m.name.lower() == low:
                return m
        return None

    def find_preset(self, preset: str) -> Morph | None:
        low = (preset or "").lower()
        for m in self.morphs:
            if m.preset.lower() == low and m.usable:
                return m
        # VRM 0.x часто хранит surprised и др. как свою группу с именем пресета.
        for m in self.morphs:
            if m.preset.lower() == low and m.is_eye:
                return None
            if m.name.lower() == low and m.usable:
                return m
        return None

    def summary(self) -> dict:
        return {
            "exists": self.exists,
            "is_vrm": self.is_vrm,
            "vrm_version": self.vrm_version,
            "error": self.error,
            "model_path": self.model_path,
            "file_size": self.file_size,
            "morph_count": len(self.morphs),
            "usable_morphs": [m.to_dict() for m in self.usable_morphs],
            "eye_morphs": [m.name for m in self.eye_morphs],
        }


def _read_vrm_json(path: Path) -> dict:
    with open(path, "rb") as handle:
        header = handle.read(12)
        if len(header) < 12:
            raise ValueError("файл слишком короткий для GLB")
        magic, version, _total = struct.unpack("<4sII", header)
        if magic != b"glTF":
            raise ValueError("файл не GLB (нет сигнатуры glTF)")
        if version != 2:
            raise ValueError(f"неподдерживаемая версия GLB: {version}")
        chunk_header = handle.read(8)
        if len(chunk_header) < 8:
            raise ValueError("нет первого чанка GLB")
        chunk_len, chunk_type = struct.unpack("<I4s", chunk_header)
        if chunk_type != b"JSON":
            raise ValueError("первый чанк GLB — не JSON")
        if chunk_len > MAX_VRM_JSON:
            raise ValueError("JSON-чанк модели слишком большой")
        raw = handle.read(chunk_len)
        if len(raw) < chunk_len:
            raise ValueError("JSON-чанк модели обрезан")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("JSON-чанк модели — не объект")
    return data


def _parse_vrm1(vrmc: dict) -> list[Morph]:
    morphs: list[Morph] = []
    expressions = vrmc.get("expressions")
    if not isinstance(expressions, dict):
        return morphs
    presets = expressions.get("preset")
    if isinstance(presets, dict):
        for key, value in presets.items():
            name = str(key)
            low = name.lower()
            binds = 0
            if isinstance(value, dict):
                for field_name in ("morphTargetBinds", "materialColorBinds", "textureTransformBinds"):
                    items = value.get(field_name)
                    if isinstance(items, list):
                        binds += len(items)
            is_eye = low in EYE_PRESETS or _looks_like_eye(low)
            is_phoneme = low in PHONEME_PRESETS
            kind = "eye" if is_eye else ("phoneme" if is_phoneme else ("neutral" if low in NEUTRAL_PRESETS else "preset"))
            morphs.append(Morph(name=name, preset=name, kind=kind, is_eye=is_eye, is_phoneme=is_phoneme, binds=binds))
    custom = expressions.get("custom")
    if isinstance(custom, dict):
        for key, value in custom.items():
            name = str(key)
            binds = 0
            if isinstance(value, dict):
                for field_name in ("morphTargetBinds", "materialColorBinds", "textureTransformBinds"):
                    items = value.get(field_name)
                    if isinstance(items, list):
                        binds += len(items)
            is_eye = _looks_like_eye(name)
            morphs.append(Morph(name=name, preset="", kind="eye" if is_eye else "custom", is_eye=is_eye, binds=binds))
    return morphs


def _parse_vrm0(vrm: dict) -> list[Morph]:
    morphs: list[Morph] = []
    master = vrm.get("blendShapeMaster")
    groups = master.get("blendShapeGroups") if isinstance(master, dict) else None
    if not isinstance(groups, list):
        return morphs
    for group in groups:
        if not isinstance(group, dict):
            continue
        name = str(group.get("name") or "").strip()
        preset = str(group.get("presetName") or "").strip().lower()
        if preset == "unknown":
            preset = ""
        binds = len(group.get("binds") or []) if isinstance(group.get("binds"), list) else 0
        if not name:
            name = preset or "morph"
        is_eye = preset in EYE_PRESETS or _looks_like_eye(name)
        is_phoneme = preset in PHONEME_PRESETS
        if is_eye:
            kind = "eye"
        elif is_phoneme:
            kind = "phoneme"
        elif preset in NEUTRAL_PRESETS:
            kind = "neutral"
        elif preset:
            kind = "preset"
        else:
            kind = "custom"
        morphs.append(Morph(name=name, preset=preset, kind=kind, is_eye=is_eye, is_phoneme=is_phoneme, binds=binds))
    return morphs


def inspect_model(path: Path | str | None) -> ModelInfo:
    """Осмотреть файл модели: VRM 1.0, VRM 0.x или не VRM."""
    if not path:
        return ModelInfo(exists=False, error="Файл модели не найден")
    path = Path(path)
    info = ModelInfo(model_path=str(path))
    if not path.is_file():
        info.error = "Файл модели не найден"
        return info
    info.exists = True
    try:
        info.file_size = path.stat().st_size
    except OSError:
        info.file_size = 0
    if path.suffix.lower() != ".vrm":
        info.error = f"Модель не VRM (формат {path.suffix or 'без расширения'}) — выражений лица нет"
        return info
    try:
        gltf = _read_vrm_json(path)
    except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        info.error = f"Не удалось прочитать VRM: {exc}"
        return info

    extensions = gltf.get("extensions")
    if not isinstance(extensions, dict):
        extensions = {}
    vrmc = extensions.get("VRMC_vrm")
    vrm0 = extensions.get("VRM")
    if isinstance(vrmc, dict):
        info.is_vrm = True
        info.vrm_version = "1.0"
        info.morphs = _parse_vrm1(vrmc)
    elif isinstance(vrm0, dict):
        info.is_vrm = True
        info.vrm_version = "0.x"
        info.morphs = _parse_vrm0(vrm0)
    else:
        info.error = "Модель не VRM: GLB без расширения VRM (VRMC_vrm / VRM) — выражений лица нет"
        return info

    if not info.morphs:
        info.error = "В модели VRM не найдено ни одного выражения лица"
    return info


def model_signature(character_id: str, model_name: str, path: Path | str | None) -> str:
    """Короткая подпись модели для профиля: персонаж, файл, размер и хвост байтов."""
    if not path:
        return f"{character_id}:{model_name}:none"
    path = Path(path)
    try:
        stat = path.stat()
        digest = hashlib.sha1()
        with open(path, "rb") as handle:
            digest.update(handle.read(64 * 1024))
        return f"{character_id}:{Path(model_name).name}:{stat.st_size}:{digest.hexdigest()[:12]}"
    except OSError:
        return f"{character_id}:{Path(model_name).name}:missing"


def empty_model_dict() -> dict:
    return {
        "exists": False,
        "is_vrm": False,
        "vrm_version": None,
        "error": "Модель не выбрана",
        "model_path": "",
        "file_size": 0,
        "morph_count": 0,
        "usable_morphs": [],
        "eye_morphs": [],
    }


def coerce_model(raw: Any) -> ModelInfo:
    """Восстановить ModelInfo из словаря (для тестов и сериализации)."""
    info = ModelInfo()
    if not isinstance(raw, dict):
        return info
    info.exists = bool(raw.get("exists", False))
    info.is_vrm = bool(raw.get("is_vrm", False))
    info.vrm_version = raw.get("vrm_version") if isinstance(raw.get("vrm_version"), str) else None
    info.error = str(raw.get("error") or "")
    info.model_path = str(raw.get("model_path") or "")
    for item in raw.get("morphs") or []:
        if isinstance(item, dict) and item.get("name"):
            morph = Morph(
                name=str(item["name"]),
                preset=str(item.get("preset") or ""),
                kind=str(item.get("kind") or "preset"),
                is_eye=bool(item.get("is_eye", False)),
                is_phoneme=bool(item.get("is_phoneme", False)),
                binds=int(item.get("binds") or 0),
            )
            info.morphs.append(morph)
    return info
