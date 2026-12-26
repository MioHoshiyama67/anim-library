"""Плагин Astra «Библиотека Animation» (anim-library).

Вкладка «Библиотека Animation» показывает готовые CC0-клипы, добавляет выбранные
состояния `as_lib_<id>` в набор персонажа (поверх Anim Studio, не меняя его
файлы), проверяет клипы и эмоции на текущей модели и принимает свои файлы
(.glb / .vrma / .fbx) в `packs/local/`.

Вне Astra пакет `astra_plugin_sdk` может отсутствовать — тогда main.py всё равно
импортируется (для проверок и тестов): декораторы и класс Plugin заменяются
минимальными заглушками, а запуск `python main.py` без SDK честно сообщает,
что плагин работает только внутри Astra.
"""

from __future__ import annotations

import atexit
import inspect
import json
import logging
import sys
import threading
from pathlib import Path
from typing import Any

# Пакет animlib лежит рядом с main.py; добавляем папку плагина в sys.path,
# чтобы импорт работал при любом способе запуска.
_PLUGIN_DIR = Path(__file__).resolve().parent
if str(_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_DIR))

from animlib import DISPLAY_NAME, PLUGIN_ID, VERSION  # noqa: E402
from animlib import emotion_fx  # noqa: E402
from animlib.app import AnimLibraryCore  # noqa: E402
from animlib.paths import Paths  # noqa: E402

try:  # настоящий SDK внутри Astra
    from astra_plugin_sdk import Plugin, tool, ui_call, ui_page  # type: ignore

    SDK_AVAILABLE = True
    SDK_IMPORT_ERROR = ""
except Exception as _sdk_exc:  # noqa: BLE001 — вне Astra SDK может не быть
    SDK_AVAILABLE = False
    SDK_IMPORT_ERROR = str(_sdk_exc)

    class _StubContribution:
        """Заглушка UiContribution для проверок без Astra."""

        def __init__(self, **kwargs: Any):
            self.__dict__.update(kwargs)

    class Plugin:  # type: ignore[no-redef]
        """Минимальная заглушка Plugin: регистрирует @ui_call и умеет их вызывать."""

        _astra_ui_contributions: list = []

        def __init__(self):
            self.host = None
            self._ui_calls: dict[str, Any] = {}
            for attr in dir(self):
                try:
                    method = getattr(self, attr)
                except Exception:  # noqa: BLE001
                    continue
                meta = getattr(method, "_astra_ui_call_meta", None)
                if isinstance(meta, dict):
                    self._ui_calls[meta["method"]] = method

        async def get_ui_contributions(self):
            return [_StubContribution(**item) for item in self._astra_ui_contributions]

        async def handle_ui_call(self, method: str, params_json: str = ""):
            handler = self._ui_calls.get(method)
            if handler is None:
                raise KeyError(f"нет UI-метода {method}")
            params = json.loads(params_json) if params_json else {}
            result = handler(**params) if isinstance(params, dict) else handler(params)
            if inspect.isawaitable(result):
                result = await result
            return result

        async def log_info(self, msg: str):
            print(f"[anim-library] {msg}", file=sys.stderr)

        def run(self):
            print(
                "Плагин «Библиотека Animation» работает только внутри Astra: "
                f"пакет astra_plugin_sdk не найден ({SDK_IMPORT_ERROR or 'нет модуля'}).",
                file=sys.stderr,
            )
            raise SystemExit(1)

    def ui_page(page_id: str, label: str, url: str, *, icon_svg: str = "", z_index: int = 0):  # type: ignore[no-redef]
        def decorate(cls):
            own = list(cls.__dict__.get("_astra_ui_contributions", []))
            own.insert(0, {
                "id": page_id, "slot": "page.custom", "label": label, "url": url,
                "icon_svg": icon_svg, "z_index": z_index, "pointer_events": True, "transparent": True,
            })
            cls._astra_ui_contributions = own
            return cls

        return decorate

    def ui_call(arg=None, *, method: str | None = None):  # type: ignore[no-redef]
        def decorate(fn):
            fn._astra_ui_call_meta = {"method": method or (arg if isinstance(arg, str) else fn.__name__)}
            return fn

        if callable(arg):
            return decorate(arg)
        return decorate

    def tool(description: str):  # type: ignore[no-redef]
        def decorate(fn):
            fn._astra_tool_meta = {"name": fn.__name__, "description": description}
            return fn

        return decorate


