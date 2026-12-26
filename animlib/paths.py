"""Пути плагина и папки данных Astra.

`<папка данных плагина>` — папка самого плагина (там лежат `packs/` и `data/`).
Папка персонажей Astra по умолчанию: `%APPDATA%\\astra\\astra\\config\\companion\\pack`.
Оба пути можно переопределить переменными окружения (нужно для тестов):
`ASTRA_PLUGIN_DIR` и `ANIM_LIBRARY_PACK_ROOT`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PLUGIN_ID = "anim-library"


def default_plugin_dir() -> Path:
    """Папка плагина: `ASTRA_PLUGIN_DIR` от Astra или папка рядом с `main.py`."""
    env = os.environ.get("ASTRA_PLUGIN_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent


def default_pack_root(env: dict | None = None) -> Path:
    """Папка персонажей Astra (`.../config/companion/pack`)."""
    env = os.environ if env is None else env
    override = env.get("ANIM_LIBRARY_PACK_ROOT")
    if override:
        return Path(override)
    appdata = env.get("APPDATA")
    if appdata:
        return Path(appdata) / "astra" / "astra" / "config" / "companion" / "pack"
    return Path.home() / ".config" / "astra" / "astra" / "config" / "companion" / "pack"


@dataclass
class Paths:
    """Все пути, с которыми работает библиотека."""

    plugin_dir: Path
    pack_root: Path

    @classmethod
    def discover(cls) -> "Paths":
        return cls(plugin_dir=default_plugin_dir(), pack_root=default_pack_root())

    @property
    def data_dir(self) -> Path:
        return self.plugin_dir / "data"

    @property
    def packs_dir(self) -> Path:
        return self.plugin_dir / "packs"

    @property
    def local_packs_dir(self) -> Path:
        return self.packs_dir / "local"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"

    @property
    def profiles_file(self) -> Path:
        return self.data_dir / "profiles.json"

    @property
    def logs_dir(self) -> Path:
        # pack_root = <config>/companion/pack  →  <config>/logs
        return self.pack_root.parent.parent / "logs"

    @property
    def animpacks_dir(self) -> Path:
        return self.pack_root / "animpacks"

    @property
    def characters_dir(self) -> Path:
        return self.pack_root / "characters"

    @property
    def companion_toml(self) -> Path:
        return self.pack_root / "companion.toml"
