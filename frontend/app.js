/* Клиент только показывает данные. Все расчёты и списания — на сервере. */
(() => {
  const tg = window.Telegram && window.Telegram.WebApp;
  if (tg) { try { tg.ready(); tg.expand(); tg.setHeaderColor && tg.setHeaderColor("#0d1117"); } catch (_) {} }

  const API = (window.API_BASE || "") + "/api";
  const STAR = '<svg viewBox="0 0 24 24"><path d="M12 2.6l2.9 6 6.6.9-4.8 4.6 1.2 6.5L12 17.5l-5.9 3.1 1.2-6.5L2.5 9.5l6.6-.9z"/></svg>';
  // если файл картинки не найден — показываем белую звезду
  window.__ph = (img) => { const p = img.parentNode; p.classList.add("star-ph"); p.innerHTML = STAR; };
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  let catalog = null, state = null, syncedAt = 0, storageTab = null;

  // ---------- идентификация ----------
  function headers() {
    const h = { "Content-Type": "application/json" };
    if (tg && tg.initData) h["X-Telegram-Init-Data"] = tg.initData;
    else {
      let id = null;
      try { id = localStorage.getItem("dev_player_id"); } catch (_) {}
      if (!id) {
        id = "p" + Math.random().toString(36).slice(2, 10);
        try { localStorage.setItem("dev_player_id", id); } catch (_) {}
      }
      h["X-Player-Id"] = id;
    }
    return h;
  }

  async function api(path, opts = {}) {
    const r = await fetch(API + path, { ...opts, headers: headers() });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.message || data.detail || "Ошибка сервера");
    return data;
  }

  // ---------- иконки: картинка заказчика или белая звезда ----------
  function icon(image, cls = "") {
    return image
      ? `<div class="icon ${cls}"><img src="${esc(image)}" alt="" onerror="window.__ph(this)"></div>`
      : `<div class="icon star-ph ${cls}">${STAR}</div>`;
  }

  // ---------- форматирование ----------
  function fmt(v, max = 2) {
    const n = Number(v);
    if (!isFinite(n)) return "0";
    return n.toLocaleString("ru-RU", { minimumFractionDigits: 0, maximumFractionDigits: max });
  }
  const curName = (id) => (catalog.currencies.find((c) => c.id === id) || { name: id }).name;

  // Плавный показ дохода между синхронизациями (только отображение; сервер — источник истины)
  function liveBalance(cur) {
    const base = Number(state.balances[cur] || 0);
    const days = (Date.now() - syncedAt) / 86400000;
    const rate = state.tanks.filter((t) => t.income_currency === cur).reduce((a, t) => a + Number(t.income_per_day), 0);
    return base + rate * days;
  }

  // ---------- верхняя панель ----------
  function renderCurrencies() {
    $("#currencies").innerHTML = catalog.currencies.map((c) => `
      <div class="cur frame" data-cur="${c.id}" title="${esc(c.hint || "")}">
        ${icon(c.image)}
        <div class="meta"><span class="name">${esc(c.name)}</span><span class="val">0</span></div>
      </div>`).join("");
    tickCurrencies();
  }
  function tickCurrencies() {
    if (!state) return;
    for (const c of catalog.currencies) {
      const el = document.querySelector(`.cur[data-cur="${c.id}"] .val`);
      if (el) el.textContent = fmt(liveBalance(c.id), 2);
    }
  }
  function bumpCurrency(id) {
    const el = document.querySelector(`.cur[data-cur="${id}"]`);
    if (!el) return;
    el.classList.remove("bump"); void el.offsetWidth; el.classList.add("bump");
  }

  // ---------- танки ----------
  function renderTanks() {
    const total = {};
    state.tanks.forEach((t) => { total[t.income_currency] = (total[t.income_currency] || 0) + Number(t.income_per_day); });
    $("#income-total").textContent = Object.entries(total).map(([c, v]) => `+${fmt(v, 2)} ${curName(c)} / сутки`).join(" · ");

    $("#tanks").innerHTML = state.tanks.map((t, i) => {
      const pips = t.max_level > 1
        ? `<div class="pips">${Array.from({ length: t.max_level }, (_, k) => `<i class="${k < t.level ? "on" : ""}"></i>`).join("")}</div>` : "";
      let action;
      if (t.next) {
        const can = Number(state.balances[t.next.cost_currency]) >= Number(t.next.cost_amount);
        action = `<button class="btn" data-upgrade="${t.id}" ${can ? "" : "disabled"}>
                    УЛУЧШИТЬ · ${fmt(t.next.cost_amount)} ${esc(curName(t.next.cost_currency))}</button>`;
      } else if (t.max_level > 1) action = `<span class="btn-note">Максимальный уровень</span>`;
      else action = `<span class="btn-note">Без улучшений</span>`;
      return `
        <div class="tank frame" data-tank="${t.id}" style="animation-delay:${i * 50}ms">
          ${icon(t.image, "pic")}
          <div>
            <div class="row"><h3>${esc(t.name)}</h3><span class="lvl">УР. ${t.level}${t.max_level > 1 ? "/" + t.max_level : ""}</span></div>
            <div class="income">+${fmt(t.income_per_day, 2)} ${esc(curName(t.income_currency))} / сутки</div>
            ${pips}
            <div class="row" style="margin-top:${pips ? 0 : 10}px">${action}</div>
          </div>
        </div>`;
    }).join("");
  }

  async function upgrade(id, btn) {
    if (btn) btn.disabled = true;
    try {
      state = await api(`/tanks/${id}/upgrade`, { method: "POST" });
      syncedAt = Date.now();
      const t = state.tanks.find((x) => x.id === id);
      renderAll();
      const card = document.querySelector(`[data-tank="${id}"]`);
      if (card) card.classList.add("flash");
      bumpCurrency(t.income_currency);
      toast(`${t.name}: уровень ${t.level}, доход ${fmt(t.income_per_day)} ${curName(t.income_currency)}/сутки`);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      if (!$("#sheet").classList.contains("hidden")) openTank(id);
    } catch (e) {
      toast(e.message, true);
      if (btn) btn.disabled = false;
    }
  }

  function openTank(id) {
    const t = state.tanks.find((x) => x.id === id);
    const def = catalog.tanks.find((x) => x.id === t.tank_id);
    let table = "";
    if (def.levels.length > 1) {
      table = `<div class="subtitle">УЛУЧШЕНИЯ</div>
        <table class="table"><tr><th>Уровень</th><th>Стоимость</th><th>Доход / сутки</th></tr>
        ${def.levels.map((l) => {
          const cls = l.level === t.level ? "cur-row" : l.level < t.level ? "done" : "";
          const cost = l.upgrade_cost ? `${fmt(l.upgrade_cost.amount)} ${esc(curName(l.upgrade_cost.currency))}` : "—";
          return `<tr class="${cls}"><td>${l.level}</td><td>${cost}</td><td>${fmt(l.income_per_day)}</td></tr>`;
        }).join("")}</table>`;
    }
    const hist = state.upgrades.filter((u) => u.tank_id === t.tank_id);
    const histHtml = hist.length ? `<div class="subtitle">ИСТОРИЯ</div>` + hist.map((u) =>
      `<div class="hist"><span>${u.from} → ${u.to} · −${fmt(u.cost_amount)} ${esc(curName(u.cost_currency))}</span>
       <span>${new Date(u.at).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}</span></div>`).join("") : "";
    const can = t.next && Number(state.balances[t.next.cost_currency]) >= Number(t.next.cost_amount);
    openSheet(`
      ${icon(t.image, "hero")}
      <h3>${esc(t.name)}</h3>
      <div class="kv"><span>Уровень</span><b>${t.level} / ${t.max_level}</b></div>
      <div class="kv"><span>Доход</span><b>${fmt(t.income_per_day)} ${esc(curName(t.income_currency))} / сутки</b></div>
      <div class="kv"><span>Заработано всего</span><b>${fmt(t.total_earned, 4)} ${esc(curName(t.income_currency))}</b></div>
      ${table}
      ${t.next ? `<button class="btn block" data-upgrade="${t.id}" ${can ? "" : "disabled"}>
          УЛУЧШИТЬ ДО ${t.next.level} УР. · ${fmt(t.next.cost_amount)} ${esc(curName(t.next.cost_currency))}</button>` : ""}
      ${histHtml}`);
  }

  // ---------- склад ----------
  function renderStorage() {
    const cats = catalog.item_categories;
    if (!storageTab) storageTab = cats[0].id;
    $("#storage-tabs").innerHTML = cats.map((c) => {
      const n = catalog.items.filter((i) => i.category === c.id).reduce((a, i) => a + (state.inventory[i.id] || 0), 0);
      return `<button class="tab ${c.id === storageTab ? "on" : ""}" data-tab="${c.id}">${esc(c.name)}<span class="cnt">${n}</span></button>`;
    }).join("");

    const items = catalog.items.filter((i) => i.category === storageTab);
    const shown = items;  // показываем все предметы категории; отсутствующие — приглушённо (×0)
    $("#storage-grid").innerHTML = shown.length ? shown.map((it, k) => {
      const q = state.inventory[it.id] || 0;
      return `<div class="card frame ${q ? "" : "empty"}" data-item="${it.id}" style="animation-delay:${k * 30}ms">
          ${icon(it.image)}<div class="t">${esc(it.name)}</div><span class="q">×${q}</span></div>`;
    }).join("") : `<div class="empty-msg">Здесь пока пусто</div>`;
  }

  function openItem(id) {
    const it = catalog.items.find((i) => i.id === id);
    const q = state.inventory[id] || 0;
    const cat = catalog.item_categories.find((c) => c.id === it.category);
    openSheet(`
      ${icon(it.image, "hero")}
      <h3>${esc(it.name)}</h3>
      <p>${esc(it.description || "")}</p>
      <div class="kv"><span>Категория</span><b>${esc(cat.name)}</b></div>
      <div class="kv"><span>На складе</span><b>${q}</b></div>
      <div style="height:14px"></div>
      <button class="btn block" data-use="${id}" ${q > 0 && it.use ? "" : "disabled"}>ИСПОЛЬЗОВАТЬ</button>
      ${it.use ? "" : `<p class="btn-note" style="text-align:center">Механика использования ожидает утверждения</p>`}`);
  }

  async function useItem(id) {
    try {
      state = await api(`/items/${id}/use`, { method: "POST" });
      syncedAt = Date.now();
      renderAll(); closeSheet(); toast("Готово");
    } catch (e) { toast(e.message, true); }
  }

  // ---------- лист / тост ----------
  function openSheet(html) {
    $("#sheet").innerHTML = `<div class="grab"></div><button class="sheet-x" data-sheet-close>×</button>${html}`;
    $("#sheet").classList.add("frame");
    $("#sheet").classList.remove("hidden");
    $("#sheet-backdrop").classList.remove("hidden");
  }
  function closeSheet() {
    $("#sheet").classList.add("hidden");
    $("#sheet-backdrop").classList.add("hidden");
  }
  let toastTimer;
  function toast(msg, err = false) {
    const el = $("#toast");
    el.textContent = msg; el.className = "toast" + (err ? " err" : "");
    clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  // ---------- события ----------
  document.addEventListener("click", (e) => {
    const up = e.target.closest("[data-upgrade]");
    if (up) { e.stopPropagation(); return upgrade(Number(up.dataset.upgrade), up); }
    const use = e.target.closest("[data-use]");
    if (use) return useItem(use.dataset.use);
    const tank = e.target.closest("[data-tank]");
    if (tank) return openTank(Number(tank.dataset.tank));
    const tab = e.target.closest("[data-tab]");
    if (tab) { storageTab = tab.dataset.tab; return renderStorage(); }
    const item = e.target.closest("[data-item]");
    if (item) return openItem(item.dataset.item);
    if (e.target.closest("[data-sheet-close]")) return closeSheet();
    const close = e.target.closest("[data-close]");
    if (close) return $("#" + close.dataset.close).classList.add("hidden");
  });
  $("#sheet-backdrop").addEventListener("click", closeSheet);
  $("#btn-storage").addEventListener("click", () => { renderStorage(); $("#storage").classList.remove("hidden"); });

  function renderAll() {
    renderTanks(); tickCurrencies();
    if (!$("#storage").classList.contains("hidden")) renderStorage();
  }

  async function sync() {
    try {
      const prev = state;
      state = await api("/state");
      syncedAt = Date.now();
      renderAll();
      if (prev) for (const c of catalog.currencies)
        if (Number(state.balances[c.id]) > Number(prev.balances[c.id]) + 0.001) bumpCurrency(c.id);
    } catch (e) { toast(e.message, true); }
  }

  async function boot() {
    try {
      catalog = await api("/catalog");
      renderCurrencies();
      await sync();
    } finally {
      $("#loader").classList.add("gone");
    }
    setInterval(tickCurrencies, 1000);
    setInterval(sync, 60000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) sync(); });
  }
  boot();
})();
