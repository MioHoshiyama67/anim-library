/* «Библиотека Animation» — логика вкладки Astra.
   Работает только через мост window.astra (callBackend / getData / setData).
   Никаких сетевых запросов, браузерных хранилищ, Worker и внешних ресурсов. */
(function () {
  "use strict";

  const UI_KEY = "anim-library:ui:v1";
  const $ = (id) => document.getElementById(id);
  // window.astra появляется из bridge/astra-bridge.js; читаем его в момент вызова,
  // чтобы не зависеть от порядка загрузки скриптов.
  function getBridge() { return window.astra; }

  const CATEGORY_META = {
    dances: { glyph: "💃", hue: 318 },
    idle: { glyph: "🧍", hue: 210 },
    sitting: { glyph: "🪑", hue: 28 },
    walking: { glyph: "🚶", hue: 160 },
    workout: { glyph: "🤸", hue: 95 },
    work: { glyph: "💼", hue: 36 },
    combat: { glyph: "⚔️", hue: 4 },
    sleep: { glyph: "😴", hue: 248 },
    greeting: { glyph: "👋", hue: 190 },
    emotions: { glyph: "😊", hue: 48 },
    spawn: { glyph: "✨", hue: 276 },
    other: { glyph: "🎞️", hue: 220 },
  };
  const PACK_SHORT = { "quaternius-ual": "Quaternius UAL", "vuena-blocky": "Vuena", "kaykit-adventurers": "KayKit" };
  const BINDING_OPTIONS = [
    ["auto", "Авто (по категории)"],
    ["bored", "Сама, от скуки"],
    ["music", "Под музыку (танцы)"],
    ["none", "Без привязки"],
  ];
  const EMOTION_ICONS = { happy: "🙂", angry: "😠", sad: "😢", relaxed: "😌", surprised: "😲" };
  const MUSIC_TITLES = { slow: "медленная", mid: "средняя", fast: "быстрая" };
  const MUSIC_BANDS = ["slow", "mid", "fast"];
  const MAX_UPLOAD_BYTES = 200 * 1024 * 1024;
  const ALLOWED_EXT = [".glb", ".vrma", ".fbx"];

  const S = {
    screen: "library",
    boot: null,
    lib: null,
    model: null,
    filters: { q: "", category: "all", onlyFit: false, onlyLocal: false },
    error: "",
    notice: "",
    busy: { toggle: false },
    preview: { uid: null, loop: true, busy: false, stopBusy: false, reloadBusy: false, active: null, status: "", statusKind: "", result: null },
    emotion: { selected: "happy", result: null, tick: null, timer: null, busy: false },
    bindings: { uid: null, editor: null },
    playback: null,
    importing: { uploads: [], packName: "Мои анимации", busy: false, result: null },
    selection: { result: null },
  };
  let saveTimer = null;
  let searchTimer = null;
  let syncTimer = null;
  let toastTimer = null;

  // ── DOM-помощник ──────────────────────────────────────────────────────────
  function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const [key, value] of Object.entries(attrs)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === "class") el.className = value;
        else if (key === "text") el.textContent = value;
        else if (key === "style") el.setAttribute("style", value);
        else if (key === "dataset") Object.assign(el.dataset, value);
        else if (key.startsWith("on") && typeof value === "function") el.addEventListener(key.slice(2), value);
        else if (value === true) el.setAttribute(key, "");
        else el.setAttribute(key, String(value));
      }
    }
    for (const child of children.flat(4)) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return el;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }
  function clone(value) { return JSON.parse(JSON.stringify(value)); }

  // ── Мост Astra ────────────────────────────────────────────────────────────
  function unwrap(value) {
    let v = value;
    for (let i = 0; i < 6; i++) {
      if (typeof v === "string") {
        try { v = JSON.parse(v); } catch (_e) { return v; }
      } else if (v && typeof v === "object" && typeof v.result_json === "string" && !("ok" in v)) {
        v = v.result_json;
      } else break;
    }
    return v;
  }
  function errorText(err) {
    if (!err) return "Неизвестная ошибка";
    if (typeof err === "string") return err;
    if (err.message) return String(err.message);
    if (err.error) return String(err.error);
    try { return JSON.stringify(err); } catch (_e) { return String(err); }
  }
  function bridgeReady() {
    const b = getBridge();
    return !!(b && typeof b.callBackend === "function");
  }
  async function call(method, params, timeoutMs) {
    if (!bridgeReady()) throw new Error("Мост Astra недоступен: откройте вкладку из окна Astra.");
    const b = getBridge();
    const limit = timeoutMs || 30000;
    let timer = null;
    const timeout = new Promise((_resolve, reject) => {
      timer = setTimeout(() => reject(new Error("Astra не ответила вовремя. Попробуйте ещё раз.")), limit);
    });
    try {
      const raw = await Promise.race([b.callBackend(method, params || {}), timeout]);
      const data = unwrap(raw);
      if (data && typeof data === "object" && data.error && data.ok === undefined) throw new Error(String(data.error));
      return data;
    } finally {
      clearTimeout(timer);
    }
  }

  // ── Мелкое состояние через astra.getData / setData (только строки) ──────
  function persistUi() {
    const b = getBridge();
    if (!b || typeof b.setData !== "function") return;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      try {
        const payload = JSON.stringify({ screen: S.screen, filters: S.filters, previewUid: S.preview.uid || "", previewLoop: !!S.preview.loop });
        Promise.resolve(b.setData(UI_KEY, payload)).catch(() => {});
      } catch (_e) { /* мост недоступен — не страшно */ }
    }, 180);
  }
  async function restoreUi() {
    const b = getBridge();
    if (!b || typeof b.getData !== "function") return;
    try {
      const saved = unwrap(await b.getData(UI_KEY));
      if (!saved || typeof saved !== "object") return;
      if (saved.filters && typeof saved.filters === "object") {
        if (typeof saved.filters.q === "string") S.filters.q = saved.filters.q.slice(0, 200);
        if (typeof saved.filters.category === "string") S.filters.category = saved.filters.category;
        S.filters.onlyFit = saved.filters.onlyFit === true;
        S.filters.onlyLocal = saved.filters.onlyLocal === true;
      }
      if (typeof saved.previewUid === "string" && saved.previewUid) S.preview.uid = saved.previewUid;
      if (saved.previewLoop === false) S.preview.loop = false;
      if (["library", "preview", "import"].includes(saved.screen)) S.screen = saved.screen;
    } catch (_e) { /* сохранённого состояния нет */ }
  }

  // ── Плашки и тост ─────────────────────────────────────────────────────────
  function renderBanners() {
    const box = clear($("banners"));
    if (S.error) {
      box.append(h("div", { class: "banner error", role: "alert" },
        h("span", { class: "grow", text: S.error }),
        h("button", { class: "close", type: "button", title: "Скрыть", "aria-label": "Скрыть ошибку", onclick: () => { S.error = ""; renderBanners(); } }, "✕")));
    }
    if (S.notice) {
      box.append(h("div", { class: "banner notice" },
        h("span", { class: "grow", text: S.notice }),
        h("button", { class: "close", type: "button", title: "Скрыть", "aria-label": "Скрыть уведомление", onclick: () => { S.notice = ""; renderBanners(); } }, "✕")));
    }
  }
  function setError(text) { S.error = text || ""; if (text) S.notice = ""; renderBanners(); }
  function setNotice(text) { S.notice = text || ""; if (text) S.error = ""; renderBanners(); }
  function toast(text) {
    const node = $("toast");
    node.textContent = text;
    node.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { node.hidden = true; }, 3200);
  }

  // ── Напарник: «Контроллер Animation» (anim-studio-plus) ───────────────────
  function renderCompanion(comp) {
    const box = $("companion-warn");
    if (!box) return;
    if (comp && !comp.ok) {
      box.hidden = false;
      box.textContent = comp.hint || "Не найден «Контроллер Animation» (anim-studio-plus). Установите и включите его в Мастерской Astra.";
    } else {
      box.hidden = true;
      box.textContent = "";
    }
  }

  // ── Статус набора в шапке ─────────────────────────────────────────────────
  function renderTarget(target) {
    const box = $("set-status");
    const text = $("set-status-text");
    if (!target) return;
    box.classList.remove("ok", "warn", "bad");
    if (target.kind === "none") {
      box.classList.add("bad");
      text.textContent = target.reason || "Набор персонажа не найден";
      box.title = target.reason || "";
      return;
    }
    const base = target.base || {};
    const baseNote = base.ok ? `состояния lib_* в своём наборе: ${(base.block_states || []).length}` : "встроенный набор персонажа";
    if (target.attached && target.present) {
      box.classList.add("ok");
      const count = (target.block_states || []).length;
      text.textContent = `Набор: Контроллер Animation · блок на месте (${count}) · ${baseNote}`;
      box.title = [target.path || "", base.path || base.reason || ""].filter(Boolean).join("\n");
    } else if (target.attached) {
      box.classList.add("warn");
      text.textContent = "Набор: Контроллер Animation · блок библиотеки не записан";
      box.title = target.path || "";
    } else {
      box.classList.add("warn");
      text.textContent = target.reason || "Персонаж не подключён к «Контроллеру Animation»";
      box.title = target.reason || "";
    }
  }

  // ── Постоянная строка статуса: что играет сейчас ─────────────────────────
  function timeText(epoch) {
    if (typeof epoch !== "number" || !isFinite(epoch)) return "—";
    try {
      return new Date(epoch * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch (_e) { return "—"; }
  }
  function renderPlayback(pb) {
    if (pb) S.playback = pb;
    const data = S.playback;
    const box = $("play-status");
    const text = $("play-status-text");
    if (!data || !data.ok) {
      box.className = "play-status";
      text.textContent = "Сейчас: " + ((data && data.error) || (data && data.log_error) || "нет данных журнала Astra");
      return;
    }
    const parts = [];
    let what = data.state_title || "нет данных";
    if (data.playing_enabled === true) what += " · включён";
    else if (data.playing_enabled === false) what += " · не включён";
    if (data.music_band) what += ` · музыка: ${MUSIC_TITLES[data.music_band] || data.music_band}`;
    if (data.at) what += ` · ${timeText(data.at)}`;
    parts.push(`Сейчас: ${what}`);
    if (data.preview_busy) parts.push("показ на модели: запускается…");
    else if (data.preview_active) {
      const p = data.preview_active;
      const clip = clipByUid(p.uid);
      parts.push(`показ на модели: идёт${clip ? ` — «${clip.title}»` : ` — ${p.state || ""}`}${p.loop ? " (по кругу)" : " (один раз)"}`);
    } else parts.push("показ на модели: нет");
    parts.push(`часть суток: ${data.period_title || data.period || "—"}`);
    parts.push(`движок аватара перезапущен: ${data.loaded_at ? timeText(data.loaded_at) : "нет данных"}`);
    if (data.pack) parts.push(`набор: ${data.pack} (${data.clips || 0})`);
    text.textContent = parts.join(" · ");
    box.title = [
      data.log_ok === false ? (data.log_error || "") : "",
      data.studio_error ? ("Состояние копии: " + data.studio_error) : "",
    ].filter(Boolean).join("\n");
    box.className = "play-status" + (data.state_kind === "dance" ? " dancing" : (data.preview_active ? " previewing" : ""));
  }
  async function refreshPlayback() {
    try { renderPlayback(await call("anim_library_playback")); } catch (_e) { /* тихий опрос статуса */ }
  }

  // ── Библиотека ────────────────────────────────────────────────────────────
  function clipByUid(uid) {
    if (!S.lib || !Array.isArray(S.lib.clips)) return null;
    return S.lib.clips.find((c) => c.uid === uid) || null;
  }
  function catMeta(id) { return CATEGORY_META[id] || CATEGORY_META.other; }
  function shortPack(clip) { return PACK_SHORT[clip.pack] || clip.pack_title || clip.pack; }
  function durationText(d) {
    if (typeof d !== "number") return "";
    return (d >= 10 ? d.toFixed(0) : d.toFixed(d % 1 === 0 ? 0 : 2).replace(/0$/, "")) + " с";
  }
  function plural(n, one, few, many) {
    const m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
    return many;
  }

  function visibleClips() {
    if (!S.lib) return [];
    const q = S.filters.q.trim().toLowerCase();
    const terms = q ? q.split(/\s+/).filter(Boolean) : [];
    return S.lib.clips.filter((c) => {
      if (S.filters.category !== "all" && c.category !== S.filters.category) return false;
      if (S.filters.onlyLocal && !c.local_only) return false;
      if (S.filters.onlyFit && c.verdict === "unfit") return false;
      if (!terms.length) return true;
      const hay = [c.title, c.title_en, c.id, c.state, c.category_title, c.pack_title, ...(c.tags || [])].join(" ").toLowerCase();
      return terms.every((t) => hay.includes(t));
    });
  }

  function renderChips() {
    const box = clear($("chips"));
    if (!S.lib) return;
    const cats = S.lib.categories || [];
    const total = S.lib.total || 0;
    const make = (id, title, count) => h("button", {
      class: "chip" + (count === 0 ? " zero" : ""),
      type: "button",
      "aria-pressed": String(S.filters.category === id),
      title: id === "all" ? "Все категории" : `${title} (${id})`,
      onclick: () => { S.filters.category = id; renderChips(); renderGrid(); persistUi(); },
    }, title, h("span", { class: "n", text: String(count) }));
    box.append(make("all", "Все", total));
    for (const c of cats) box.append(make(c.id, c.title, c.count));
  }

  function actualDuration(clip) {
    const d = clip.duration_effective !== undefined && clip.duration_effective !== null ? clip.duration_effective : clip.duration;
    return typeof d === "number" ? d : null;
  }
  function thumbEl(clip, extraClass) {
    const meta = catMeta(clip.category);
    const dur = actualDuration(clip);
    const speed = Number(clip.speed) || 1;
    return h("div", { class: "thumb" + (extraClass ? " " + extraClass : ""), style: `--hue:${meta.hue}` },
      h("span", { class: "glyph", "aria-hidden": "true", text: meta.glyph }),
      dur !== null ? h("span", { class: "dur", title: speed !== 1 ? `Скорость ×${speed.toFixed(2)} (из «Контроллера Animation»); как в клипе: ${durationText(clip.duration)}` : "Длительность клипа", text: durationText(dur) }) : null,
      h("span", { class: "pack", text: shortPack(clip), title: clip.pack_title }),
      clip.loop ? h("span", { class: "loop", title: "Зациклен", text: "↻ цикл" }) : null);
  }

  function cardEl(clip) {
    const tags = (clip.tags || []).slice(0, 4);
    const more = (clip.tags || []).length - tags.length;
    const meta = h("div", { class: "meta" },
      h("span", { class: "badge cat", text: clip.category_title }),
      clip.local_only
        ? h("span", { class: "badge local", title: "Локальный импорт: только на этом компьютере", text: "только локально" })
        : h("span", { class: "badge", title: `Лицензия: ${clip.license || "—"}`, text: clip.license || "CC0" }),
      clip.verdict === "fit" ? h("span", { class: "badge fit", title: "Проверено на этой модели: подходит", text: "подходит" }) : null,
      clip.verdict === "unfit" ? h("span", { class: "badge unfit", title: "Проверено на этой модели: не подходит", text: "не подходит" }) : null,
      (Number(clip.speed) || 1) !== 1
        ? h("span", { class: "badge", title: "Скорость и фактическая длительность из «Контроллера Animation»", text: `×${Number(clip.speed).toFixed(2)} · ${durationText(actualDuration(clip))}` })
        : null);
    return h("article", { class: "card" + (clip.enabled ? " enabled" : "") + (clip.verdict === "unfit" ? " unfit" : ""), dataset: { uid: clip.uid } },
      thumbEl(clip),
      h("div", { class: "card-body" },
        h("div", { class: "card-head" },
          h("h3", { class: "title", text: clip.title, title: clip.title }),
          h("span", { class: "title-en", text: clip.title_en || "", title: clip.title_en || "" }),
          h("button", { class: "btn ghost icon-btn btn-gear", type: "button", title: "Настройки клипа: плавность, темп танца, «сама от скуки»", "aria-label": `Настройки клипа ${clip.title}`, text: "⚙" })),
        meta,
        h("div", { class: "tags" },
          tags.map((t) => h("span", { class: "tag", text: t })),
          more > 0 ? h("span", { class: "more", text: `+${more}` }) : null),
        h("div", { class: "auto-line" + (clip.enabled ? "" : " manual"), title: "Что делает клип сам, без ручного запуска", text: clip.auto_text || "не запускается сама, только вручную" }),
        h("div", { class: "state-line", title: "Состояние в наборе персонажа", text: clip.state }),
        h("div", { class: "card-actions" },
          h("label", { class: "switch", title: clip.enabled ? "Убрать клип из набора" : "Добавить клип в набор «Контроллер Animation»" },
            h("input", { type: "checkbox", class: "toggle", checked: clip.enabled, "aria-label": `Включено: ${clip.title}` }),
            h("span", { class: "slider" }),
            h("span", { text: "включено" })),
          h("button", { class: "btn ghost btn-preview", type: "button", title: "Перейти к проверке клипа на текущей модели", text: "Проверить на модели" }))));
  }

  function renderGrid() {
    if (!S.lib) return;
    const grid = clear($("grid"));
    const list = visibleClips();
    const frag = document.createDocumentFragment();
    for (const clip of list) frag.append(cardEl(clip));
    grid.append(frag);
    $("grid-empty").hidden = list.length > 0;
    $("grid-empty-hint").textContent = S.filters.onlyFit
      ? "Сейчас скрыты клипы, помеченные «не подходит» для текущей модели. Снимите фильтр или оцените другие клипы на вкладке «Проверить на модели»."
      : "Попробуйте изменить фильтры или поиск.";
    updateCounts();
    const warnings = (S.lib.warnings || []).filter(Boolean);
    const warnBox = $("library-warnings");
    if (warnings.length) {
      warnBox.hidden = false;
      warnBox.textContent = "Замечания при чтении каталогов (битые записи пропущены):\n" + warnings.slice(-8).join("\n");
    } else {
      warnBox.hidden = true;
      warnBox.textContent = "";
    }
  }

  function updateCounts() {
    if (!S.lib) return;
    const shown = visibleClips().length;
    $("counter").textContent = `Показано ${shown} из ${S.lib.total}`;
    const enabled = S.lib.clips.filter((c) => c.enabled).length;
    $("brand-sub").textContent = `${S.lib.total} клипов · ${S.lib.packs.length} ${plural(S.lib.packs.length, "пакет", "пакета", "пакетов")} · ${S.lib.categories.length} ${plural(S.lib.categories.length, "категория", "категории", "категорий")} · включено ${enabled}`;
  }

  function replaceCard(clip) {
    if (!clip) return;
    const node = $("grid").querySelector(`.card[data-uid="${cssEscape(clip.uid)}"]`);
    if (node) node.replaceWith(cardEl(clip));
  }
  function cssEscape(text) {
    if (window.CSS && typeof window.CSS.escape === "function") return window.CSS.escape(text);
    return String(text).replace(/["\\]/g, "\\$&");
  }

  async function toggleClip(uid, want) {
    const clip = clipByUid(uid);
    if (!clip) return;
    if (S.busy.toggle) { replaceCard(clip); return; }
    S.busy.toggle = true;
    let res = null;
    try {
      res = await call("anim_library_toggle", { uid, enabled: want });
      if (res && res.ok) {
        clip.enabled = !!res.enabled;
        S.error = "";
        renderBanners();
        if (res.target) { renderTarget(res.target); if (S.boot) S.boot.target = res.target; }
        toast(clip.enabled ? `Клип ${clip.state} включён в набор` : `Клип ${clip.state} убран из набора`);
        if (res.target && res.target.attached === false && res.target.kind === "anim-studio-plus") {
          setNotice("Клип добавлен в общий набор «Контроллер Animation», но текущий персонаж к копии не подключён — отметьте его на вкладке «Контроллер Animation», чтобы анимация играла.");
        }
      } else {
        clip.enabled = !want;
        setError((res && res.error) || "Не удалось изменить набор персонажа.");
        if (res && res.target) { renderTarget(res.target); if (S.boot) S.boot.target = res.target; }
      }
    } catch (err) {
      clip.enabled = !want;
      setError(errorText(err));
    } finally {
      S.busy.toggle = false;
      replaceCard(clip);
      updateCounts();
      if (S.screen === "preview") { renderPreviewClip(); renderPreviewBinding(); }
      if (res && res.studio && S.lib) {
        S.lib.studio = res.studio;
        S.lib.dances_view = { dance_on: res.studio.dance_on !== false, reroll: res.studio.reroll || [20, 35], reroll_mode: res.studio.reroll_mode || "interval", dances: res.studio.dances || [], error: res.studio.error || null };
        renderDanceWindow();
      }
      refreshPlayback();
    }
  }

  function resetFilters() {
    S.filters = { q: "", category: "all", onlyFit: false, onlyLocal: false };
    $("search").value = "";
    $("only-fit").checked = false;
    $("only-local").checked = false;
    $("search-clear").hidden = true;
    renderChips();
    renderGrid();
    persistUi();
  }

  // ── Настройки клипа: плавность, темп танца/частота или «сама от скуки» ─────
  function draftFromClip(clip) {
    const when = clone(clip.when_effective || {});
    const dance = clip.dance || {};
    return {
      when,
      fade: Number(clip.fade_effective === undefined || clip.fade_effective === null ? 0.35 : clip.fade_effective),
      music: MUSIC_BANDS.filter((b) => (when.music || []).includes(b)),
      reroll: Array.isArray(dance.reroll_secs) ? dance.reroll_secs.slice(0, 2) : (Array.isArray(when.reroll_secs) ? when.reroll_secs.slice(0, 2) : [20, 35]),
    };
  }
  function autoSentence(when) {
    const parts = [];
    const bands = MUSIC_BANDS.filter((b) => (when.music || []).includes(b));
    if (bands.length) parts.push(`играет: под музыку (${bands.map((b) => MUSIC_TITLES[b]).join(", ")})`);
    if (when.on_bored) {
      const rate = Number(when.bored_rate || 0.15);
      parts.push(`играет: сама от скуки (частота ${Math.round(rate * 100)}%)`);
    }
    return parts.length ? parts.join(" · ") : "не запускается сама, только вручную";
  }

  function createBindingsEditor(scope) {
    const state = { clip: null, draft: null };
    const danceBox = h("div", { class: "tr-sub" });
    const boredBox = h("div", { class: "tr-sub" });
    const fadeInput = h("input", { type: "number", min: "0", max: "2", step: "0.05", class: "tr-fade", "aria-label": "Плавность (fade)" });
    const preview = h("div", { class: "b-preview tr-preview auto-line" });
    const hint = h("div", { class: "hint" });
    // Танец: темп и частота смены
    const tempoChecks = MUSIC_BANDS.map((band) => {
      const input = h("input", { type: "checkbox", class: "tr-music", value: band });
      input.addEventListener("change", () => {
        const on = Array.from(danceBox.querySelectorAll(".tr-music:checked")).map((el) => el.value);
        state.draft.music = MUSIC_BANDS.filter((b) => on.includes(b));
        refresh();
      });
      return h("label", { class: "b-check" }, input, h("span", { text: MUSIC_TITLES[band] }));
    });
    const rerollLo = h("input", { type: "number", min: "5", max: "600", step: "1", class: "tr-reroll-lo", "aria-label": "Как часто меняется танец: от, секунд" });
    const rerollHi = h("input", { type: "number", min: "6", max: "600", step: "1", class: "tr-reroll-hi", "aria-label": "Как часто меняется танец: до, секунд" });
    const onReroll = () => {
      if (!state.draft) return;
      let lo = Math.round(Number(rerollLo.value) || 20), hi = Math.round(Number(rerollHi.value) || 35);
      lo = Math.min(600, Math.max(5, lo)); hi = Math.min(600, Math.max(6, hi));
      if (hi <= lo) hi = Math.min(600, lo + 1);
      state.draft.reroll = [lo, hi];
      refresh();
    };
    rerollLo.addEventListener("input", onReroll);
    rerollHi.addEventListener("input", onReroll);
    danceBox.append(
      h("div", { class: "field" }, h("span", { text: "Под какой темп музыки играть" }), h("div", { class: "b-checks" }, tempoChecks)),
      h("div", { class: "field" }, h("span", { text: "Как часто меняется танец" }),
        h("div", { class: "row wrap" }, rerollLo, h("span", { class: "hint", text: "–" }), rerollHi, h("span", { class: "hint", text: "с (общая настройка для всех танцев в «Контроллере Animation»)" }))),
      h("div", { class: "hint", text: "Танец играет под выбранную музыку, когда клип включён (галочка «включено» на карточке). Список танцев, скорость и порядок смены — в «Контроллере Animation» → «Танцы под музыку»." }));
    // Остальные: сама от скуки
    const boredCheck = h("input", { type: "checkbox", class: "tr-bored" });
    const rate = h("input", { type: "range", min: "0.05", max: "1", step: "0.05", class: "tr-rate", "aria-label": "Частота «редко — часто»" });
    const rateOut = h("output", { class: "tr-rate-val" });
    const rangeRow = h("div", { class: "b-range-row" }, h("span", { class: "hint", text: "редко" }), rate, h("span", { class: "hint", text: "часто" }), rateOut);
    boredBox.append(
      h("label", { class: "b-check" }, boredCheck, h("span", { text: "Сама, от скуки" })),
      rangeRow,
      h("div", { class: "hint", text: "Играет иногда, когда она стоит без дела. Частота — насколько часто выбирать этот клип (5–100 %)." }));
    boredCheck.addEventListener("change", () => {
      if (!state.draft) return;
      state.draft.when.on_bored = boredCheck.checked;
      if (boredCheck.checked && !state.draft.when.bored_rate) state.draft.when.bored_rate = 0.15;
      refresh();
    });
    rate.addEventListener("input", () => {
      if (!state.draft) return;
      state.draft.when.bored_rate = Number(rate.value);
      refresh();
    });
    fadeInput.addEventListener("input", () => {
      if (!state.draft) return;
      const v = Number(fadeInput.value);
      if (Number.isFinite(v)) state.draft.fade = Math.min(2, Math.max(0, v));
      refresh();
    });
    const box = h("div", { class: "trigger-box" }, hint, danceBox, boredBox,
      h("label", { class: "field small" }, "Плавность (fade), с", fadeInput),
      preview);

    function refresh() {
      if (!state.draft) return;
      const clip = state.clip;
      const isDance = clip && clip.category === "dances";
      danceBox.hidden = !isDance;
      boredBox.hidden = isDance;
      hint.textContent = isDance
        ? "Танец: выберите темпы музыки и как часто он меняется."
        : "Простое действие: включите «сама от скуки», если клип должен играть без команды.";
      if (isDance) {
        const music = state.draft.music || [];
        danceBox.querySelectorAll(".tr-music").forEach((el) => { el.checked = music.includes(el.value); });
        rerollLo.value = String(state.draft.reroll[0]);
        rerollHi.value = String(state.draft.reroll[1]);
      } else {
        boredCheck.checked = !!state.draft.when.on_bored;
        rangeRow.hidden = !state.draft.when.on_bored;
        const rateVal = Number(state.draft.when.bored_rate || 0.15);
        rate.value = String(rateVal);
        rateOut.textContent = Math.round(rateVal * 100) + "%";
      }
      fadeInput.value = String(Number(state.draft.fade === undefined ? 0.35 : state.draft.fade));
      const w = {
        on_bored: !isDance && !!state.draft.when.on_bored,
        bored_rate: !isDance && state.draft.when.on_bored ? Number(state.draft.when.bored_rate || 0.15) : null,
        music: isDance ? state.draft.music : [],
      };
      preview.textContent = autoSentence(w);
      preview.classList.toggle("manual", !w.music.length && !w.on_bored);
    }

    return {
      el: box,
      setClip(clip) {
        state.clip = clip || null;
        if (!clip) { state.draft = null; clear(preview); hint.textContent = ""; return; }
        state.draft = draftFromClip(clip);
        refresh();
      },
      collect() {
        if (!state.clip || !state.draft) return null;
        const clip = state.clip;
        const isDance = clip.category === "dances";
        const when = clone(state.draft.when || {});
        if (isDance) {
          when.music = MUSIC_BANDS.filter((b) => (state.draft.music || []).includes(b));
          when.reroll_secs = state.draft.reroll.slice(0, 2);
          when.on_bored = !!state.draft.when.on_bored;
          when.bored_rate = when.on_bored ? Number(state.draft.when.bored_rate || 0.15) : null;
        } else {
          when.music = [];
          when.on_bored = !!state.draft.when.on_bored;
          when.bored_rate = when.on_bored ? Math.round(Number(state.draft.when.bored_rate || 0.15) * 100) / 100 : null;
        }
        return { uid: clip.uid, when, fade: Number(state.draft.fade) };
      },
      refresh() { refresh(); },
    };
  }

  // ── Сохранение настроек клипа ─────────────────────────────────────────────
  function applyBindingsResult(res, uid) {
    if (res && res.clip) {
      const idx = S.lib.clips.findIndex((c) => c.uid === uid);
      if (idx >= 0) S.lib.clips[idx] = res.clip;
    }
    if (res && res.studio && S.lib) {
      S.lib.studio = res.studio;
      S.lib.dances_view = {
        dance_on: res.studio.dance_on !== false,
        reroll: res.studio.reroll || [20, 35],
        reroll_mode: res.studio.reroll_mode || "interval",
        dances: res.studio.dances || [],
        error: res.studio.error || null,
      };
    }
    if (res && res.target) { renderTarget(res.target); if (S.boot) S.boot.target = res.target; }
    const clip = clipByUid(uid);
    if (clip) {
      replaceCard(clip);
      updateCounts();
      renderPreviewClip();
      renderDanceWindow();
    }
  }

  async function applySavedBinding() {
    // Изменения набора и настроек копии движок читает при старте — перезапускаем
    // аватар, чтобы настройка сразу вступила в силу. Небольшая пауза: копия
    // «Контроллер Animation» за это время пересобирает набор из studio.json.
    if (S.preview.busy || S.preview.stopBusy || S.preview.reloadBusy) return;
    S.preview.reloadBusy = true;
    renderPreviewClip();
    try {
      await new Promise((r) => setTimeout(r, 1300));
      const res = await call("anim_library_reload_model", {}, 90000);
      S.preview.reloadBusy = false;
      if (res && res.ok) {
        S.preview.active = res.preview_active || S.preview.active || null;
        setNotice((S.notice ? S.notice + " " : "") + "Аватар перезапущен — настройка применена.");
      } else if (res && res.error) {
        setError(res.error);
      }
      if (res && res.target) { renderTarget(res.target); if (S.boot) S.boot.target = res.target; }
      if (res && res.playback) renderPlayback(res.playback);
    } catch (err) {
      S.preview.reloadBusy = false;
      setError(errorText(err));
    } finally {
      renderPreviewClip();
    }
  }

  function renderPreviewBinding() {
    const box = clear($("preview-binding"));
    const clip = clipByUid(S.preview.uid);
    if (!clip) { box.append(h("div", { class: "hint", text: "Выберите клип в списке выше." })); return; }
    box.append(h("div", { class: "auto-line" + (clip.enabled ? "" : " manual"), text: clip.auto_text || "не запускается сама, только вручную" }));
    box.append(h("div", { class: "hint", text: `Плавность (fade): ${Number(clip.fade_effective === undefined ? clip.fade : clip.fade_effective).toFixed(2)} с` }));
    if (clip.category === "dances") {
      const tempo = (clip.dance && clip.dance.tempo) || [];
      const rr = (clip.dance && clip.dance.reroll_secs) || [20, 35];
      box.append(h("div", { class: "hint", text: `Темп: ${tempo.length ? tempo.map((b) => MUSIC_TITLES[b]).join(", ") : "не выбран"} · смена каждые ${rr[0]}–${rr[1]} с` }));
    }
  }

  function renderDanceWindow() {
    const box = clear($("dance-window"));
    if (!S.lib) { box.hidden = true; return; }
    const view = S.lib.dances_view || {};
    const dances = view.dances || [];
    const studio = S.lib.studio || {};
    box.hidden = false;
    const head = h("div", { class: "dance-window-head" },
      h("b", { text: "Танцы под музыку" }),
      h("span", { class: "pill " + (view.dance_on === false ? "" : "good"), text: view.dance_on === false ? "выключены" : "включены" }),
      h("span", { class: "hint", text: `как часто меняются: каждые ${(view.reroll || [20, 35])[0]}–${(view.reroll || [20, 35])[1]} с` }),
      h("span", { class: "hint", text: studio.exists === false ? "· настройки копии ещё не созданы" : "· менять: Контроллер Animation → Танцы под музыку" }));
    const chosen = dances.filter((d) => (d.music || []).length);
    const list = h("div", { class: "dance-window-list" });
    if (!chosen.length) {
      list.append(h("div", { class: "hint", text: "В «Контроллер Animation» пока не выбрано ни одного танца под музыку. Включите клип-танец здесь и отметьте темп в окне «Танцы под музыку» копии." }));
    } else {
      for (const d of chosen) {
        list.append(h("div", { class: "dance-window-row" + (d.enabled ? "" : " off") },
          h("span", { class: "auto-line", text: `«${d.title}» — под музыку: ${(d.music || []).map((b) => MUSIC_TITLES[b] || b).join(", ")}` }),
          d.speed && Math.abs(d.speed - 1) > 0.001 ? h("span", { class: "hint", text: `скорость ×${Number(d.speed).toFixed(2)}` }) : null,
          d.enabled === false ? h("span", { class: "hint", text: "клип не включён" }) : null));
      }
    }
    box.append(head, list);
  }

  // ── Окно настроек клипа (шестерёнка на карточке) ─────────────────────────
  function openBindings(uid) {
    const clip = clipByUid(uid);
    if (!clip) return;
    S.bindings.uid = uid;
    const body = clear($("bindings-body"));
    $("bindings-title").textContent = `Настройки клипа · ${clip.title}`;
    $("bindings-state").textContent = `${clip.state}${clip.enabled ? " · включён" : " · не включён (галочка «включено» на карточке)"}${clip.has_override ? " · изменены вручную" : " · из каталога"}`;
    const editor = createBindingsEditor("modal");
    editor.setClip(clip);
    S.bindings.editor = editor;
    const isDance = clip.category === "dances";
    body.append(
      editor.el,
      h("div", { class: "hint", text: isDance
        ? "Темп и частота смены сохраняются в «Контроллере Animation» (studio.json копии). Остальные привязки — в окнах копии: «Мышь и сон», «Время суток», «Прогулки», «Работа»."
        : "«Прогулки», «Работа», «Приветствие» и «Появление» настраиваются в окнах «Контроллер Animation». Здесь — только «сама от скуки» и плавность." }),
      h("div", { class: "hint", text: "После сохранения библиотека перезапустит аватар, чтобы настройка сразу вступила в силу (движок читает наборы и настройки при старте)." }));
    $("bindings-overlay").hidden = false;
    $("bindings-close").focus();
  }
  function closeBindings() {
    S.bindings.uid = null;
    S.bindings.editor = null;
    $("bindings-overlay").hidden = true;
  }
  async function saveBindings(reset) {
    const uid = S.bindings.uid;
    const editor = S.bindings.editor;
    if (!uid) return;
    const saveBtn = $("bindings-save");
    const resetBtn = $("bindings-reset");
    saveBtn.disabled = true; resetBtn.disabled = true;
    try {
      let params;
      if (reset) params = { uid, reset: true };
      else {
        const payload = editor && editor.collect ? editor.collect() : null;
        if (!payload) { setError("Не удалось собрать настройки клипа — закройте окно и откройте заново."); return; }
        params = { uid, when: payload.when, fade: payload.fade };
      }
      const res = await call("anim_library_bindings", params);
      if (res && res.ok) {
        applyBindingsResult(res, uid);
        closeBindings();
        const clip = clipByUid(uid);
        const suffix = clip && !clip.enabled ? " Клип не включён — поставьте галочку «включено» на карточке." : "";
        setNotice(reset ? "Настройки возвращены к каталогу." + suffix : `Сохранено: ${clip ? clip.auto_text : ""}.${suffix}`);
        await applySavedBinding();
      } else {
        setError((res && res.error) || "Не удалось сохранить настройки клипа.");
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      saveBtn.disabled = false; resetBtn.disabled = false;
    }
  }

  // ── Загрузка данных ───────────────────────────────────────────────────────
  async function reloadLibrary(refresh) {
    const lib = await call("anim_library_get", { refresh: !!refresh });
    if (!lib || !lib.ok) throw new Error((lib && lib.error) || "Не удалось загрузить библиотеку.");
    S.lib = lib;
    if (lib.companion) { renderCompanion(lib.companion); if (S.boot) S.boot.companion = lib.companion; }
    if (lib.target) { renderTarget(lib.target); if (S.boot) S.boot.target = lib.target; }
    if (S.boot) S.boot.preview_active = lib.preview_active || null;
    S.preview.active = lib.preview_active || null;
    if (S.filters.category !== "all" && !(lib.categories || []).some((c) => c.id === S.filters.category)) S.filters.category = "all";
    renderChips();
    renderGrid();
    renderPreviewSelect();
    renderPreviewClip();
    renderPreviewBinding();
    renderDanceWindow();
    renderPeriodNote();
  }
  function renderPeriodNote() {
    const period = (S.lib && S.lib.period) || (S.boot && S.boot.period) || "";
    const title = (S.boot && S.boot.period_title) || "";
    $("period-note").textContent = period ? `Сейчас: ${title} (${period})` : "";
  }

  // ── Экран «Проверить на модели» ───────────────────────────────────────────
  async function loadModel(refresh) {
    const model = await call("anim_library_model", { refresh: !!refresh });
    if (!model || !model.ok) throw new Error((model && model.error) || "Не удалось прочитать модель.");
    S.model = model;
    renderModel();
    renderEmotionButtons();
    renderMorphBindings();
    syncEmotionControls();
  }
  function renderModel() {
    const box = clear($("model-info"));
    if (!S.model) { box.textContent = "Загрузка…"; return; }
    const model = S.model.model;
    const kv = (k, v, mono) => h("span", { class: "kv" }, h("span", { class: "k", text: k }), h("span", { class: "v" + (mono ? " mono" : ""), text: v }));
    box.append(
      kv("Персонаж", model.character_name || model.character_id || "—"),
      kv("Модель", model.model_file || "—", true),
      kv("Тип", model.is_vrm ? `VRM ${model.vrm_version === "1.0" ? "1.0" : "0.x"}` : "не VRM"),
      kv("Морфов лица", model.is_vrm ? `${(model.usable_morphs || []).length} (глаза: ${(model.eye_morphs || []).length})` : "—"));
    if (!model.is_vrm) {
      box.append(h("div", { class: "model-note bad", text: `${model.error || "Модель не VRM"}. Эмоции будут показаны позой и значком.` }));
    } else if (!(model.usable_morphs || []).length) {
      box.append(h("div", { class: "model-note bad", text: "У модели нет доступных морфов лица — эмоции будут показаны позой и значком." }));
    } else {
      const eye = (model.eye_morphs || []).join(", ");
      box.append(h("div", { class: "model-note", text: `Морфы для эмоций: ${(model.usable_morphs || []).map((m) => m.name).slice(0, 10).join(", ")}${(model.usable_morphs || []).length > 10 ? "…" : ""}${eye ? ` · каналы глаз не трогаем: ${eye}` : ""}` }));
    }
  }

  function renderPreviewSelect() {
    const select = $("preview-clip");
    const previous = S.preview.uid || select.value;
    clear(select);
    if (!S.lib) return;
    const byCat = new Map();
    for (const clip of S.lib.clips) {
      if (!byCat.has(clip.category)) byCat.set(clip.category, []);
      byCat.get(clip.category).push(clip);
    }
    for (const cat of S.lib.categories) {
      const list = byCat.get(cat.id) || [];
      if (!list.length) continue;
      const group = h("optgroup", { label: `${cat.title} (${list.length})` });
      for (const clip of list) group.append(h("option", { value: clip.uid, text: `${clip.title} — ${clip.title_en || clip.id}` }));
      select.append(group);
    }
    if (previous && clipByUid(previous)) select.value = previous;
    else if (S.lib.clips.length) select.value = S.lib.clips[0].uid;
    if (!clipByUid(S.preview.uid)) S.preview.uid = select.value || null;
  }

  function renderPreviewClip() {
    const box = clear($("preview-clip-card"));
    const clip = clipByUid(S.preview.uid);
    const playBtn = $("preview-play");
    const stopBtn = $("preview-stop");
    const reloadBtn = $("preview-reload");
    const fitBtn = $("rate-fit");
    const unfitBtn = $("rate-unfit");
    const loopInput = $("preview-loop");
    const active = S.preview.active;
    const busy = S.preview.busy || S.preview.stopBusy || S.preview.reloadBusy;
    loopInput.checked = !!S.preview.loop;
    loopInput.disabled = busy;
    if (!clip) {
      box.append(h("div", { class: "hint", text: "Выберите клип в списке выше." }));
      playBtn.disabled = true; stopBtn.disabled = true; fitBtn.disabled = true; unfitBtn.disabled = true;
      reloadBtn.disabled = busy;
      return;
    }
    const info = h("div", { class: "info" },
      h("div", { class: "name", text: clip.title }),
      h("div", { class: "sub", text: `${clip.category_title} · ${clip.pack_title}${clip.title_en ? " · " + clip.title_en : ""}` }),
      h("div", { class: "state-line", text: clip.state }),
      h("div", { class: "meta" },
        clip.verdict === "fit" ? h("span", { class: "badge fit", text: "подходит" }) : null,
        clip.verdict === "unfit" ? h("span", { class: "badge unfit", text: "не подходит" }) : null,
        clip.enabled ? h("span", { class: "badge", text: "включён в набор" }) : null),
      h("div", { class: "auto-line" + (clip.enabled ? "" : " manual"), text: clip.auto_text || "не запускается сама, только вручную" }));
    box.append(thumbEl(clip), info);
    const isActive = !!(active && active.uid === clip.uid);
    playBtn.disabled = busy || !clip.available;
    stopBtn.disabled = !active || busy;
    reloadBtn.disabled = busy;
    fitBtn.disabled = busy;
    unfitBtn.disabled = busy;
    fitBtn.classList.toggle("active", clip.verdict === "fit");
    unfitBtn.classList.toggle("active", clip.verdict === "unfit");
    playBtn.textContent = S.preview.busy ? "Показываю…" : (isActive ? "Показать снова" : "Показать на модели");
    stopBtn.textContent = S.preview.stopBusy ? "Останавливаю…" : "Остановить показ";
    reloadBtn.textContent = S.preview.reloadBusy ? "Обновляю…" : "Обновить модель";
  }

  function setPreviewStatus(text, kind) {
    S.preview.status = text || "";
    S.preview.statusKind = kind || "";
    const node = $("preview-status");
    node.className = "status-line" + (kind ? " " + kind : "");
    node.textContent = S.preview.status;
  }

  function openPreviewFor(uid) {
    S.preview.uid = uid;
    S.preview.result = null;
    S.preview.status = "";
    S.preview.statusKind = "";
    switchScreen("preview");
    const select = $("preview-clip");
    if (clipByUid(uid)) select.value = uid;
    setPreviewStatus("", "");
    $("preview-log").hidden = true;
    renderPreviewClip();
    renderPreviewBinding();
    persistUi();
    if (!S.model) loadModel(false).catch((err) => setError(errorText(err)));
  }

  async function playPreview() {
    const clip = clipByUid(S.preview.uid);
    if (!clip || S.preview.busy || S.preview.stopBusy || S.preview.reloadBusy) return;
    const loop = !!$("preview-loop").checked;
    S.preview.loop = loop;
    persistUi();
    S.preview.busy = true;
    S.preview.result = null;
    $("preview-log").hidden = true;
    renderPreviewClip();
    setPreviewStatus(
      loop
        ? `Перезапускаю аватар и показываю «${clip.title}» по кругу… это может занять до 40 секунд.`
        : `Перезапускаю аватар и показываю «${clip.title}» один раз… это может занять до 40 секунд.`,
      "busy");
    try {
      const res = await call("anim_library_preview", { uid: clip.uid, loop }, 90000);
      S.preview.busy = false;
      if (res && res.ok) {
        S.preview.result = res;
        S.preview.active = res.preview_active || { uid: clip.uid, state: res.state, loop };
        let text = res.message || "Клип показан на модели.";
        text += `\nСостояние: ${res.state} · набор «${res.pack || "?"}»${res.clips_loaded ? ` · клипов: ${res.clips_loaded}` : ""}`;
        if (res.problems && res.problems.length) text += `\nЗамечания загрузки (${res.problems.length}):\n` + res.problems.join("\n");
        if (res.note) text += `\n${res.note}`;
        setPreviewStatus(text, "ok");
      } else {
        S.preview.active = res && res.recovery ? null : S.preview.active;
        let errMessage = (res && res.error) || "Не удалось показать клип на модели.";
        if (res && res.problems && res.problems.length) errMessage += "\n" + res.problems.slice(0, 3).join("\n");
        setPreviewStatus(errMessage, "err");
        const details = [];
        if (res && res.problems && res.problems.length) details.push("Замечания загрузки:\n" + res.problems.join("\n"));
        if (res && res.recovery) details.push("Возврат в обычную стойку: " + (res.recovery.recovered ? "выполнен" : ("не выполнен" + (res.recovery.error ? " — " + res.recovery.error : ""))));
        if (res && res.log_tail) details.push("Хвост журнала:\n" + res.log_tail);
        if (details.length) { $("preview-log-text").textContent = details.join("\n\n"); $("preview-log").hidden = false; }
      }
      if (res && res.target) { renderTarget(res.target); if (S.boot) S.boot.target = res.target; }
    } catch (err) {
      S.preview.busy = false;
      setPreviewStatus(errorText(err), "err");
    } finally {
      renderPreviewClip();
      refreshPlayback();
    }
  }

  async function stopPreview() {
    if (S.preview.stopBusy || S.preview.busy) return;
    S.preview.stopBusy = true;
    renderPreviewClip();
    setPreviewStatus("Останавливаю показ и возвращаю аватар в обычную стойку ожидания…", "busy");
    $("preview-log").hidden = true;
    try {
      const res = await call("anim_library_stop_preview", {}, 70000);
      S.preview.stopBusy = false;
      if (res && res.ok) {
        S.preview.active = null;
        S.preview.result = null;
        setPreviewStatus(res.message || "Показ остановлен.", "ok");
        if (res.target) { renderTarget(res.target); if (S.boot) S.boot.target = res.target; }
        if (res.problems && res.problems.length) { $("preview-log-text").textContent = "Замечания загрузки:\n" + res.problems.join("\n"); $("preview-log").hidden = false; }
      } else {
        setPreviewStatus((res && res.error) || "Не удалось остановить показ.", "err");
        if (res && res.log_tail) { $("preview-log-text").textContent = "Хвост журнала:\n" + res.log_tail; $("preview-log").hidden = false; }
      }
    } catch (err) {
      S.preview.stopBusy = false;
      setPreviewStatus(errorText(err), "err");
    } finally {
      renderPreviewClip();
      refreshPlayback();
    }
  }

  async function reloadModel() {
    if (S.preview.reloadBusy || S.preview.busy || S.preview.stopBusy) return;
    S.preview.reloadBusy = true;
    renderPreviewClip();
    setPreviewStatus("Сбрасываю аватар и загружаю модель заново… это может занять до 40 секунд.", "busy");
    $("preview-log").hidden = true;
    try {
      const res = await call("anim_library_reload_model", {}, 90000);
      S.preview.reloadBusy = false;
      if (res && res.ok) {
        S.preview.active = res.preview_active || null;
        setPreviewStatus(res.message || "Модель перезагружена.", "ok");
        if (res.problems && res.problems.length) { $("preview-log-text").textContent = "Замечания загрузки:\n" + res.problems.join("\n"); $("preview-log").hidden = false; }
        loadModel(false).catch(() => {});
      } else {
        S.preview.active = res && res.preview_active ? res.preview_active : null;
        let msg = (res && res.error) || "Не удалось обновить модель.";
        if (res && res.problems && res.problems.length) msg += "\n" + res.problems.slice(0, 3).join("\n");
        setPreviewStatus(msg, "err");
        const details = [];
        if (res && res.problems && res.problems.length) details.push("Замечания загрузки:\n" + res.problems.join("\n"));
        if (res && res.log_tail) details.push("Хвост журнала:\n" + res.log_tail);
        if (details.length) { $("preview-log-text").textContent = details.join("\n\n"); $("preview-log").hidden = false; }
      }
      if (res && res.target) { renderTarget(res.target); if (S.boot) S.boot.target = res.target; }
    } catch (err) {
      S.preview.reloadBusy = false;
      setPreviewStatus(errorText(err), "err");
    } finally {
      renderPreviewClip();
      refreshPlayback();
    }
  }

  async function ratePreview(verdict) {
    const clip = clipByUid(S.preview.uid);
    if (!clip || S.preview.busy || S.preview.stopBusy || S.preview.reloadBusy) return;
    const target = clip.verdict === verdict ? "clear" : verdict;
    try {
      const res = await call("anim_library_rate", { uid: clip.uid, verdict: target });
      if (res && res.ok) {
        clip.verdict = res.verdict || "";
        renderPreviewClip();
        renderGrid();
        toast(clip.verdict === "fit" ? "Сохранено: подходит для этой модели" : clip.verdict === "unfit" ? "Сохранено: не подходит (фильтр скроет клип)" : "Оценка снята");
      } else {
        setError((res && res.error) || "Не удалось сохранить оценку.");
      }
    } catch (err) { setError(errorText(err)); }
  }

  // ── Эмоции ────────────────────────────────────────────────────────────────
  function selectedEmotion() { return S.emotion.selected; }
  function emotionEntry(id) {
    if (!S.model || !Array.isArray(S.model.emotions)) return null;
    return S.model.emotions.find((e) => e.id === id) || null;
  }
  function renderEmotionButtons() {
    const box = clear($("emotion-buttons"));
    if (!S.model) return;
    for (const e of S.model.emotions || []) {
      box.append(h("button", {
        class: "emotion-btn", type: "button", "aria-pressed": String(S.emotion.selected === e.id),
        title: e.morph ? `Морф модели: ${e.morph}` : (e.reason || "морф лица не найден — поза и значок"),
        onclick: () => { S.emotion.selected = e.id; renderEmotionButtons(); testEmotion(); },
      },
        h("span", { class: "em", "aria-hidden": "true", text: EMOTION_ICONS[e.id] || "🙂" }),
        h("span", { text: e.title }),
        e.morph ? null : h("span", { class: "miss", text: "без лица" })));
    }
  }
  function syncEmotionControls() {
    if (!S.model) return;
    const profile = S.model.profile || {};
    const limits = S.model.limits || {};
    const weight = typeof profile.weight === "number" ? profile.weight : 0.6;
    const timeout = typeof profile.timeout === "number" ? profile.timeout : 4;
    $("emotion-weight").value = String(weight);
    $("emotion-weight-val").textContent = weight.toFixed(2);
    $("emotion-weight").min = String(limits.weight_min || 0.4);
    $("emotion-weight").max = String(limits.weight_max || 0.8);
    $("emotion-timeout").min = String(limits.timeout_min || 1);
    $("emotion-timeout").max = String(limits.timeout_max || 30);
    $("emotion-timeout").value = String(timeout);
  }
  async function saveEmotionSettings() {
    const weight = Number($("emotion-weight").value);
    const timeout = Number($("emotion-timeout").value);
    $("emotion-weight-val").textContent = weight.toFixed(2);
    try {
      const res = await call("anim_library_emotion_settings", { weight, timeout });
      if (res && res.ok) {
        if (S.model) S.model.profile = Object.assign({}, S.model.profile, res.profile || {});
        if (res.weight !== undefined) $("emotion-weight-val").textContent = Number(res.weight).toFixed(2);
      } else setError((res && res.error) || "Не удалось сохранить настройки мимики.");
    } catch (err) { setError(errorText(err)); }
  }

  function stopEmotionTimer() {
    if (S.emotion.timer) { clearInterval(S.emotion.timer); S.emotion.timer = null; }
  }
  function startEmotionTimer() {
    if (S.emotion.timer) return;
    S.emotion.timer = setInterval(async () => {
      if (document.visibilityState !== "visible" || !S.emotion.result) return;
      const tick = S.emotion.tick;
      if (!tick || tick.neutral || !tick.active_count) { stopEmotionTimer(); return; }
      try {
        const res = await call("anim_library_emotion_tick");
        if (!res || !res.ok) return;
        S.emotion.tick = res;
        if (res.neutral || !res.active_count) {
          stopEmotionTimer();
          S.emotion.result = null;
          renderEmotionResult();
        } else {
          renderEmotionResult();
        }
      } catch (_e) { stopEmotionTimer(); }
    }, 350);
  }

  async function testEmotion() {
    if (!S.model || S.emotion.busy) return;
    S.emotion.busy = true;
    const weight = Number($("emotion-weight").value);
    const timeout = Number($("emotion-timeout").value);
    try {
      const res = await call("anim_library_emotion_test", { emotion: selectedEmotion(), weight, timeout });
      if (res && res.ok) {
        S.emotion.result = res;
        S.emotion.tick = {
          neutral: res.scheduler.neutral, active_count: res.scheduler.active_count, max_layers: res.scheduler.max_layers,
          layers: res.scheduler.layers, morphs: res.scheduler.morphs, remaining: res.remaining, event: "triggered",
        };
        if (S.model) {
          if (!S.model.profile) S.model.profile = {};
          S.model.profile.weight = res.weight;
          S.model.profile.timeout = res.timeout;
        }
        syncEmotionControls();
        renderEmotionResult();
        if (!res.scheduler.neutral && res.scheduler.active_count > 0) startEmotionTimer();
      } else {
        setError((res && res.error) || "Не удалось проверить эмоцию.");
      }
    } catch (err) { setError(errorText(err)); }
    finally { S.emotion.busy = false; }
  }

  async function resetEmotion() {
    stopEmotionTimer();
    try {
      const res = await call("anim_library_emotion_reset");
      if (res && res.ok) {
        S.emotion.result = null;
        S.emotion.tick = null;
        renderEmotionResult();
        toast("Мимика возвращена в нейтраль");
      } else setError((res && res.error) || "Не удалось сбросить мимику.");
    } catch (err) { setError(errorText(err)); }
  }

  function progressBar(value, max) {
    const pct = Math.max(0, Math.min(100, (Number(value) / Number(max)) * 100));
    return h("span", { class: "bar", title: `${Math.round(pct)}%` }, h("i", { style: `width:${pct}%` }));
  }

  function renderEmotionResult() {
    const box = clear($("emotion-result"));
    if (!S.emotion.result) {
      box.append(h("div", { class: "result-line", text: "Мимика в нейтрали. Выберите эмоцию и нажмите «Проверить эмоцию»." }));
      return;
    }
    const r = S.emotion.result;
    const tick = S.emotion.tick || { neutral: true, active_count: 0, max_layers: r.max_layers || 2, layers: [], morphs: [], remaining: 0 };
    const limits = (S.model && S.model.limits) || {};
    const card = h("div", { class: "result-card " + (r.mode === "face" ? "face" : "fallback") });
    if (r.mode === "pose_icon") {
      card.append(
        h("div", { class: "result-title" }, h("span", { text: `${EMOTION_ICONS[r.emotion] || "🙂"} ${r.title}` }), h("span", { class: "pill warn", text: "поза и значок" })),
        h("div", { class: "result-message", text: r.message }),
        h("div", { class: "result-line" }, h("b", { text: "Причина: " }), r.reason || "морф лица не найден"),
        h("div", { class: "result-grid" },
          h("div", null, h("span", { class: "k", text: "Поза костей" }), h("span", { class: "v", text: r.fallback ? `${r.fallback.pose_title} (${r.fallback.pose_key})` : "—" })),
          h("div", null, h("span", { class: "k", text: "Значок над головой" }), h("span", { class: "v", text: r.fallback ? `${r.fallback.icon_title} (${r.fallback.icon_key})` : "—" })),
          h("div", null, h("span", { class: "k", text: "Слои мимики" }), h("span", { class: "v", text: `${tick.active_count} из ${tick.max_layers}` }))),
        h("div", { class: "result-line", text: "Лицо при этом не трогается: морф эмоции на модели не найден, каналы глаз не задействованы." }));
    } else {
      const layer0 = (r.layer || {});
      card.append(
        h("div", { class: "result-title" }, h("span", { text: `${EMOTION_ICONS[r.emotion] || "🙂"} ${r.title}` }), h("span", { class: "pill", text: "мимика · слой лица" }), h("span", { class: "pill good", text: `приоритет ${layer0.priority || 10}` })),
        h("div", { class: "result-grid" },
          h("div", null, h("span", { class: "k", text: "Морф модели" }), h("span", { class: "v", text: r.morph })),
          h("div", null, h("span", { class: "k", text: "Вес покоя → цель → итог" }), h("span", { class: "v", text: `${Number(r.rest).toFixed(2)} → ${Number(r.target).toFixed(2)} → ${Number(r.final).toFixed(2)}` })),
          h("div", null, h("span", { class: "k", text: "Дельта от покоя" }), h("span", { class: "v", text: (r.delta >= 0 ? "+" : "") + Number(r.delta).toFixed(2) })),
          h("div", null, h("span", { class: "k", text: "Плавность входа/выхода" }), h("span", { class: "v", text: `${Number(r.fade).toFixed(2)} с` })),
          h("div", null, h("span", { class: "k", text: "Ограничение веса" }), h("span", { class: "v", text: `${limits.weight_min || 0.4}–${limits.weight_max || 0.8}` })),
          h("div", null, h("span", { class: "k", text: "Таймаут → нейтраль" }), h("span", { class: "v", text: `${Number(r.timeout).toFixed(1)} с` }))),
        h("div", { class: "layer-list" },
          h("div", { class: "layer-row" }, h("span", { class: "hint", text: "вес покоя" }), progressBar(r.rest, 1), h("span", { text: Number(r.rest).toFixed(2) })),
          h("div", { class: "layer-row" }, h("span", { class: "hint", text: "цель слоя" }), progressBar(r.target, 1), h("span", { text: Number(r.target).toFixed(2) }))),
        h("div", { class: "result-line" },
          `Слоёв лица: ${tick.active_count} из ${tick.max_layers} · каналы глаз не тронуты · `,
          tick.neutral ? h("b", { text: "нейтраль" }) : h("b", { text: `до нейтрали ${Number(tick.remaining || 0).toFixed(1)} с` })));
      if (tick.layers && tick.layers.length) {
        const list = h("div", { class: "layer-list" });
        for (const layer of tick.layers) {
          list.append(h("div", { class: "layer-row" },
            h("span", { class: "pill", text: layer.name }),
            h("span", { text: Object.entries(layer.morphs || {}).map(([m, w]) => `${m} = ${Number(w).toFixed(2)}`).join(", ") }),
            h("span", { class: "hint", text: `fade ${Number(layer.fade).toFixed(2)} с · осталось ${Number(layer.remaining || 0).toFixed(1)} с` })));
        }
        card.append(list);
      }
      if (tick.morphs && tick.morphs.length) {
        const rows = h("div", { class: "layer-list" });
        for (const m of tick.morphs) {
          rows.append(h("div", { class: "layer-row" },
            h("span", { class: "hint", text: `итог по морфу ${m.morph}:` }),
            h("span", { text: `${Number(m.rest).toFixed(2)} + (${m.delta >= 0 ? "+" : ""}${Number(m.delta).toFixed(2)}) = ${Number(m.final).toFixed(2)}` }),
            h("span", { class: "hint", text: `слой ${m.layer}, приоритет ${m.priority}` })));
        }
        card.append(rows);
      }
    }
    const mapLine = (r.map_list || []).map((m) => `${m.title} → ${m.morph || "поза+значок"}`).join(" · ");
    if (mapLine) card.append(h("div", { class: "result-line" }, h("b", { text: "Карта эмоций модели: " }), mapLine));
    card.append(h("div", { class: "result-line", text: "Мимика эмоции — отдельный слой с приоритетом поверх анимации (не клип), с плавным входом и выходом 0,2–0,3 с." }));
    box.append(card);
  }

  function renderMorphBindings() {
    const box = clear($("morph-bindings"));
    if (!S.model) return;
    const model = S.model.model;
    const usable = model.usable_morphs || [];
    const emoById = {};
    for (const e of S.model.emotions || []) emoById[e.id] = e;
    for (const e of S.model.emotions || []) {
      const select = h("select", { "aria-label": `Морф для эмоции ${e.title}` });
      if (!model.is_vrm || !usable.length) {
        select.disabled = true;
        select.append(h("option", { value: "", text: "модель без морфов лица — только поза и значок" }));
      } else {
        const autoText = e.morph && e.source !== "profile"
          ? `авто · пресет «${e.morph}»`
          : `авто · ${e.preset ? "пресета «" + e.preset + "» нет" : "морфа нет"} — поза и значок`;
        select.append(h("option", { value: "", text: autoText }));
        select.append(h("option", { value: "__pose__", text: "только позой и значком" }));
        const group = h("optgroup", { label: "морфы модели" });
        for (const m of usable) group.append(h("option", { value: m.name, text: m.kind === "custom" ? `${m.name} (свой)` : m.name }));
        select.append(group);
        const current = emoById[e.id];
        select.value = current && current.source === "profile" ? (current.morph || "__pose__") : "";
        select.addEventListener("change", () => { bindMorph(e.id, select.value); });
      }
      const why = emoById[e.id] && emoById[e.id].source !== "profile" && emoById[e.id].reason && model.is_vrm && usable.length
        ? h("div", { class: "why bad", text: emoById[e.id].reason }) : null;
      box.append(h("div", { class: "morph-row" },
        h("span", { class: "em-name" }, h("span", { "aria-hidden": "true", text: EMOTION_ICONS[e.id] || "🙂" }), h("span", { text: e.title })),
        select,
        why));
    }
    const eyes = model.eye_morphs || [];
    if (eyes.length) box.append(h("div", { class: "eye-note", text: "Каналы глаз (не трогаются): " + eyes.join(", ") }));
  }

  async function bindMorph(emotion, morph) {
    try {
      const res = await call("anim_library_morph_binding", { emotion, morph });
      if (res && res.ok) {
        S.model = res;
        renderModel();
        renderEmotionButtons();
        renderMorphBindings();
        setNotice(res.message || "Привязка морфа сохранена в профиль модели.");
      } else {
        setError((res && res.error) || "Не удалось сохранить привязку морфа.");
        renderMorphBindings();
      }
    } catch (err) {
      setError(errorText(err));
      renderMorphBindings();
    }
  }

  // ── Импорт своих файлов ───────────────────────────────────────────────────
  function bytesText(n) {
    if (!Number.isFinite(n)) return "";
    if (n < 1024) return `${n} Б`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} КБ`;
    return `${(n / 1024 / 1024).toFixed(2)} МБ`;
  }
  function fileExt(name) {
    const i = String(name).lastIndexOf(".");
    return i >= 0 ? String(name).slice(i).toLowerCase() : "";
  }
  function arrayBufferToBase64(buf) {
    const bytes = new Uint8Array(buf);
    let binary = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
    }
    return btoa(binary);
  }
  function categoryChoices() {
    const list = ((S.lib && S.lib.categories) || []).map((c) => ({ id: c.id, title: c.title }));
    if (!list.some((c) => c.id === "other")) list.push({ id: "other", title: "Прочее" });
    return list;
  }

  async function uploadOne(file, progress) {
    const begin = await call("anim_library_import_begin", { file_name: file.name, size: file.size });
    if (!begin || !begin.ok) throw new Error((begin && begin.error) || "Не удалось начать загрузку.");
    const uploadId = begin.upload_id;
    const chunkSize = begin.chunk_size;
    try {
      let index = 0;
      for (let offset = 0; offset < file.size; offset += chunkSize, index++) {
        const buf = await file.slice(offset, offset + chunkSize).arrayBuffer();
        const res = await call("anim_library_import_chunk", { upload_id: uploadId, index, data_base64: arrayBufferToBase64(buf) }, 60000);
        if (!res || !res.ok) throw new Error((res && res.error) || "Кусок файла не принят.");
        progress(Math.min(100, Math.round(((offset + buf.byteLength) / file.size) * 100)));
      }
      const finished = await call("anim_library_import_finish", { upload_id: uploadId }, 60000);
      return { uploadId, finished };
    } catch (err) {
      try { await call("anim_library_import_cancel", { upload_id: uploadId }); } catch (_e) { /* уже удалено */ }
      throw err;
    }
  }

  function newImportEntry(res, name, size) {
    const entry = {
      uploadId: res.upload_id || "", name: res.name || name, kind: res.kind || fileExt(name).replace(".", ""),
      size: res.size || size, ok: !!res.ok, error: res.error || "", warning: res.warning || "", clips: [],
    };
    if (res.ok) {
      for (const c of res.clips || []) {
        entry.clips.push({
          index: c.index, name: c.name, duration: c.duration, title: c.title || c.name, checked: true,
        });
      }
    }
    return entry;
  }

  async function handleImportFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length || S.importing.busy) return;
    S.importing.busy = true;
    S.importing.result = null;
    $("import-result").textContent = "";
    for (const file of files) {
      const ext = fileExt(file.name);
      if (!ALLOWED_EXT.includes(ext)) {
        S.importing.uploads.push({ uploadId: "", name: file.name, kind: ext.replace(".", ""), size: file.size, ok: false, error: `Формат ${ext || "без расширения"} не поддерживается. Нужны .glb, .vrma или .fbx.`, warning: "", clips: [] });
        renderImportFiles();
        continue;
      }
      if (!file.size) {
        S.importing.uploads.push({ uploadId: "", name: file.name, kind: ext.slice(1), size: 0, ok: false, error: "Файл пустой.", warning: "", clips: [] });
        renderImportFiles();
        continue;
      }
      if (file.size > MAX_UPLOAD_BYTES) {
        S.importing.uploads.push({ uploadId: "", name: file.name, kind: ext.slice(1), size: file.size, ok: false, error: "Файл больше 200 МБ — такой импорт не поддерживается.", warning: "", clips: [] });
        renderImportFiles();
        continue;
      }
      $("import-progress").className = "status-line busy";
      $("import-progress").textContent = `Загрузка «${file.name}»: 0%`;
      try {
        const { finished } = await uploadOne(file, (pct) => { $("import-progress").textContent = `Загрузка «${file.name}»: ${pct}%`; });
        S.importing.uploads.push(newImportEntry(finished || { ok: false, error: "Нет ответа плагина." }, file.name, file.size));
      } catch (err) {
        S.importing.uploads.push({ uploadId: "", name: file.name, kind: ext.slice(1), size: file.size, ok: false, error: errorText(err), warning: "", clips: [] });
      }
      renderImportFiles();
    }
    $("import-progress").className = "status-line";
    $("import-progress").textContent = "";
    S.importing.busy = false;
    renderImportFiles();
    $("import-files").value = "";
  }

  function renderImportFiles() {
    const box = clear($("import-files-list"));
    const uploads = S.importing.uploads;
    for (const entry of uploads) {
      const card = h("div", { class: "import-file" });
      card.append(h("div", { class: "import-file-head" },
        h("span", { class: "badge", text: (entry.kind || "файл").toUpperCase() }),
        h("span", { class: "fname", text: entry.name }),
        h("span", { class: "fsize", text: bytesText(entry.size) }),
        entry.ok ? h("span", { class: "badge fit", text: `${entry.clips.length} ${plural(entry.clips.length, "клип", "клипа", "клипов")}` }) : null));
      if (!entry.ok) card.append(h("div", { class: "ferror", text: entry.error || "Файл не принят." }));
      if (entry.warning) card.append(h("div", { class: "fwarn", text: entry.warning }));
      for (const clip of entry.clips) {
        const row = h("div", { class: "import-clip" + (clip.checked ? "" : " off") });
        const check = h("input", { type: "checkbox", checked: clip.checked, "aria-label": `Импортировать анимацию ${clip.name}` });
        check.addEventListener("change", () => { clip.checked = check.checked; row.classList.toggle("off", !clip.checked); });
        const title = h("input", { type: "text", value: clip.title, maxlength: "120", "aria-label": "Название анимации в наборе" });
        title.addEventListener("input", () => { clip.title = title.value; });
        row.append(
          h("div", { class: "import-clip-head" }, check, h("span", { class: "anim-name", text: clip.name }),
            clip.duration !== null && clip.duration !== undefined ? h("span", { class: "badge", text: durationText(clip.duration) }) : null,
            h("span", { class: "badge local", title: "Всё импортированное получает local_only: true", text: "local_only: true" })),
          h("div", { class: "import-clip-grid" },
            h("label", { class: "field" }, "Название анимации в наборе", title)));
        card.append(row);
      }
      box.append(card);
    }
    const anyOk = uploads.some((u) => u.ok && u.clips.length);
    $("import-form").hidden = !uploads.length;
    $("import-commit").disabled = !anyOk || S.importing.busy;
  }

  async function commitImport() {
    if (S.importing.busy) return;
    const items = [];
    const problems = [];
    for (const entry of S.importing.uploads) {
      if (!entry.ok) continue;
      for (const clip of entry.clips) {
        if (!clip.checked) continue;
        const title = clip.title.trim();
        if (!title) { problems.push(`«${entry.name}» / ${clip.name}: пустое название анимации.`); continue; }
        items.push({
          upload_id: entry.uploadId, index: clip.index === null || clip.index === undefined ? null : clip.index,
          title,
        });
      }
    }
    const resultBox = $("import-result");
    clear(resultBox);
    if (!items.length) {
      resultBox.append(h("div", { class: "result-card fallback" }, h("div", { class: "result-message", text: "Отметьте хотя бы один клип для импорта." }),
        problems.length ? h("div", { class: "result-line", text: problems.join(" ") }) : null));
      return;
    }
    S.importing.busy = true;
    $("import-commit").disabled = true;
    $("import-progress").className = "status-line busy";
    $("import-progress").textContent = "Импортирую выбранные клипы…";
    try {
      const res = await call("anim_library_import_commit", { pack_name: "Мои анимации", items }, 90000);
      if (res && res.ok) {
        const card = h("div", { class: "result-card face" },
          h("div", { class: "result-title" }, h("span", { text: `Импортировано: ${res.count}` }), h("span", { class: "pill good", text: "local_only: true" })),
          h("div", { class: "result-line" }, "Папка: «Мои анимации» (", h("code", { text: `packs/local/${res.pack_id}/` }), ")"),
          h("div", { class: "result-line", text: (res.imported || []).map((c) => `${c.title} → ${c.state}`).join(" · ") }));
        if (res.warnings && res.warnings.length) card.append(h("div", { class: "result-line", text: "Замечания: " + res.warnings.join("; ") }));
        card.append(h("div", { class: "row wrap" },
          h("button", { class: "btn primary small", type: "button", text: "Открыть в библиотеке", onclick: () => { S.filters.category = "all"; S.filters.q = ""; $("search").value = ""; S.filters.onlyLocal = true; $("only-local").checked = true; renderChips(); switchScreen("library"); renderGrid(); persistUi(); } }),
          h("button", { class: "btn small", type: "button", text: "Показать все клипы", onclick: () => { resetFilters(); switchScreen("library"); } })));
        resultBox.append(card);
        S.importing.uploads = [];
        $("import-form").hidden = true;
        $("import-files-list").replaceChildren();
        await reloadLibrary(true);
        setNotice(`Импортировано ${res.count} ${plural(res.count, "клип", "клипа", "клипов")} в packs/local/${res.pack_id}/`);
      } else {
        const errCard = h("div", { class: "result-card fallback" },
          h("div", { class: "result-message", text: "Импорт не выполнен" }),
          h("div", { class: "result-line", text: (res && res.error) || "Неизвестная ошибка импорта." }));
        resultBox.append(errCard);
        setError((res && res.error) || "Не удалось импортировать клипы.");
      }
      if (problems.length) resultBox.append(h("div", { class: "result-line", text: "Пропущено: " + problems.join(" ") }));
    } catch (err) {
      resultBox.append(h("div", { class: "result-card fallback" }, h("div", { class: "result-message", text: "Импорт не выполнен" }), h("div", { class: "result-line", text: errorText(err) })));
      setError(errorText(err));
    } finally {
      S.importing.busy = false;
      $("import-progress").className = "status-line";
      $("import-progress").textContent = "";
      renderImportFiles();
    }
  }

  async function clearImport() {
    const uploads = S.importing.uploads.slice();
    S.importing.uploads = [];
    S.importing.result = null;
    clear($("import-result"));
    renderImportFiles();
    for (const entry of uploads) {
      if (!entry.uploadId) continue;
      try { await call("anim_library_import_cancel", { upload_id: entry.uploadId }); } catch (_e) { /* не критично */ }
    }
  }

  // ── Подборка: экспорт / импорт JSON ───────────────────────────────────────
  async function exportSelection() {
    try {
      const res = await call("anim_library_export");
      if (res && res.ok) {
        $("selection-text").value = res.json || JSON.stringify(res.selection, null, 2);
        showSelectionResult(`Подборка: ${res.selection.count} ${plural(res.selection.count, "клип", "клипа", "клипов")}. JSON можно скопировать или сохранить в файл.`, "ok");
      } else {
        showSelectionResult((res && res.error) || "Не удалось собрать подборку.", "err");
      }
    } catch (err) { showSelectionResult(errorText(err), "err"); }
  }
  function showSelectionResult(text, kind) {
    const box = clear($("selection-result"));
    box.append(h("div", { class: "result-line", style: kind === "err" ? "color:var(--al-bad)" : "", text: text || "" }));
  }
  async function copySelection() {
    const area = $("selection-text");
    if (!area.value.trim()) { showSelectionResult("Сначала покажите JSON подборки.", "err"); return; }
    area.focus();
    area.select();
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(area.value); ok = true; }
    } catch (_e) { ok = false; }
    if (!ok) { try { ok = document.execCommand("copy"); } catch (_e) { ok = false; } }
    showSelectionResult(ok ? "JSON подборки скопирован в буфер обмена." : "Не удалось скопировать автоматически — текст выделен, нажмите Ctrl+C.", ok ? "ok" : "err");
  }
  async function applySelection() {
    const text = $("selection-text").value.trim();
    if (!text) { showSelectionResult("Вставьте JSON подборки в поле выше или загрузите .json.", "err"); return; }
    try {
      const res = await call("anim_library_import_selection", { payload: text, replace: true }, 60000);
      if (res && res.ok) {
        const lines = [`Подборка применена: включено ${(res.applied || []).length}, выключено ${(res.removed || []).length}, не найдено ${(res.missing || []).length}.`];
        if (res.missing && res.missing.length) lines.push("Не найдены в библиотеке: " + res.missing.join(", "));
        if (res.warnings && res.warnings.length) lines.push("Замечания: " + res.warnings.join("; "));
        showSelectionResult(lines.join("\n"), "ok");
        if (res.target) { renderTarget(res.target); if (S.boot) S.boot.target = res.target; }
        await reloadLibrary(false);
        setNotice("Подборка применена к набору персонажа.");
      } else {
        let msg = (res && res.error) || "Не удалось применить подборку.";
        if (res && res.missing && res.missing.length) msg += " Не найдены: " + res.missing.join(", ");
        showSelectionResult(msg, "err");
        setError(msg);
      }
    } catch (err) { showSelectionResult(errorText(err), "err"); setError(errorText(err)); }
  }

  // ── Экраны и синхронизация ────────────────────────────────────────────────
  function switchScreen(name) {
    if (!["library", "preview", "import"].includes(name)) name = "library";
    S.screen = name;
    for (const id of ["library", "preview", "import"]) {
      $("screen-" + id).hidden = id !== name;
      const tab = $("tab-" + id);
      tab.setAttribute("aria-selected", String(id === name));
      tab.tabIndex = id === name ? 0 : -1;
    }
    if (name === "preview") {
      if (!S.model) loadModel(false).catch((err) => setError(errorText(err)));
      else { renderModel(); renderEmotionButtons(); renderMorphBindings(); syncEmotionControls(); }
      renderPreviewClip();
      renderPreviewBinding();
      renderEmotionResult();
    }
    persistUi();
  }

  async function syncNow(reason) {
    if (!bridgeReady()) return;
    if (S.preview.busy || S.preview.stopBusy || S.preview.reloadBusy || S.busy.toggle) return;
    try {
      const res = await call("anim_library_sync");
      if (!res || typeof res !== "object") return;
      if (res.playback) renderPlayback(res.playback);
      if (res.target) {
        renderTarget(res.target);
        if (S.boot) S.boot.target = res.target;
      }
      if (res.skipped) return;
      if (res.studio && S.lib) {
        S.lib.studio = res.studio;
        S.lib.dances_view = {
          dance_on: res.studio.dance_on !== false,
          reroll: res.studio.reroll || [20, 35],
          reroll_mode: res.studio.reroll_mode || "interval",
          dances: res.studio.dances || [],
          error: res.studio.error || null,
        };
        renderDanceWindow();
      }
      const periodChanged = S.lib && res.period && S.lib.period && res.period !== S.lib.period;
      if (res.reapplied) {
        if (periodChanged && S.lib) S.lib.period = res.period;
        if (reason !== "init") {
          const where = res.moved_from ? "Блок библиотеки перенесён в набор текущего персонажа." : "Набор «Контроллер Animation» был перезаписан (например, «Применить» в копии) — блок библиотеки возвращён на место.";
          toast(where);
        }
        if (res.base_changed) {
          await reloadLibrary(false).catch(() => {});
        } else {
          const states = new Set(res.states || []);
          if (S.lib) {
            for (const clip of S.lib.clips) clip.enabled = states.has(clip.state);
            renderGrid();
          }
        }
      } else if (periodChanged && S.lib) {
        S.lib.period = res.period;
        renderPeriodNote();
      }
      if (res.error && reason !== "init") setError(res.error);
    } catch (_e) { /* тихий опрос: ошибки покажем при действиях */ }
  }
  function scheduleSync(delay) {
    clearTimeout(syncTimer);
    syncTimer = setTimeout(async () => {
      if (document.visibilityState === "visible") await syncNow("poll");
      scheduleSync(2500);
    }, delay);
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") syncNow("visible");
  });

  // ── События ───────────────────────────────────────────────────────────────
  function bindEvents() {
    for (const name of ["library", "preview", "import"]) {
      $("tab-" + name).addEventListener("click", () => switchScreen(name));
    }
    document.querySelector(".tabs").addEventListener("keydown", (ev) => {
      if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
      const order = ["library", "preview", "import"];
      const idx = order.indexOf(S.screen);
      const next = order[(idx + (ev.key === "ArrowRight" ? 1 : order.length - 1)) % order.length];
      $("tab-" + next).focus();
      switchScreen(next);
    });

    $("search").addEventListener("input", () => {
      S.filters.q = $("search").value;
      $("search-clear").hidden = !S.filters.q;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { renderGrid(); persistUi(); }, 110);
    });
    $("search-clear").addEventListener("click", () => {
      S.filters.q = ""; $("search").value = ""; $("search-clear").hidden = true; renderGrid(); persistUi(); $("search").focus();
    });
    $("only-fit").addEventListener("change", () => { S.filters.onlyFit = $("only-fit").checked; renderGrid(); persistUi(); });
    $("only-local").addEventListener("change", () => { S.filters.onlyLocal = $("only-local").checked; renderGrid(); persistUi(); });
    $("reset-filters").addEventListener("click", resetFilters);

    $("grid").addEventListener("click", (ev) => {
      const previewBtn = ev.target.closest(".btn-preview");
      const gearBtn = ev.target.closest(".btn-gear");
      const card = ev.target.closest(".card");
      if (!card) return;
      const uid = card.dataset.uid;
      if (previewBtn) openPreviewFor(uid);
      else if (gearBtn) openBindings(uid);
    });
    $("grid").addEventListener("change", (ev) => {
      const toggle = ev.target.closest("input.toggle");
      if (!toggle) return;
      const card = toggle.closest(".card");
      if (card) toggleClip(card.dataset.uid, toggle.checked);
    });

    // Окно привязок
    $("bindings-close").addEventListener("click", closeBindings);
    $("bindings-cancel").addEventListener("click", closeBindings);
    $("bindings-save").addEventListener("click", () => saveBindings(false));
    $("bindings-reset").addEventListener("click", () => saveBindings(true));
    $("bindings-overlay").addEventListener("mousedown", (ev) => { if (ev.target === $("bindings-overlay")) closeBindings(); });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !$("bindings-overlay").hidden) { ev.preventDefault(); closeBindings(); return; }
      if (ev.key === "Tab" && !$("bindings-overlay").hidden) {
        const focusables = $("bindings-overlay").querySelectorAll("button, input, select, [tabindex]:not([tabindex='-1'])");
        const list = Array.from(focusables).filter((el) => !el.disabled && !el.hidden && el.offsetParent !== null);
        if (!list.length) return;
        const first = list[0], last = list[list.length - 1];
        if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
        else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
      }
    });

    // Проверка на модели
    $("model-refresh").addEventListener("click", () => {
      loadModel(true).then(() => { toast("Сведения о модели перечитаны"); }).catch((err) => setError(errorText(err)));
    });
    $("model-reload").addEventListener("click", reloadModel);
    $("preview-clip").addEventListener("change", () => {
      S.preview.uid = $("preview-clip").value;
      S.preview.result = null;
      $("preview-log").hidden = true;
      setPreviewStatus("", "");
      renderPreviewClip();
      renderPreviewBinding();
      persistUi();
    });
    $("preview-loop").addEventListener("change", () => { S.preview.loop = $("preview-loop").checked; persistUi(); });
    $("preview-play").addEventListener("click", playPreview);
    $("preview-stop").addEventListener("click", stopPreview);
    $("preview-reload").addEventListener("click", reloadModel);
    $("rate-fit").addEventListener("click", () => ratePreview("fit"));
    $("rate-unfit").addEventListener("click", () => ratePreview("unfit"));
    $("emotion-test").addEventListener("click", testEmotion);
    $("emotion-reset").addEventListener("click", resetEmotion);
    $("emotion-weight").addEventListener("input", () => { $("emotion-weight-val").textContent = Number($("emotion-weight").value).toFixed(2); });
    $("emotion-weight").addEventListener("change", saveEmotionSettings);
    $("emotion-timeout").addEventListener("change", saveEmotionSettings);

    // Импорт
    $("import-files").addEventListener("change", (ev) => handleImportFiles(ev.target.files));
    $("import-commit").addEventListener("click", commitImport);
    $("import-clear").addEventListener("click", clearImport);

    // Подборка
    $("selection-export").addEventListener("click", exportSelection);
    $("selection-copy").addEventListener("click", copySelection);
    $("selection-import").addEventListener("click", applySelection);
    $("selection-file").addEventListener("change", async (ev) => {
      const file = ev.target.files && ev.target.files[0];
      ev.target.value = "";
      if (!file) return;
      try {
        const text = await file.text();
        $("selection-text").value = text;
        await applySelection();
      } catch (err) { showSelectionResult(errorText(err), "err"); }
    });
  }

  // ── Старт ─────────────────────────────────────────────────────────────────
  async function init() {
    bindEvents();
    await restoreUi();
    $("search").value = S.filters.q;
    $("search-clear").hidden = !S.filters.q;
    $("only-fit").checked = S.filters.onlyFit;
    $("only-local").checked = S.filters.onlyLocal;
    $("preview-loop").checked = !!S.preview.loop;
    if (!bridgeReady()) {
      setError("Мост Astra не найден. Откройте вкладку «Библиотека Animation» из окна Astra (меню ☰ → Плагины).");
      renderTarget({ kind: "none", reason: "Нет связи с плагином" });
      return;
    }
    try {
      const boot = await call("anim_library_bootstrap");
      if (!boot || !boot.ok) throw new Error((boot && boot.error) || "Плагин не ответил.");
      S.boot = boot;
      S.preview.active = boot.preview_active || null;
      renderCompanion(boot.companion);
      renderTarget(boot.target);
      if (boot.playback) renderPlayback(boot.playback);
      if (boot.packs_dir) $("brand-sub").title = `Данные плагина: ${boot.packs_dir}`;
    } catch (err) { setError(errorText(err)); }
    try {
      await reloadLibrary(false);
    } catch (err) { setError(errorText(err)); }
    switchScreen(S.screen);
    if (S.screen === "preview") {
      try { await loadModel(false); } catch (err) { setError(errorText(err)); }
      renderPreviewClip();
      renderPreviewBinding();
      renderEmotionResult();
    }
    await syncNow("init");
    scheduleSync(2500);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
