"""Проверки манифеста, требований, UI-контракта и отсутствия сети."""

from __future__ import annotations

import ast
import asyncio
import json
import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _util  # noqa: E402
import main  # noqa: E402
from animlib.paths import Paths  # noqa: E402

PLUGIN = _util.PLUGIN_DIR
VALID_PERMISSIONS = {
    "fire_trigger", "subscribe_events", "set_variable", "send_chat_message", "push_to_ui",
    "set_theme_contribution", "dom_access", "client", "read_ai_settings", "speak",
    "read_user_identity", "receive_attachments", "request_settings_change", "propose_commands",
}


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.toml_path = PLUGIN / "plugin.toml"
        self.data = tomllib.loads(self.toml_path.read_text(encoding="utf-8"))

    def test_plugin_section(self):
        plugin = self.data["plugin"]
        self.assertEqual(plugin["id"], "anim-library")
        self.assertEqual(plugin["name"], "Библиотека Animation")
        self.assertEqual(plugin["version"], "0.4.2")
        self.assertEqual(plugin["author"], "Mio")
        self.assertEqual(plugin["license"], "MIT")
        # Базовое описание карточки каталога — английское; русский текст живёт в locales/ru.json.
        self.assertIn("Библиотека Animation — A catalogue", plugin["description"])
        self.assertNotIn("Anim Studio", plugin["description"])
        self.assertNotIn("Каталог движений", plugin["description"])
        self.assertGreater(
            len(re.findall(r"[A-Za-z]", plugin["description"])),
            len(re.findall(r"[А-Яа-яЁё]", plugin["description"])),
        )
        self.assertEqual(plugin["icon"], "icon.png")
        self.assertTrue((PLUGIN / "icon.png").is_file())
        self.assertLessEqual((PLUGIN / "icon.png").stat().st_size, 8192)
        self.assertTrue((PLUGIN / "LICENSE").is_file())

    def test_store_card_locales(self):
        plugin = self.data["plugin"]
        en = json.loads((PLUGIN / "locales" / "en.json").read_text(encoding="utf-8"))
        ru = json.loads((PLUGIN / "locales" / "ru.json").read_text(encoding="utf-8"))
        self.assertEqual(en["listing.name"], plugin["name"])
        self.assertEqual(en["listing.description"], plugin["description"])
        self.assertEqual(ru["listing.name"], plugin["name"])
        # русская карточка: русский блок, затем английский в той же строке —
        # переводы строк реестр считает управляющими символами (E_METADATA_UNSAFE_TEXT)
        self.assertTrue(ru["listing.description"].startswith("Библиотека Animation — Каталог"))
        self.assertNotIn("\n", ru["listing.description"])
        self.assertIn("персонажа. Библиотека Animation — A catalogue", ru["listing.description"])

    def test_entry(self):
        entry = self.data["entry"]
        self.assertEqual(entry["command"], "python")
        self.assertEqual(entry["args"], ["-u", "main.py"])
        self.assertEqual(entry["runtimes"], ["python"])
        self.assertFalse(Path(entry["args"][-1]).is_absolute())
        self.assertTrue((PLUGIN / entry["args"][-1]).is_file())

    def test_capabilities(self):
        caps = self.data["capabilities"]
        self.assertIs(caps["tools"], True)
        self.assertIs(caps["ui_contributions"], True)
        self.assertEqual(set(caps), {"tools", "ui_contributions"})

    def test_permissions_are_empty_and_valid(self):
        perms = self.data.get("permissions", {})
        self.assertEqual(perms, {})  # ни одного хостового права не запрашиваем
        for key in perms:
            self.assertIn(key, VALID_PERMISSIONS)
            self.assertTrue(perms[key].get("reason"))

    def test_requirements(self):
        text = (PLUGIN / "requirements.txt").read_text(encoding="utf-8").strip()
        self.assertEqual(text, "astra-plugin-sdk>=0.6,<0.7")

    def test_readme_ru_describes_loading_and_permissions(self):
        readme = (PLUGIN / "README.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(readme.encode("utf-8")), 16 * 1024)
        self.assertIn("**Каталог**", readme)
        self.assertIn("Разрешения", readme)
        self.assertIn("anim-studio-plus", readme)
        self.assertIn("MIT", readme)
        self.assertIn("English", readme)
        self.assertNotIn("<script", readme)


class UiContractTests(unittest.TestCase):
    def setUp(self):
        self.html = (PLUGIN / "ui" / "index.html").read_text(encoding="utf-8")
        self.css = (PLUGIN / "ui" / "app.css").read_text(encoding="utf-8")
        self.js = (PLUGIN / "ui" / "app.js").read_text(encoding="utf-8")

    def test_index_loads_bridge_first_and_transparent(self):
        head = self.html.split("</head>")[0]
        bridge_pos = head.find('<script src="http://astra-plugin.localhost/bridge/astra-bridge.js"></script>')
        self.assertGreater(bridge_pos, 0)
        # мост подключён раньше остальных скриптов
        first_script = head.find("<script")
        self.assertIn("astra-bridge.js", head[first_script:first_script + 120])
        self.assertNotIn("color-scheme", self.html.replace("color-scheme: normal", "").replace("color-scheme: light dark", ""))
        self.assertNotIn("localStorage", self.js)
        self.assertNotIn("sessionStorage", self.js)
        self.assertIn("background: transparent", self.css)
        self.assertIn("var(--color-text", self.css)
        self.assertIn("color-scheme: normal", self.css)

    def test_no_external_resources_in_ui(self):
        for name, text in (("index.html", self.html), ("app.css", self.css), ("app.js", self.js)):
            urls = re.findall(r"https?://[^\s\"'<>)]+", text)
            for url in urls:
                self.assertEqual(url, "http://astra-plugin.localhost/bridge/astra-bridge.js", f"{name}: {url}")
            self.assertNotRegex(text, r"<link[^>]+href=\"https?://")
            self.assertNotRegex(text, r"<script[^>]+src=\"https?://(?!astra-plugin\.localhost)")

    def test_all_backend_methods_exist_in_plugin(self):
        called = set(re.findall(r'call\("(anim_library_[a-z_]+)"', self.js))
        js_generic = set(re.findall(r'"(anim_library_[a-z_]+)"', self.js))
        self.assertTrue(called)
        plugin = main.AnimLibrary(paths=Paths(plugin_dir=PLUGIN, pack_root=Path(tempfile.gettempdir()) / "anlib-none"))
        registered = set(plugin._ui_calls.keys())
        self.assertTrue(called <= registered, f"вызываются, но не зарегистрированы: {sorted(called - registered)}")
        self.assertTrue(js_generic <= registered, f"упомянуты, но не зарегистрированы: {sorted(js_generic - registered)}")
        # каждый зарегистрированный метод используется в интерфейсе
        self.assertTrue(registered <= js_generic, f"зарегистрированы, но не используются: {sorted(registered - js_generic)}")

    def test_three_screens_present(self):
        for text in ("Библиотека", "Проверить на модели", "Добавить свои", "Показано", "только подходящие моей модели", "только локальные"):
            self.assertIn(text, self.html + self.js)
        self.assertIn('accept=".glb,.vrma,.fbx"', self.html.replace("'", '"'))
        self.assertIn("window.astra", self.js)

    def test_preview_controls_present(self):
        for text in ("Зациклить показ", "рекомендуется", "Остановить показ", "Обновить модель", "Настройки клипа"):
            self.assertIn(text, self.html + self.js, text)
        self.assertIn('id="preview-loop"', self.html)
        self.assertIn('id="preview-stop"', self.html)
        self.assertIn('id="preview-reload"', self.html)

    def test_status_line_and_simple_bindings_present(self):
        for text in ("play-status", "Сейчас:", "Танцы под музыку", "Сама, от скуки", "Плавность (fade)", "Как часто меняется танец", "включено", "не запускается сама, только вручную", "играет: под музыку"):
            self.assertIn(text, self.html + self.js, text)
        self.assertIn('id="play-status"', self.html)
        self.assertIn('id="dance-window"', self.html)
        # старые непонятные надписи убраны из интерфейса
        for gone in ("Момент воспроизведения", "Метки каталога", "Когда играть"):
            self.assertNotIn(gone, self.html + self.js, gone)

    def test_no_worker_or_prompt_in_ui(self):
        self.assertNotIn("new Worker", self.js)
        self.assertNotIn("window.prompt", self.js)
        self.assertNotIn("window.confirm", self.js)
        self.assertNotIn("alert(", self.js)


class NoNetworkTests(unittest.TestCase):
    def test_python_sources_import_no_network_modules(self):
        forbidden = {"urllib", "urllib3", "requests", "http", "socket", "ssl", "aiohttp", "httpx", "websocket", "websockets", "ftplib", "smtplib", "xmlrpc"}
        files = [PLUGIN / "main.py"] + sorted((PLUGIN / "animlib").glob("*.py"))
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], forbidden, f"{path.name}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".")[0], forbidden, f"{path.name}: from {node.module}")

    def test_no_llm_host_calls(self):
        # Плагин не просит прав на вызовы модели/чата и не вызывает их.
        for path in [PLUGIN / "main.py"] + sorted((PLUGIN / "animlib").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for needle in ("send_chat_message", "ai_complete", "submit_user_message", "fire_trigger("):
                self.assertNotIn(needle, text, f"{path.name}: {needle}")

    def test_ui_js_has_no_fetch_or_xhr(self):
        js = (PLUGIN / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("fetch(", js)
        self.assertNotIn("XMLHttpRequest", js)
        self.assertNotIn("WebSocket", js)


if __name__ == "__main__":
    unittest.main()
