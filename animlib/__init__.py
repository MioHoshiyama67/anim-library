"""Библиотека Animation (anim-library): логика плагина без привязки к Astra.

Пакет не обращается к сети и не вызывает языковых моделей: только чтение и запись
локальных файлов (пакеты библиотеки, набор персонажа Astra, профили по моделям).
"""

from __future__ import annotations

PLUGIN_ID = "anim-library"
DISPLAY_NAME = "Библиотека Animation"
AUTHOR = "Mio"
VERSION = "0.4.1"
__version__ = VERSION

__all__ = ["PLUGIN_ID", "DISPLAY_NAME", "AUTHOR", "VERSION", "__version__"]