@ui_page("library", "Библиотека Animation", "index.html")
class AnimLibrary(Plugin):
    """Вкладка «Библиотека Animation» и её backend-методы для моста Astra."""

    def __init__(self, paths: Paths | None = None):
        super().__init__()
        self._logger = logging.getLogger("animlib.plugin")
        self.core = AnimLibraryCore(paths or Paths.discover(), log=logging.getLogger("animlib"))
        self._emotion_timer: threading.Timer | None = None
        self._exit_registered = False
        try:
            atexit.register(self._on_exit)
            self._exit_registered = True
        except Exception:  # noqa: BLE001
            self._exit_registered = False

    if SDK_AVAILABLE:

        async def handle_ui_call(self, method: str, params_json: str = ""):
            """Обёртка над SDK для ответов вкладке.

            SDK считает словарь с ключом ``error`` (и ``result_json``) готовым
            конвертом ответа и выбрасывает полезную нагрузку. Наши методы всегда
            возвращают ``{"ok": ..., "error": ...}``, поэтому такой словарь явно
            упаковываем в ``result_json`` — вкладка получает его целиком.
            """
            res = await super().handle_ui_call(method, params_json)
            if isinstance(res, dict) and ("error" in res or "result_json" in res):
                return {"result_json": json.dumps(res, ensure_ascii=False)}
            return res

    # ── жизненный цикл ──
    async def get_ui_contributions(self):
        items = await super().get_ui_contributions()
        for item in items:
            if getattr(item, "slot", None) == "page.custom":
                try:
                    item.transparent = True
                except Exception:  # noqa: BLE001
                    pass
        return items

    def _cancel_emotion_timer(self) -> None:
        timer = getattr(self, "_emotion_timer", None)
        if timer is not None:
            timer.cancel()
        self._emotion_timer = None

    def _schedule_emotion_cleanup(self, delay: float) -> None:
        """Фоновое снятие блока эмоции из файла после таймаута (без перезапуска движка).

        Сам аватар читает наборы только при старте, поэтому нейтральное лицо
        появится при следующем перезапуске аватара («Обновить модель» /
        «Применить»); файл же возвращается в исходный вид автоматически.
        """
        if emotion_fx.is_test_env():
            return
        self._cancel_emotion_timer()
        timer = threading.Timer(max(0.2, float(delay)), self.core.emotion_live_expire)
        timer.daemon = True
        self._emotion_timer = timer
        timer.start()

    async def on_shutdown(self):
        """Выключение/перезагрузка плагина: набор персонажа возвращается к исходному."""
        try:
            self._logger.info("anim-library: выключение плагина")
            self._cancel_emotion_timer()
            self.core.shutdown()
        except Exception:  # noqa: BLE001
            self._logger.exception("anim-library: ошибка при выключении")

    def _on_exit(self):
        try:
            self.core.shutdown()
        except Exception:  # noqa: BLE001
            pass

    # ── инструмент для Астры (только чтение, без сети и без вызовов модели) ──
    @tool(
        "Библиотека Animation: сколько клипов в библиотеке, какие пакеты и категории есть и какие "
        "состояния as_lib_* сейчас включены в набор персонажа. Только чтение локальных данных, без сети."
    )
    async def anim_library_status(self) -> dict:
        return self.core.stats()

    # ── вызовы из вкладки (astra.callBackend) ──
    @ui_call("anim_library_bootstrap")
    def ui_bootstrap(self, **_params: Any) -> dict:
        return self.core.get_bootstrap()

    @ui_call("anim_library_get")
    def ui_get_library(self, refresh: bool = False, **_params: Any) -> dict:
        return self.core.get_library(refresh=bool(refresh))

    @ui_call("anim_library_sync")
    def ui_sync(self, **_params: Any) -> dict:
        return self.core.sync_state()

    @ui_call("anim_library_toggle")
    def ui_toggle(self, uid: str = "", enabled: bool = False, **_params: Any) -> dict:
        return self.core.set_clip_enabled(str(uid), bool(enabled))

    @ui_call("anim_library_bindings")
    def ui_bindings(
        self,
        uid: str = "",
        when: dict | None = None,
        fade: Any = None,
        reset: bool = False,
        mode: str | None = None,
        **_params: Any,
    ) -> dict:
        return self.core.update_bindings(
            str(uid),
            when if isinstance(when, dict) else None,
            fade,
            bool(reset),
            mode if isinstance(mode, str) else None,
        )

    @ui_call("anim_library_preview")
    async def ui_preview(self, uid: str = "", loop: bool = True, **_params: Any) -> dict:
        return await self.core.preview_clip(str(uid), loop=bool(loop))

    @ui_call("anim_library_stop_preview")
    async def ui_stop_preview(self, **_params: Any) -> dict:
        return await self.core.stop_preview()

    @ui_call("anim_library_reload_model")
    async def ui_reload_model(self, **_params: Any) -> dict:
        return await self.core.reload_model()

    @ui_call("anim_library_playback")
    def ui_playback(self, **_params: Any) -> dict:
        return self.core.get_playback()

    @ui_call("anim_library_rate")
    def ui_rate(self, uid: str = "", verdict: str = "", **_params: Any) -> dict:
        return self.core.rate_clip(str(uid), str(verdict))

    @ui_call("anim_library_model")
    def ui_model(self, refresh: bool = False, **_params: Any) -> dict:
        return self.core.get_model_info(refresh=bool(refresh))

    @ui_call("anim_library_morph_binding")
    def ui_morph_binding(self, emotion: str = "", morph: str | None = None, **_params: Any) -> dict:
        return self.core.set_morph_binding(str(emotion), morph if isinstance(morph, str) else None)

    @ui_call("anim_library_emotion_settings")
    def ui_emotion_settings(self, weight: Any = None, timeout: Any = None, **_params: Any) -> dict:
        return self.core.set_emotion_settings(weight, timeout)

    @ui_call("anim_library_emotion_test")
    def ui_emotion_test(self, emotion: str = "", weight: Any = None, timeout: Any = None, **_params: Any) -> dict:
        res = self.core.test_emotion(str(emotion), weight, timeout)
        live = res.get("live") if isinstance(res, dict) else None
        if isinstance(live, dict) and live.get("applied"):
            # Блок эмоции записан в набор персонажа. Движок читает наборы только
            # при старте: лицо появится на аватаре после «Обновить модель» /
            # перезапуска. По таймауту блок снимается из файла фоновым таймером.
            self._schedule_emotion_cleanup(float(res.get("timeout") or 4.0) + 0.2)
        return res

    @ui_call("anim_library_emotion_tick")
    def ui_emotion_tick(self, **_params: Any) -> dict:
        return self.core.tick_emotion()

    @ui_call("anim_library_emotion_reset")
    def ui_emotion_reset(self, **_params: Any) -> dict:
        self._cancel_emotion_timer()
        return self.core.reset_emotion()

    @ui_call("anim_library_import_begin")
    def ui_import_begin(self, file_name: str = "", size: Any = 0, **_params: Any) -> dict:
        return self.core.import_begin(str(file_name), size)

    @ui_call("anim_library_import_chunk")
    def ui_import_chunk(self, upload_id: str = "", index: Any = 0, data_base64: str = "", **_params: Any) -> dict:
        return self.core.import_chunk(str(upload_id), index, data_base64)

    @ui_call("anim_library_import_finish")
    def ui_import_finish(self, upload_id: str = "", **_params: Any) -> dict:
        return self.core.import_finish(str(upload_id))

    @ui_call("anim_library_import_cancel")
    def ui_import_cancel(self, upload_id: str = "", **_params: Any) -> dict:
        return self.core.import_cancel(str(upload_id))

    @ui_call("anim_library_import_commit")
    def ui_import_commit(self, pack_name: str = "", items: list | None = None, **_params: Any) -> dict:
        return self.core.import_commit(str(pack_name), items if isinstance(items, list) else [])

    @ui_call("anim_library_export")
    def ui_export_selection(self, **_params: Any) -> dict:
        return self.core.export_selection()

    @ui_call("anim_library_import_selection")
    def ui_import_selection(self, payload: Any = None, replace: bool = True, **_params: Any) -> dict:
        return self.core.import_selection(payload, replace=bool(replace))


if __name__ == "__main__":
    AnimLibrary().run()
