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
  // Короткая запись для верхней панели: до 10 000 — полностью, дальше K / M / B
  function compact(v) {
    const n = Number(v) || 0, a = Math.abs(n);
    // отбрасываем лишние знаки (не округляем вверх), чтобы не показать больше, чем есть
    const f = (x, d) => (Math.floor(x * 10 ** d + 1e-9) / 10 ** d).toLocaleString("ru-RU", { maximumFractionDigits: d });
    if (a < 1000) return f(n, a < 100 ? 2 : 1);
    if (a < 10000) return f(Math.floor(n), 0);
    if (a < 1e6) return f(n / 1e3, a < 1e5 ? 1 : 0) + "K";
    if (a < 1e9) return f(n / 1e6, a < 1e7 ? 2 : 1) + "M";
    return f(n / 1e9, 2) + "B";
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
    $("#currencies").style.setProperty("--cur-n", catalog.currencies.length);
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
      if (el) {
        const v = liveBalance(c.id);
        const txt = compact(v);
        el.textContent = txt;
        el.classList.toggle("long", txt.replace(/\s/g, "").length >= 6);
        el.parentNode.parentNode.title = `${c.name}: ${fmt(v, 2)}`;
      }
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
    }).join("") + (state.locked_tanks || []).map((t) => `
        <div class="tank frame locked" data-locked="${esc(t.tank_id)}">
          <div class="lock-ribbon">ЗАБЛОКИРОВАН</div>
          ${icon(t.image, "pic")}
          <div>
            <div class="row"><h3>${esc(t.name)}</h3><span class="lvl" style="filter:grayscale(1)">🔒</span></div>
            <div class="income">+${fmt(t.income_per_day, 2)} ${esc(curName(t.income_currency))} / сутки</div>
            <div class="lock-hint">${esc(t.hint)}</div>
          </div>
        </div>`).join("");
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

    // hide_if_none: снятый с продажи предмет виден только тем, у кого он есть
    const items = catalog.items.filter((i) => i.category === storageTab && (!i.hide_if_none || state.inventory[i.id]));
    const shown = items;  // показываем все предметы категории; отсутствующие — приглушённо (×0)
    $("#storage-grid").innerHTML = shown.length ? shown.map((it, k) => {
      const q = state.inventory[it.id] || 0;
      return `<div class="card frame ${q ? "" : "empty"}" data-item="${it.id}" style="animation-delay:${k * 30}ms">
          ${icon(it.image)}<div class="t">${esc(it.name)}</div><span class="q">×${q}</span>
          ${it.price ? `<span class="price">${fmt(it.price.amount)} ${esc(curName(it.price.currency))}</span>` : ""}</div>`;
    }).join("") : `<div class="empty-msg">Здесь пока пусто</div>`;
  }

  let buyQty = 1, currentItem = null;
  function openItem(id, keepQty) {
    currentItem = id;
    const it = catalog.items.find((i) => i.id === id);
    const q = state.inventory[id] || 0;
    const cat = catalog.item_categories.find((c) => c.id === it.category);
    if (!keepQty) buyQty = 1;
    let actions = "";

    // покупка
    if (it.price) {
      const cur = it.price.currency, unit = Number(it.price.amount), total = unit * buyQty;
      const can = Number(state.balances[cur] || 0) >= total;
      actions += `
        <div class="subtitle">КУПИТЬ</div>
        <div class="kv"><span>Цена</span><b>${fmt(unit)} ${esc(curName(cur))} / шт.</b></div>
        <div class="qty">
          <button class="chip" data-qty="-1">−</button><span id="qty-n">${buyQty}</span><button class="chip" data-qty="1">+</button>
          <button class="chip" data-qty="5">+5</button>
        </div>
        <button class="btn block" data-buy="${id}" ${can ? "" : "disabled"}>КУПИТЬ ×${buyQty} · ${fmt(total)} ${esc(curName(cur))}</button>
        ${can ? "" : `<p class="btn-note" style="text-align:center">Не хватает ${esc(curName(cur))}: на балансе ${fmt(state.balances[cur] || 0)}</p>`}`;
    }

    // крафт
    if (it.use && it.use.type === "craft") {
      const res = catalog.items.find((i) => i.id === it.use.result);
      const need = it.use.cost, ok = q >= need;
      const pct = Math.min(100, Math.round((q / need) * 100));
      actions += `
        <div class="subtitle">${it.use.label === "АКТИВИРОВАТЬ" ? "АКТИВАЦИЯ" : "СОБРАТЬ"}</div>
        <div class="kv"><span>${esc(res.name)}</span><b>${Math.min(q, need)} / ${need}</b></div>
        <div class="progress"><i style="width:${pct}%"></i></div>
        <button class="btn block" data-use="${id}" ${ok ? "" : "disabled"}>${esc(it.use.label || "СОБРАТЬ")} ${esc(res.name.toUpperCase())}</button>
        ${Math.floor(q / need) >= 2 ? `<div style="height:8px"></div><button class="btn block" data-useall="${id}">ИСПОЛЬЗОВАТЬ ВСЕ · ×${Math.floor(q / need)}</button>` : ""}`;
    } else if (it.use && it.use.type === "claim") {
      actions += `
        <div class="subtitle">ПОЛУЧЕНИЕ</div>
        <p class="btn-note">Сертификат обменивается через поддержку: админ уточнит ваш аккаунт и начислит приз туда.</p>
        <input id="claim-note" class="inp" maxlength="200" placeholder="Ваш ник / ID аккаунта (необязательно)">
        <div style="height:8px"></div>
        <button class="btn block" data-claim="${id}" ${q > 0 ? "" : "disabled"}>${esc(it.use.label || "ПОЛУЧИТЬ")}</button>
        <div id="claims-box"></div>`;
      setTimeout(() => loadMyClaims(id), 0);
    } else if (it.use && it.use.type === "open") {
      actions += `
        <div style="height:12px"></div>
        <div class="${it.use.drops.some((d) => d.tank) ? "" : "two"}">
          <button class="btn" data-open="${id}" ${q > 0 ? "" : "disabled"}>ОТКРЫТЬ${q > 1 ? ` (${q})` : ""}</button>
          ${it.use.drops.some((d) => d.tank) ? "" : `<button class="btn" data-open5="${id}" ${q >= 5 ? "" : "disabled"}>ОТКРЫТЬ ×5</button>`}
        </div>
        <div class="subtitle">СОДЕРЖИМОЕ</div>
        <div class="drops">${it.use.drops.map((d) => { const x = dropInfo(d); return `
          <div class="drop" style="--rc:${rarity(d.rarity)}">${icon(x.image)}<div class="dn">${esc(x.label)}</div><span class="dc">${fmtChance(d.chance)}</span></div>`; }).join("")}</div>`;
    } else if (!it.price) {
      actions += `<div style="height:14px"></div>
        <button class="btn block" disabled>ИСПОЛЬЗОВАТЬ</button>
        <p class="btn-note" style="text-align:center">Механика использования ожидает утверждения</p>`;
    }

    // откуда берётся (для контейнеров из крафта)
    const src = catalog.items.find((i) => i.use && i.use.type === "craft" && i.use.result === id);
    if (src) actions += `<div class="subtitle">КАК ПОЛУЧИТЬ</div>
        <button class="kv link-row" data-item="${src.id}"><span>${src.use.cost} × ${esc(src.name)}</span><b>›</b></button>`;

    openSheet(`
      ${icon(it.image, "hero")}
      <h3>${esc(it.name)}</h3>
      <p>${esc(it.description || "")}</p>
      <div class="kv"><span>Категория</span><b>${esc(cat.name)}</b></div>
      <div class="kv"><span>На складе</span><b>${q}</b></div>
      ${actions}`);
  }

  async function buyItem(id) {
    const it = catalog.items.find((i) => i.id === id);
    try {
      state = await api(`/items/${id}/buy`, { method: "POST", body: JSON.stringify({ qty: buyQty }) });
      syncedAt = Date.now();
      renderAll();
      bumpCurrency(it.price.currency);
      toast(`Куплено: ${it.name} ×${state.result.qty} за ${fmt(state.result.cost_amount)} ${curName(state.result.cost_currency)}`);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      openItem(id);
    } catch (e) { toast(e.message, true); }
  }

  async function useItem(id) {
    try {
      state = await api(`/items/${id}/use`, { method: "POST" });
      syncedAt = Date.now();
      renderAll();
      const r = state.result || {};
      if (r.crafted) {
        toast(`Получен: ${r.name}!`);
        if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
        openItem(r.crafted);
      } else { closeSheet(); toast("Готово"); }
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


  // ---------- профиль и ник ----------
  const PG = () => (catalog && catalog.progression) || {};
  const avatarDef = (id) => (PG().avatars || []).find((a) => a.id === id);
  function avaImg(id, cls = "") {
    const a = avatarDef(id);
    return a ? `<img class="ava-img ${cls}" src="${esc(a.image)}" alt="">` : `<span class="ava-img ${cls} ava-ph">★</span>`;
  }
  const xpInt = (v) => Math.floor(Number(v) || 0).toLocaleString("ru-RU");
  let shownLevel = null;
  function renderProfile() {
    const p = state && state.profile;
    if (!p) return;
    const nick = p.nickname || "Без ника";
    $("#nick-text").textContent = nick;
    $(".nick-ava").innerHTML = avatarDef(p.avatar) ? avaImg(p.avatar) : esc((p.nickname || "?").trim().charAt(0).toUpperCase());
    $("#nick-lvl").textContent = `УР. ${p.level || 0}`;
    $("#btn-admin").classList.toggle("hidden", !p.is_admin);
    if (shownLevel !== null && (p.level || 0) > shownLevel) toast(`🎉 Новый уровень: ${p.level}!`);
    shownLevel = p.level || 0;
    if (p.needs_nickname && $("#nick-modal").classList.contains("hidden")) openNick(true);
    // не перерисовывать кабинет, пока игрок вводит код
    if (!$("#profile").classList.contains("hidden") && document.activeElement !== $("#bonus-input")) renderCabinet();
  }

  // ---------- личный кабинет ----------
  function xpRules() {
    const src = PG().xp_sources || {};
    return Object.entries(src).map(([cur, r]) => {
      const c = catalog.currencies.find((x) => x.id === cur);
      return `<span class="xp-rule">${icon(c && c.image)} ${r.per} ${esc(c ? c.name : cur)} = <b>${r.xp} XP</b></span>`;
    }).join("");
  }
  function renderCabinet() {
    const p = state.profile;
    const need = p.xp_for_next != null ? Number(p.xp_for_next) : null;
    const pct = need ? Math.min(100, Math.max(0, Number(p.xp_in_level) / need * 100)) : 100;
    const reg = p.registered_at ? new Date(p.registered_at).toLocaleDateString("ru-RU") : "—";
    $("#profile-body").innerHTML = `
      <div class="pf-card frame">
        <button class="pf-ava" id="pf-ava" aria-label="Сменить аватар">${avaImg(p.avatar)}<span class="pf-ava-edit">✎</span></button>
        <div class="pf-main">
          <button class="pf-nick" id="pf-nick"><span>${esc(p.nickname || "Без ника")}</span> <i>✎</i></button>
          <button class="pf-id" data-copy="${esc(p.tg_id)}">ID: <b>${esc(p.tg_id)}</b> <i>⧉</i></button>
          <div class="pf-reg">В игре с ${reg}</div>
        </div>
      </div>

      <div class="pf-lvl frame">
        <div class="pf-lvl-top">
          <div class="pf-badge"><small>УРОВЕНЬ</small><b>${p.level || 0}</b></div>
          <div class="pf-lvl-info">
            <div class="pf-xp-line"><span>Опыт</span><b>${need ? `${xpInt(p.xp_in_level)} / ${xpInt(need)} XP` : "максимум"}</b></div>
            <div class="xpbar"><i style="width:${pct.toFixed(1)}%"></i></div>
            <div class="pf-xp-sub">${need ? `До ${(p.level || 0) + 1} уровня: ${Math.ceil(need - Number(p.xp_in_level)).toLocaleString("ru-RU")} XP` : ""} · всего ${xpInt(p.xp)} XP</div>
          </div>
        </div>
        <div class="xp-rules">${xpRules()}</div>
      </div>

      <div class="pf-ref frame">
        <div class="pf-sec">👥 ПРИГЛАШАЙ ДРУЗЕЙ</div>
        ${p.ref_link ? `
          <button class="pf-link" data-copy="${esc(p.ref_link)}"><span>${esc(p.ref_link)}</span><i>⧉</i></button>
          <div class="two"><button class="btn" data-copy="${esc(p.ref_link)}">КОПИРОВАТЬ</button><button class="btn" id="pf-share">ПОДЕЛИТЬСЯ</button></div>`
        : `<div class="empty-msg">Ссылка появится, когда игра открыта через Telegram-бота</div>`}
        <div class="pf-stats">
          <div><b>${p.invited || 0}</b><small>приглашено</small></div>
          ${p.referred_by ? `<div><b class="sm">${esc(p.referred_by)}</b><small>вас пригласил</small></div>` : ""}
        </div>
        <div class="btn-note">Друг засчитывается один раз — когда впервые запускает бота по вашей ссылке.</div>
      </div>

      <div class="pf-bonus frame">
        <div class="pf-sec">🎁 АКТИВАЦИЯ БОНУС-КОДА</div>
        <input id="bonus-input" class="inp bonus-inp" maxlength="32" autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="Введите бонус-код" value="${esc(bonusDraft)}">
        <button class="btn block" id="bonus-go">АКТИВИРОВАТЬ</button>
      </div>

      <button class="btn block pf-rating" id="pf-rating">🏆 РЕЙТИНГ ИГРОКОВ</button>`;
  }
  // ---------- бонус-коды ----------
  let bonusDraft = "";
  function rewardInfo(r) {
    if (r.currency) {
      const c = catalog.currencies.find((x) => x.id === r.currency);
      return { image: c && c.image, text: `${fmt(r.amount)} ${c ? c.name : r.currency}` };
    }
    if (r.item) {
      const it = catalog.items.find((x) => x.id === r.item);
      return { image: it && it.image, text: `${it ? it.name : r.item} ×${r.qty}` };
    }
    return { image: null, xp: true, text: `${fmt(r.xp)} XP опыта` };
  }
  const rewardText = (rs) => (rs || []).map((r) => rewardInfo(r).text).join(", ");
  async function activateBonus() {
    const inp = $("#bonus-input"), btn = $("#bonus-go");
    const code = (inp.value || "").trim();
    if (!code) return toast("Введите бонус-код", true);
    if (btn.disabled) return;           // защита от двойного нажатия (сервер тоже не начислит дважды)
    btn.disabled = true; btn.textContent = "ПРОВЕРЯЕМ…";
    try {
      const prev = state;
      state = await api("/bonus/activate", { method: "POST", body: JSON.stringify({ code }) });
      syncedAt = Date.now();
      bonusDraft = "";
      const b = state.result.bonus;
      $("#bonus-msg").textContent = b.message;
      $("#bonus-rewards").innerHTML = b.rewards.map((r) => {
        const i = rewardInfo(r);
        return `<div class="bonus-rw">${i.xp ? `<span class="xp-ic">XP</span>` : icon(i.image)}<span>${esc(i.text)}</span></div>`;
      }).join("");
      $("#bonus-modal").classList.remove("hidden");
      inp.blur();
      renderAll(); renderCabinet();
      for (const c of catalog.currencies)
        if (Number(state.balances[c.id]) > Number(prev.balances[c.id]) + 0.001) bumpCurrency(c.id);
    } catch (e) {
      toast(e.message, true);
      btn.disabled = false; btn.textContent = "АКТИВИРОВАТЬ";
    }
  }

  function openProfile() {
    if (!state || !state.profile) return;
    renderCabinet();
    $("#profile").classList.remove("hidden");
  }
  function openAvatars() {
    const p = state.profile;
    $("#ava-grid").innerHTML = (PG().avatars || []).map((a) => {
      const locked = (p.level || 0) < (a.min_level || 0);
      return `<button class="ava-opt ${a.id === p.avatar ? "on" : ""} ${locked ? "locked" : ""}" data-ava="${esc(a.id)}" ${locked ? "disabled" : ""}>
        ${avaImg(a.id)}<span>${locked ? `🔒 ур. ${a.min_level}` : esc(a.name || "")}</span></button>`;
    }).join("");
    $("#ava-modal").classList.remove("hidden");
  }
  async function pickAvatar(id) {
    if (id === state.profile.avatar) { $("#ava-modal").classList.add("hidden"); return; }
    try {
      state = await api("/profile/avatar", { method: "POST", body: JSON.stringify({ avatar: id }) });
      syncedAt = Date.now();
      $("#ava-modal").classList.add("hidden");
      renderAll();
      toast("Аватар установлен");
    } catch (e) { toast(e.message, true); }
  }
  async function copyText(t) {
    let ok = false;
    try { await navigator.clipboard.writeText(t); ok = true; } catch (_) {
      const ta = document.createElement("textarea"); ta.value = t; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { ok = document.execCommand("copy"); } catch (_) {}
      ta.remove();
    }
    toast(ok ? "Скопировано" : "Не удалось скопировать", !ok);
  }
  function shareRef() {
    const link = state.profile.ref_link;
    if (!link) return;
    openUrl(`https://t.me/share/url?url=${encodeURIComponent(link)}&text=${encodeURIComponent("Залетай в ангар — собирай танки и контейнеры! 🎮")}`);
  }

  // ---------- рейтинг: рефералы и фанаты ----------
  let ratingTab = "ref";
  function rrow(r) {
    const medal = { 1: "🥇", 2: "🥈", 3: "🥉" }[r.rank];
    let val;
    if (r.amount !== undefined) {
      const c = catalog.currencies.find((x) => x.id === (topCurrency || "fan"));
      val = `${fmt(r.amount, 2)} ${icon(c && c.image)}`;
    } else val = `${r.invited} <small>👥</small>`;
    return `<div class="lrow rrow frame ${r.me ? "me" : ""} ${r.rank <= 3 ? "p" + r.rank : ""}">
      <span class="r ${medal ? "medal" : ""}">${medal || r.rank}</span>
      ${avaImg(r.avatar, "sm")}
      <span class="n ${r.has_nickname ? "" : "none"}">${esc(r.nickname)}${r.me ? " · вы" : ""}<small>ур. ${r.level || 0}</small></span>
      <span class="a">${val}</span>
    </div>`;
  }
  async function openRating(tab) {
    if (tab) ratingTab = tab;
    document.querySelectorAll("[data-rtab]").forEach((b) => b.classList.toggle("on", b.dataset.rtab === ratingTab));
    $("#rating").classList.remove("hidden");
    $("#rating-list").innerHTML = `<div class="empty-msg">Загрузка…</div>`;
    $("#rating-me").classList.add("hidden");
    $("#rating-sub").textContent = "";
    const want = ratingTab;
    try {
      const d = want === "ref" ? await api("/rating") : await api("/leaderboard");
      if (want !== ratingTab) return;   // пока грузилось, переключили вкладку
      if (want === "fan") topCurrency = d.currency;
      $("#rating-sub").textContent = want === "ref"
        ? `По количеству приглашённых друзей · игроков: ${d.total}`
        : `По количеству монет ${curName(d.currency)} · игроков: ${d.total}`;
      $("#rating-list").innerHTML = d.top.length ? d.top.map(rrow).join("")
        : `<div class="empty-msg">${want === "ref" ? "Пока никто никого не пригласил.<br>Твоя ссылка — в личном кабинете!" : "Пока пусто"}</div>`;
      const inTop = d.top.some((r) => r.me);
      $("#rating-me").classList.toggle("hidden", !d.me || inTop);
      if (d.me && !inTop) $("#rating-me").innerHTML = rrow(d.me);
    } catch (e) { toast(e.message, true); }
  }

  let nickForced = false;
  function openNick(force = false) {
    nickForced = force;
    const p = state.profile || {};
    $("#nick-input").value = p.nickname || (p.tg_username || "").slice(0, 20);
    $("#nick-err").textContent = "";
    $("#nick-cancel").classList.toggle("hidden", force);
    $("#nick-modal").classList.remove("hidden");
    setTimeout(() => $("#nick-input").focus(), 50);
  }

  async function saveNick() {
    const btn = $("#nick-save");
    btn.disabled = true;
    try {
      state = await api("/profile/nickname", { method: "POST", body: JSON.stringify({ nickname: $("#nick-input").value }) });
      syncedAt = Date.now();
      $("#nick-modal").classList.add("hidden");
      renderAll();
      toast(`Ник сохранён: ${state.profile.nickname}`);
    } catch (e) {
      $("#nick-err").textContent = e.message;
    } finally { btn.disabled = false; }
  }

  // ---------- админ-панель ----------
  const ago = (iso) => {
    if (!iso) return "не заходил";
    const m = Math.round((Date.now() - new Date(iso)) / 60000);
    if (m < 1) return "сейчас";
    if (m < 60) return `${m} мин назад`;
    if (m < 1440) return `${Math.round(m / 60)} ч назад`;
    return new Date(iso).toLocaleDateString("ru-RU");
  };
  const dt = (iso) => new Date(iso).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });

  let adminTimer = null, adminPlayer = null, playersSort = "recent";
  const donLabel = (d) => !d ? "" : [d.uah ? `${fmt(d.uah)} грн` : "", d.stars ? `${fmt(d.stars)} ⭐` : ""].filter(Boolean).join(" · ");
  function openAdmin() {
    $("#admin").classList.remove("hidden");
    loadAnnouncements();
    loadBonus();
    loadAdminDonations();
    loadAdminOrders();
    loadAdminClaims();
    loadAdminStreams();
    loadPlayers($("#admin-q").value);
  }

  async function loadPlayers(q) {
    try {
      const d = await api(`/admin/players?q=${encodeURIComponent(q || "")}&sort=${playersSort}`);
      $("#admin-total").textContent = `Игроков всего: ${d.total}${q ? ` · найдено: ${d.players.length}` : ""}`;
      const me = state.profile.id;
      $("#admin-list").innerHTML = d.players.length ? d.players.map((p) => `
        <button class="prow frame ${p.id === me ? "me" : ""}" data-player="${esc(p.id)}">
          <span class="n ${p.nickname ? "" : "none"}">${esc(p.nickname || "без ника")}${p.id === me ? " · вы" : ""}</span>
          <span class="b">${catalog.currencies.map((c) => `${esc(c.name)} <b>${fmt(p.balances[c.id] || 0)}</b>`).join("<br>")}</span>
          <span class="sub">${p.tg_username ? "@" + esc(p.tg_username) + " · " : ""}${esc(p.first_name || "")} ${esc(p.id)}</span>
          <span class="sub">${ago(p.last_seen_at)}${donLabel(p.donated) ? ` · <b class="don">💰 ${donLabel(p.donated)}</b>` : ""}</span>
        </button>`).join("") : `<div class="empty-msg">Никого не найдено</div>`;
    } catch (e) { toast(e.message, true); }
  }

  function assetOptions(selected) {
    const opt = (id, name) => `<option value="${esc(id)}" ${id === selected ? "selected" : ""}>${esc(name)}</option>`;
    let html = `<optgroup label="Валюты">${catalog.currencies.map((c) => opt(c.id, c.name)).join("")}</optgroup>`;
    const cats = [...catalog.item_categories].sort((a, b) => (b.id === "containers") - (a.id === "containers"));
    for (const cat of cats) {
      const items = catalog.items.filter((i) => i.category === cat.id);
      if (items.length) html += `<optgroup label="${esc(cat.name)}">${items.map((i) => opt(i.id, i.name)).join("")}</optgroup>`;
    }
    return html;
  }

  async function openPlayer(pid, keepAsset) {
    try {
      const d = await api(`/admin/players/${encodeURIComponent(pid)}`);
      adminPlayer = d;
      const p = d.player;
      const inv = catalog.items.filter((i) => (d.inventory[i.id] || 0) > 0);
      const cur = catalog.currencies.map((c) => `<div>${icon(c.image)}${esc(c.name)}<b>${fmt(d.balances[c.id], 4)}</b></div>`).join("");
      openSheet(`
        <h3>${esc(p.nickname || "без ника")}${p.id === state.profile.id ? " · вы" : ""}</h3>
        <div class="btn-note">${p.tg_username ? "@" + esc(p.tg_username) + " · " : ""}${esc(p.first_name || "")} · ${esc(p.id)}</div>
        <div class="btn-note">В игре с ${dt(p.created_at)} · ${ago(p.last_seen_at)}</div>

        <div class="subtitle">БАЛАНС</div>
        <div class="bal-grid">${cur}</div>

        <div class="subtitle">ДОНАТ</div>
        <div class="don-total frame"><span>Всего</span><b>${donLabel(d.donated) || "0 грн"}</b></div>
        ${(d.donations || []).slice(0, 15).map((h) => `<div class="hist"><span>${h.uah ? fmt(h.uah) + " грн" : fmt(h.stars) + " ⭐"} · ${esc(h.note)}
          ${h.kind === "manual" ? `<button class="chip danger mini-x" data-deldon="${h.id}">✕</button>` : ""}</span><span>${dt(h.at)}</span></div>`).join("")}
        <div class="don-add">
          <input id="don-uah" class="inp" inputmode="numeric" placeholder="Сумма, грн">
          <input id="don-note" class="inp" maxlength="200" placeholder="Комментарий (необязательно)">
          <button class="btn" id="don-add">＋ ЗАПИСАТЬ ДОНАТ</button>
        </div>

        <div class="subtitle">ВАЛЮТЫ И ПРЕДМЕТЫ</div>
        <div class="grant">
          <div class="chips">${catalog.currencies.map((c) => `<button class="chip pick" data-pick="${c.id}">🪙 ${esc(c.name)}</button>`).join("")}</div>
          <div class="chips">${catalog.items.filter((i) => i.category === "containers").map((i) =>
            `<button class="chip pick" data-pick="${i.id}">📦 ${esc(i.name.replace("Контейнер ", ""))}</button>`).join("")}</div>
          <select id="g-asset" class="inp">${assetOptions(keepAsset || "line")}</select>
          <div class="kv g-have"><span>Сейчас у игрока</span><b id="g-have">—</b></div>
          <input id="g-amount" class="inp" inputmode="decimal" placeholder="Количество" value="">
          <div class="chips">${[1, 5, 10, 50, 100, 1000].map((n) => `<button class="chip" data-amt="${n}">+${n}</button>`).join("")}
            <button class="chip" data-amtclear="1">✕</button></div>
          <div class="two">
            <button class="btn" data-grant="1">＋ НАЧИСЛИТЬ</button>
            <button class="btn red" data-grant="-1">− СПИСАТЬ</button>
          </div>
          <button class="btn red block" data-grantall="1">СПИСАТЬ ВСЁ</button>
        </div>

        <div class="subtitle">ТАНКИ</div>
        ${catalog.tanks.map((td) => { const t = d.tanks.find((x) => x.tank_id === td.id); return `
          <div class="kv adm-tank"><span>${esc(td.name)}</span>
            ${t ? `<b>ур. ${t.level} · ${fmt(t.income_per_day)}/сут</b><button class="chip danger" data-taketank="${td.id}">забрать</button>`
                : `<b class="muted">нет</b><button class="chip ok" data-givetank="${td.id}">выдать</button>`}
          </div>`; }).join("")}

        <div class="subtitle">ПРОПУСКИ</div>
        ${(d.passes || []).map((ps) => { const pd = (catalog.passes || []).find((x) => x.id === ps.id) || { name: ps.id, rewards: [] }; return `
          <div class="kv adm-tank"><span>${esc(pd.name)}</span>
            ${ps.owned ? `<b>получено ${ps.claimed}/${pd.rewards.length}</b><button class="chip danger" data-revokepass="${ps.id}">отозвать</button>`
                       : `<b class="muted">нет</b><button class="chip ok" data-givepass="${ps.id}">выдать</button>`}
          </div>`; }).join("")}

        <div class="subtitle">СКЛАД</div>
        ${inv.length ? inv.map((i) => `<button class="kv link-row" data-pick="${i.id}"><span>${esc(i.name)}</span><b>×${d.inventory[i.id]}</b></button>`).join("") : `<div class="btn-note">Пусто</div>`}

        <div class="subtitle">НИК</div>
        <div class="rename"><input id="g-nick" class="inp" maxlength="20" value="${esc(p.nickname || "")}" placeholder="Новый ник"><button class="btn" id="g-rename">ОК</button></div>
        ${d.nickname_history.length ? `<div class="subtitle">ИСТОРИЯ НИКОВ</div>` + d.nickname_history.map((h) =>
          `<div class="hist"><span>${esc(h.old || "—")} → <b>${esc(h.new)}</b>${h.by.startsWith("admin") ? " (админ)" : ""}</span><span>${dt(h.at)}</span></div>`).join("") : ""}
      `);
      $("#g-asset").addEventListener("change", updHave);
      updHave();
    } catch (e) { toast(e.message, true); }
  }

  function haveOf(asset) {
    const d = adminPlayer;
    return catalog.currencies.some((c) => c.id === asset) ? Number(d.balances[asset] || 0) : Number(d.inventory[asset] || 0);
  }
  function updHave() {
    const a = $("#g-asset").value;
    const isCur = catalog.currencies.some((c) => c.id === a);
    $("#g-have").textContent = isCur ? fmt(haveOf(a), 4) : `×${haveOf(a)}`;
  }
  async function adminGrantAll() {
    const asset = $("#g-asset").value, have = haveOf(asset);
    if (!(have > 0)) return toast("У игрока этого нет", true);
    const name = (catalog.currencies.find((c) => c.id === asset) || catalog.items.find((i) => i.id === asset)).name;
    if (!(await ask(`Списать всё: ${fmt(have, 4)} ${name}?`))) return;
    $("#g-amount").value = String(adminPlayer.balances[asset] !== undefined && catalog.currencies.some((c) => c.id === asset) ? adminPlayer.balances[asset] : have);
    return adminGrant(-1, true);
  }
  async function adminTank(tankId, give) {
    const pid = adminPlayer.player.id, td = catalog.tanks.find((t) => t.id === tankId);
    if (!(await ask(give ? `Выдать танк ${td.name}?` : `Забрать танк ${td.name}? Его уровень и история улучшений удалятся.`))) return;
    try {
      await api(`/admin/players/${encodeURIComponent(pid)}/tank/${give ? "give" : "take"}`, { method: "POST", body: JSON.stringify({ tank_id: tankId }) });
      toast(give ? `Танк ${td.name} выдан` : `Танк ${td.name} забран`);
      await openPlayer(pid);
      if (pid === state.profile.id) await sync();
    } catch (e) { toast(e.message, true); }
  }
  async function revokePass(passId) {
    const pid = adminPlayer.player.id;
    if (!(await ask("Отозвать пропуск? Уже полученные награды останутся у игрока."))) return;
    try {
      await api(`/admin/players/${encodeURIComponent(pid)}/pass/revoke`, { method: "POST", body: JSON.stringify({ pass_id: passId }) });
      toast("Пропуск отозван");
      await openPlayer(pid);
      if (pid === state.profile.id) await sync();
    } catch (e) { toast(e.message, true); }
  }

  async function adminGrant(sign, skipAsk) {
    const asset = $("#g-asset").value;
    const raw = ($("#g-amount").value || "").replace(",", ".").trim();
    const n = Number(raw);
    if (!raw || !isFinite(n) || n <= 0) return toast("Введите количество больше 0", true);
    const pid = adminPlayer.player.id;
    if (sign < 0 && !skipAsk) {
      const nm = (catalog.currencies.find((c) => c.id === asset) || catalog.items.find((i) => i.id === asset)).name;
      if (!(await ask(`Списать ${raw} ${nm} у игрока ${adminPlayer.player.nickname || pid}?`))) return;
    }
    try {
      await api("/admin/grant", { method: "POST", body: JSON.stringify({ player_id: pid, asset, amount: (sign < 0 ? "-" : "") + raw }) });
      const name = (catalog.currencies.find((c) => c.id === asset) || catalog.items.find((i) => i.id === asset)).name;
      toast(`${sign > 0 ? "Начислено" : "Списано"}: ${raw} ${name} → ${adminPlayer.player.nickname || pid}`);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      await openPlayer(pid, asset);
      if (pid === state.profile.id) await sync();
      loadPlayers($("#admin-q").value);
    } catch (e) { toast(e.message, true); }
  }

  async function givePass(passId) {
    const pid = adminPlayer.player.id;
    if (!(await ask("Выдать пропуск бесплатно этому игроку?"))) return;
    try {
      await api(`/admin/players/${encodeURIComponent(pid)}/pass`, { method: "POST", body: JSON.stringify({ pass_id: passId }) });
      toast("Пропуск выдан");
      await openPlayer(pid);
      if (pid === state.profile.id) await sync();
    } catch (e) { toast(e.message, true); }
  }

  async function adminRename() {
    const pid = adminPlayer.player.id;
    try {
      await api(`/admin/players/${encodeURIComponent(pid)}/nickname`, { method: "POST", body: JSON.stringify({ nickname: $("#g-nick").value }) });
      toast("Ник изменён");
      await openPlayer(pid);
      if (pid === state.profile.id) await sync();
      loadPlayers($("#admin-q").value);
    } catch (e) { toast(e.message, true); }
  }


  // ---------- лидерборд ----------
  let topCurrency = null;
  function lrow(r) {
    const medal = { 1: "🥇", 2: "🥈", 3: "🥉" }[r.rank];
    const line = catalog.currencies.find((c) => c.id === (topCurrency || "line"));
    return `<div class="lrow frame ${r.me ? "me" : ""} ${r.rank <= 3 ? "p" + r.rank : ""}">
      <span class="r ${medal ? "medal" : ""}">${medal || r.rank}</span>
      <span class="n ${r.has_nickname ? "" : "none"}">${esc(r.nickname)}${r.me ? " · вы" : ""}</span>
      <span class="a">${fmt(r.amount, 2)} ${icon(line && line.image)}</span>
    </div>`;
  }
  async function openTop() {
    $("#top").classList.remove("hidden");
    $("#top-list").innerHTML = `<div class="empty-msg">Загрузка…</div>`;
    try {
      const d = await api("/leaderboard");
      topCurrency = d.currency;
      $("#top-title").textContent = `ТОП ${curName(d.currency)}`;
      $("#top-sub").textContent = `Игроков в рейтинге: ${d.total}`;
      $("#top-list").innerHTML = d.top.length ? d.top.map(lrow).join("") : `<div class="empty-msg">Пока пусто</div>`;
      const inTop = d.top.some((r) => r.me);
      $("#top-me").classList.toggle("hidden", !d.me || inTop);
      if (d.me && !inTop) $("#top-me").innerHTML = lrow(d.me);
    } catch (e) { toast(e.message, true); }
  }


  // ---------- контейнеры: содержимое и рулетка как в CS2 ----------
  const RARITY = { common: "#5e98d9", blue: "#4b69ff", purple: "#8847ff", pink: "#d32ce6", red: "#eb4b4b", gold: "#e4ae39" };
  const RARITY_W = { common: 40, blue: 25, purple: 18, pink: 9, red: 5, gold: 1.5 };   // только для «декоративных» тайлов ленты
  const rarity = (r) => RARITY[r] || RARITY.common;
  const fmtChance = (c) => `${Number(c).toLocaleString("ru-RU", { maximumFractionDigits: 2 })}%`;
  function dropInfo(d, amount) {
    if (d.tank) {
      const t = catalog.tanks.find((x) => x.id === d.tank);
      return { image: t.image, label: `Танк «${t.name}»` };
    }
    if (d.item) {
      const it = catalog.items.find((i) => i.id === d.item);
      return { image: it.image, label: (Number(d.qty) > 1 ? `${d.qty} × ` : "") + it.name };
    }
    const c = catalog.currencies.find((x) => x.id === d.currency);
    const amt = amount || d.amount;
    return { image: c.image, label: `${amt ? fmt(amt) : `${d.min}–${d.max}`} ${c.name}` };
  }
  function pickWeighted(drops) {
    const w = drops.map((d) => RARITY_W[d.rarity] || 10);
    let x = Math.random() * w.reduce((a, b) => a + b, 0);
    for (let i = 0; i < drops.length; i++) { if ((x -= w[i]) < 0) return drops[i]; }
    return drops[drops.length - 1];
  }
  function tileHtml(d, amount, win) {
    const x = dropInfo(d, amount);
    return `<div class="ctile ${win ? "is-win" : ""}" style="--rc:${rarity(d.rarity)}">${icon(x.image)}<div class="cn">${esc(x.label)}</div></div>`;
  }

  let caseBusy = false, caseFinish = null;
  async function openCase(id) {
    const itc = catalog.items.find((i) => i.id === id);
    if (itc.use.drops.every((d) => d.tank)) return openReveal(id);
    if (caseBusy) return;
    caseBusy = true;
    const it = catalog.items.find((i) => i.id === id);
    let res;
    try {
      res = await api(`/items/${id}/use`, { method: "POST" });   // результат решает сервер
    } catch (e) { caseBusy = false; return toast(e.message, true); }
    const r = res.result, drops = it.use.drops, win = drops[r.drop_index];
    closeSheet();

    const N = 60, WIN = 50, STEP = 110;
    const tiles = [];
    for (let i = 0; i < N; i++) tiles.push(i === WIN ? tileHtml(win, r.reward.amount, true) : tileHtml(pickWeighted(drops)));
    $("#case-title").textContent = it.name.toUpperCase();
    const strip = $("#case-strip");
    strip.style.transition = "none"; strip.style.transform = "translateX(0)";
    strip.innerHTML = tiles.join("");
    $("#case-result").classList.add("hidden");
    $("#case-skip").classList.remove("hidden");
    $("#case").classList.remove("hidden");

    const vw = $(".case-view").clientWidth;
    const jitter = (Math.random() - 0.5) * (104 - 20);
    const target = -(WIN * STEP + 52 - vw / 2 + jitter);
    let lastIdx = -1, raf = 0, done = false;
    const tick = () => {
      const m = new DOMMatrixReadOnly(getComputedStyle(strip).transform);
      const idx = Math.floor((-m.m41 + vw / 2) / STEP);
      if (idx !== lastIdx) { lastIdx = idx; if (tg && tg.HapticFeedback) tg.HapticFeedback.selectionChanged(); }
      if (!done) raf = requestAnimationFrame(tick);
    };

    caseFinish = () => {
      if (done) return; done = true; cancelAnimationFrame(raf);
      strip.style.transition = "none"; strip.style.transform = `translateX(${target}px)`;
      strip.querySelector(".is-win").classList.add("win");
      $("#case-skip").classList.add("hidden");
      state = res; syncedAt = Date.now(); renderAll();
      if (r.reward.kind === "currency") bumpCurrency(r.reward.id);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      if ((r.bonus || []).length) setTimeout(() => toast(`🎅 +${r.bonus[0].qty} ${r.bonus[0].name} — уже на складе!`), 600);
      const x = dropInfo(win, r.reward.amount);
      $("#case-result").style.setProperty("--rc", rarity(win.rarity));
      $("#case-result").innerHTML = `
        <div class="big">+${esc(x.label)}</div>
        <div class="sub">Осталось контейнеров: ${r.left}</div>
        ${(r.bonus || []).map((b) => `<div class="bonus">🎅 Шкала заполнена: +${b.qty} ${esc(b.name)}!</div>`).join("")}
        <div class="two">
          <button class="btn" id="case-close">ЗАБРАТЬ</button>
          <button class="btn" id="case-again" ${r.left > 0 ? "" : "disabled"}>ОТКРЫТЬ ЕЩЁ</button>
        </div>`;
      $("#case-result").classList.remove("hidden");
      $("#case-close").onclick = () => { $("#case").classList.add("hidden"); openItem(id); };
      $("#case-again").onclick = () => openCase(id);
      caseBusy = false;
    };

    requestAnimationFrame(() => requestAnimationFrame(() => {
      strip.style.transition = "transform 6.2s cubic-bezier(.08,.62,.1,1)";
      strip.style.transform = `translateX(${target}px)`;
      raf = requestAnimationFrame(tick);
    }));
    strip.addEventListener("transitionend", caseFinish, { once: true });
  }


  // ---------- стримы ----------
  function openUrl(url) {
    // ссылки на Telegram (бот, чат, канал) открываем внутри Telegram, иначе iOS уводит во внешний браузер
    if (/^https:\/\/t\.me\//.test(url) && tg && tg.openTelegramLink && tg.initData) return tg.openTelegramLink(url);
    if (/^tg:\/\//.test(url)) { window.location.href = url; return; }
    if (tg && tg.openLink && tg.initData) tg.openLink(url, { try_instant_view: false }); else window.open(url, "_blank");
  }
  function streamCard(st) {
    return `<div class="stream frame ${st.live ? "live" : ""}">
      ${icon(st.image, "s-pic")}
      <div class="s-body">
        <div class="s-name">${esc(st.name)} ${st.live ? `<span class="live-badge">● В ЭФИРЕ</span>` : ""}</div>
        <div class="btn-note">${esc(st.platform)} · ${esc(st.handle || "")}</div>
        <button class="btn" data-url="${esc(st.url)}">${st.live ? "📺 СМОТРЕТЬ СТРИМ" : "ОТКРЫТЬ КАНАЛ"}</button>
      </div></div>`;
  }
  async function openStreams() {
    $("#streams").classList.remove("hidden");
    try {
      const d = await api("/streams");
      const live = d.streams.some((x) => x.live);
      $("#streams-note").textContent = live ? "Идёт стрим! Смотри, делай актив и получай призы в игре 🎁"
        : "Когда начнётся стрим, бот пришлёт уведомление.";
      $("#streams-list").innerHTML = d.streams.map(streamCard).join("");
      $("#btn-streams").classList.toggle("is-live", live);
    } catch (e) { toast(e.message, true); }
  }
  async function checkLive() {
    try { const d = await api("/streams"); $("#btn-streams").classList.toggle("is-live", d.streams.some((x) => x.live)); } catch (_) {}
  }

  const ask = (text) => new Promise((res) => {
    if (tg && tg.showConfirm && tg.initData) tg.showConfirm(text, (ok) => res(!!ok)); else res(window.confirm(text));
  });

  // админ: управление стримом и рассылкой
  let streamPoll = null;
  async function loadAdminStreams() {
    try { renderAdminStreams(await api("/admin/streams")); } catch (e) { toast(e.message, true); }
  }
  function renderAdminStreams(d) {
    clearTimeout(streamPoll);
    $("#admin-streams").innerHTML = d.streams.map((st) => {
      const b = st.last_broadcast;
      const prog = b ? `Рассылка ${b.status === "sending" ? "идёт" : b.status === "done" ? "завершена" : "прервана"}: отправлено ${b.sent} из ${b.total}${b.failed ? `, не доставлено ${b.failed}` : ""}` : "Рассылок ещё не было";
      if (b && b.status === "sending") streamPoll = setTimeout(loadAdminStreams, 2000);
      return `<div class="adm-stream frame">
        <div class="s-name">📺 ${esc(st.name)} ${st.live ? `<span class="live-badge">● В ЭФИРЕ</span>` : `<span class="btn-note">не в эфире</span>`}</div>
        <textarea id="live-text-${st.id}" class="inp" rows="3">${esc(st.live_message)}</textarea>
        <label class="chk"><input type="checkbox" id="live-notify-${st.id}" checked> Разослать в бота (получателей: ${d.recipients})</label>
        <div class="two">
          <button class="btn red" data-live="${st.id}">🔴 СТРИМ НАЧАЛСЯ</button>
          <button class="btn" data-end="${st.id}" ${st.live ? "" : "disabled"}>⏹ ЗАВЕРШИТЬ</button>
        </div>
        <div class="btn-note">${prog}${d.bot_enabled ? "" : " · BOT_TOKEN не задан"}</div>
      </div>`;
    }).join("");
  }
  async function streamLive(id) {
    const notify = $(`#live-notify-${id}`).checked;
    if (notify && !(await ask("Отправить уведомление о стриме всем игрокам?"))) return;
    try {
      renderAdminStreams(await api(`/admin/streams/${id}/live`, { method: "POST",
        body: JSON.stringify({ text: $(`#live-text-${id}`).value, notify }) }));
      toast(notify ? "Стрим запущен, рассылка началась" : "Стрим отмечен как идущий");
      checkLive();
    } catch (e) { toast(e.message, true); }
  }
  async function streamEnd(id) {
    try { renderAdminStreams(await api(`/admin/streams/${id}/end`, { method: "POST" })); toast("Стрим завершён"); checkLive(); }
    catch (e) { toast(e.message, true); }
  }


  // ---------- заявки на призы (Пас) ----------
  const CLAIM_ST = { pending: "⏳ ждёт выдачи", done: "✅ выдан", rejected: "↩ отклонён, сертификат возвращён" };
  async function loadMyClaims(itemId) {
    try {
      const d = await api("/claims");
      const rows = d.claims.filter((c) => c.item_id === itemId);
      const box = $("#claims-box");
      if (!box) return;
      box.innerHTML = (d.support_url ? `<div style="height:8px"></div><button class="btn block" data-url="${esc(d.support_url)}">💬 НАПИСАТЬ В ПОДДЕРЖКУ</button>` : "")
        + (rows.length ? `<div class="subtitle">МОИ ЗАЯВКИ</div>` + rows.map((c) =>
          `<div class="hist"><span>#${c.id} · ${CLAIM_ST[c.status]}${c.admin_note ? ` · ${esc(c.admin_note)}` : ""}</span><span>${dt(c.created_at)}</span></div>`).join("") : "");
    } catch (_) {}
  }
  async function createClaim(itemId) {
    const it = catalog.items.find((i) => i.id === itemId);
    if (!(await ask(`Отправить заявку на «${it.name}»? Сертификат спишется со склада, админ свяжется с вами.`))) return;
    try {
      const r = await api("/claims", { method: "POST", body: JSON.stringify({ item_id: itemId, note: ($("#claim-note") || {}).value || null }) });
      toast(`Заявка #${r.claim.id} отправлена. Админ напишет вам в Telegram`);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      await sync();
      openItem(itemId);
    } catch (e) { toast(e.message, true); }
  }

  // админ: список заявок
  let claimsFilter = "pending";
  async function loadAdminClaims() {
    try {
      const d = await api(`/admin/claims?status=${claimsFilter}`);
      window.__claimsPending = d.pending;
      updateAdminBadge();
      $("#admin-claims").innerHTML = `
        <div class="claims-head"><span class="subtitle" style="margin:0">ЗАЯВКИ ${d.pending ? `<span class="live-badge">${d.pending}</span>` : ""}</span>
          <span class="chips">${[["pending", "ждут"], ["done", "выданы"], ["rejected", "отклонены"], ["all", "все"]].map(([k, n]) =>
            `<button class="chip ${claimsFilter === k ? "on" : ""}" data-cfilter="${k}">${n}</button>`).join("")}</span></div>
        ${d.claims.length ? d.claims.map((c) => {
          const p = c.player || {};
          const contact = p.tg_username ? `https://t.me/${p.tg_username}` : (p.id || "").startsWith("tg:") ? `tg://user?id=${p.id.slice(3)}` : "";
          return `<div class="claim frame">
            <div class="s-name">#${c.id} · ${esc(c.item_name)} <span class="btn-note">${CLAIM_ST[c.status]}</span></div>
            <div class="btn-note">${esc(p.nickname || "без ника")}${p.tg_username ? " · @" + esc(p.tg_username) : ""} · ${esc(p.id || "")} · ${dt(c.created_at)}</div>
            <div class="claim-acc">Аккаунт: <b>${esc(c.player_note || "не указан — уточните")}</b></div>
            ${c.admin_note ? `<div class="btn-note">Комментарий: ${esc(c.admin_note)}</div>` : ""}
            <div class="claim-btns">
              ${contact ? `<button class="chip" data-url="${esc(contact)}">💬 Написать</button>` : ""}
              ${c.status === "pending" ? `<button class="btn" data-cdone="${c.id}">✅ ВЫДАЛ</button><button class="btn red" data-crej="${c.id}">↩ ОТКЛОНИТЬ</button>` : ""}
            </div></div>`;
        }).join("") : `<div class="btn-note" style="padding:6px 2px">Заявок нет</div>`}`;
    } catch (e) { /* не админ */ }
  }
  async function resolveClaim(id, done) {
    if (!done && !(await ask("Отклонить заявку? Сертификат вернётся игроку."))) return;
    try {
      await api(`/admin/claims/${id}/${done ? "done" : "reject"}`, { method: "POST", body: "{}" });
      toast(done ? "Отмечено: выдан. Игроку пришло уведомление" : "Заявка отклонена, сертификат возвращён");
      loadAdminClaims();
    } catch (e) { toast(e.message, true); }
  }


  // ---------- обмен валют ----------
  function openExchange(pref) {
    const rules = catalog.exchange || [];
    if (!rules.length) return toast("Обмен пока недоступен", true);
    const r = rules.find((x) => x.from === pref) || rules[0];
    const from = catalog.currencies.find((c) => c.id === r.from), to = catalog.currencies.find((c) => c.id === r.to);
    const have = Math.floor(Number(state.balances[r.from] || 0));
    const maxAmt = Math.floor(have / r.give) * r.give;
    openSheet(`
      ${catalog.buy_url ? `<button class="btn block buy-line" id="buy-line">💎 КУПИТЬ ЛАЙНЫ ЗА ГРИВНЫ</button><div style="height:12px"></div>` : ""}
      <h3>ОБМЕН</h3>
      <p class="btn-note">${r.give} ${esc(from.name)} = ${r.get} ${esc(to.name)} · минимум ${r.min} ${esc(from.name)}</p>
      <div class="ex-box">
        <div class="ex-row"><span class="cur-l">${icon(from.image)}${esc(from.name)}</span><span class="btn-note">на балансе ${fmt(state.balances[r.from] || 0)}</span></div>
        <input id="ex-amount" class="inp" inputmode="numeric" placeholder="Сколько ${esc(from.name)} обменять" value="${maxAmt >= r.min ? maxAmt : ""}">
        <div class="chips">${[100, 500, 1000].map((n) => `<button class="chip" data-exset="${n}">${n}</button>`).join("")}
          <button class="chip" data-exset="${maxAmt}">ВСЁ (${maxAmt})</button></div>
        <div class="ex-arrow">⬇</div>
        <div class="ex-row"><span class="cur-l">${icon(to.image)}${esc(to.name)}</span><span class="ex-get" id="ex-get">0</span></div>
        <div id="ex-err" class="err-text"></div>
        <button class="btn block" id="ex-go" data-exfrom="${r.from}" data-exto="${r.to}">ОБМЕНЯТЬ</button>
      </div>`);
    const upd = () => {
      const a = parseInt($("#ex-amount").value, 10) || 0;
      $("#ex-get").textContent = fmt(Math.floor(a / r.give) * r.get);
      let err = "";
      if (a && a < r.min) err = `Минимум ${r.min}`;
      else if (a % r.give) err = `Сумма должна быть кратна ${r.give}`;
      else if (a > have) err = `Не хватает ${from.name}`;
      $("#ex-err").textContent = err;
      $("#ex-go").disabled = !a || !!err;
    };
    $("#ex-amount").addEventListener("input", upd);
    upd();
    window.__exUpd = upd;
  }
  async function doExchange(src, dst) {
    const amount = parseInt($("#ex-amount").value, 10) || 0;
    try {
      state = await api("/exchange", { method: "POST", body: JSON.stringify({ from_currency: src, to_currency: dst, amount }) });
      syncedAt = Date.now(); renderAll(); bumpCurrency(dst);
      toast(`Обменяно: ${fmt(amount)} ${curName(src)} → ${fmt(state.result.received)} ${curName(dst)}`);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      openExchange(src);
    } catch (e) { toast(e.message, true); }
  }

  // ---------- покупка Лайнов: меню приходит от бота в чат ----------
  async function buyLine() {
    try {
      const r = await api("/shop/menu", { method: "POST" });
      toast("Меню покупки отправлено в чат с ботом");
      openUrl(r.bot_url || catalog.buy_url);
    } catch (e) {
      if (catalog.buy_url) openUrl(catalog.buy_url); else toast(e.message, true);
    }
  }

  // ---------- поддержка ----------
  function openSupport() {
    const url = catalog.support_url;
    if (!url) return toast("Поддержка будет доступна после подключения бота", true);
    openUrl(url);
  }


  // ---------- PRYDE+ ----------
  const passDef = () => (catalog.passes || [])[0];
  const passSt = () => { const d = passDef(); return d && (state.passes || []).find((x) => x.id === d.id); };
  function renderPassBadge() {
    const st = passSt(), btn = $("#btn-pass");
    if (!btn) return;
    if (!passDef()) { btn.classList.add("hidden"); return; }
    const n = st && st.owned ? Math.max(0, st.available - st.claimed) : 0;
    btn.classList.toggle("has-badge", n > 0); btn.dataset.badge = n || "";
  }
  function untilText(iso) {
    const ms = new Date(iso) - Date.now();
    if (ms <= 0) return "уже доступна";
    const h = Math.floor(ms / 3600000), m = Math.floor((ms % 3600000) / 60000);
    return h ? `через ${h} ч ${m} мин` : `через ${m} мин`;
  }
  function renderPass() {
    const d = passDef(), st = passSt() || { owned: false, claimed: 0, available: 0 };
    if (!d) return;
    const n = d.rewards.length;
    const ready = st.owned ? st.available - st.claimed : 0;
    let status, action;
    if (!st.owned) {
      status = `${n} наград · первая сразу, дальше по одной в сутки`;
      action = `<button class="btn block" id="pass-buy">КУПИТЬ ЗА ${d.price_stars} ⭐</button>
        <button class="link-btn" id="pass-check">Оплатил, но ${esc(d.name)} не активировался? Проверить оплату</button>`;
    } else if (st.claimed >= n) {
      status = "Все награды получены 🎉"; action = "";
    } else {
      status = ready > 0 ? `Готово к получению: ${ready}` : `Следующая награда ${untilText(st.next_unlock_at)}`;
      action = `<button class="btn block" id="pass-claim" ${ready > 0 ? "" : "disabled"}>ЗАБРАТЬ НАГРАДУ · ДЕНЬ ${st.claimed + 1}</button>`;
    }
    $("#pass-body").innerHTML = `
      <div class="pass-hero frame">
        <div class="t">PRYDE+</div>
        <p>${esc(d.description || "")}</p>
        ${action}
        <div class="st">${status}</div>
      </div>
      <div class="pass-grid">${d.rewards.map((r, i) => {
        const x = dropInfo(r);
        const cls = !st.owned ? "locked" : i < st.claimed ? "done" : i < st.available ? "ready" : "locked";
        const stt = cls === "done" ? "✓ получено" : cls === "ready" ? "доступно" : "🔒";
        return `<div class="prw frame ${cls}"><span class="day">ДЕНЬ ${i + 1}</span>${icon(x.image)}<span class="lb">${esc(x.label)}</span><span class="stt">${stt}</span></div>`;
      }).join("")}</div>`;
    const buy = $("#pass-buy"); if (buy) buy.onclick = buyPass;
    const chk = $("#pass-check"); if (chk) chk.onclick = () => checkPassPayment(true);
    const cl = $("#pass-claim"); if (cl) cl.onclick = claimPass;
  }
  function openPass() { $("#pass").classList.remove("hidden"); renderPass(); }

  async function buyPass() {
    const d = passDef();
    if (!(tg && tg.openInvoice && tg.initData)) return toast("Покупка доступна в Telegram", true);
    try {
      const { link } = await api(`/passes/${d.id}/invoice`, { method: "POST" });
      tg.openInvoice(link, async (status) => {
        if (status === "paid") {
          toast("Оплата прошла! Активируем PRYDE+…");
          for (let i = 0; i < 10; i++) {          // ждём, пока бот подтвердит платёж
            await new Promise((r) => setTimeout(r, 1500));
            await sync();
            if ((passSt() || {}).owned) break;
          }
          if (!(passSt() || {}).owned) await checkPassPayment(false);   // бот не успел — сверяемся с Telegram
          renderPass();
          if ((passSt() || {}).owned) { toast(`${d.name} активирован!`); tg.HapticFeedback && tg.HapticFeedback.notificationOccurred("success"); }
        } else if (status === "failed") toast("Оплата не прошла", true);
      });
    } catch (e) { toast(e.message, true); }
  }
  async function checkPassPayment(manual) {
    try {
      const r = await api("/passes/sync", { method: "POST" });
      await sync(); renderPass();
      if ((passSt() || {}).owned) { if (r.granted) toast(`Оплата найдена — ${passDef().name} активирован!`); }
      else if (manual) toast(r.payments ? "Оплата найдена, но пропуск не выдан — напишите в поддержку" : "Оплат от вашего аккаунта не найдено. Если списание было — напишите в поддержку", true);
    } catch (e) { if (manual) toast(e.message, true); }
  }
  async function claimPass() {
    const d = passDef();
    try {
      state = await api(`/passes/${d.id}/claim`, { method: "POST" });
      syncedAt = Date.now(); renderAll(); renderPass();
      const r = state.result;
      const isCur = catalog.currencies.some((c) => c.name === r.name);
      toast(`Получено: ${isCur ? fmt(r.amount) + " " + r.name : (Number(r.amount) > 1 ? r.amount + " × " : "") + r.name}`);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
    } catch (e) { toast(e.message, true); }
  }


  // ---------- открытие контейнера с танком ----------
  async function openReveal(id) {
    const it = catalog.items.find((i) => i.id === id);
    const tdef = catalog.tanks.find((t) => t.id === it.use.drops[0].tank);
    const rv = $("#reveal");
    rv.className = "reveal";
    $("#rv-box").src = it.image || ""; $("#rv-tank").src = tdef.image || "";
    $("#rv-text").innerHTML = `<div class="k">${esc(it.name.toUpperCase())}</div>`;
    const btn = $("#rv-tap");
    btn.textContent = "ОТКРЫТЬ"; btn.disabled = false;
    closeSheet();
    rv.classList.remove("hidden");
    btn.onclick = async () => {
      btn.disabled = true;
      let res;
      try { res = await api(`/items/${id}/use`, { method: "POST" }); }   // танк выдаёт сервер
      catch (e) { rv.classList.add("hidden"); return toast(e.message, true); }
      rv.classList.add("stage-shake");
      const hap = setInterval(() => tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred("medium"), 180);
      await new Promise((r) => setTimeout(r, 1400));
      clearInterval(hap);
      rv.classList.remove("stage-shake"); rv.classList.add("stage-flash");
      if (tg && tg.HapticFeedback) tg.HapticFeedback.impactOccurred("heavy");
      await new Promise((r) => setTimeout(r, 250));
      rv.classList.add("stage-out");
      state = res; syncedAt = Date.now(); renderAll();
      await new Promise((r) => setTimeout(r, 700));
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      $("#rv-text").innerHTML = `<div class="k">НОВЫЙ ТАНК!</div><div class="n">${esc(res.result.reward.name)}</div>`;
      btn.textContent = "В АНГАР"; btn.disabled = false;
      btn.onclick = () => {
        rv.classList.add("hidden");
        $("#storage").classList.add("hidden");
        const card = [...document.querySelectorAll("[data-tank]")].find((el) =>
          state.tanks.find((t) => t.id === Number(el.dataset.tank) && t.tank_id === res.result.reward.id));
        if (card) { card.scrollIntoView({ behavior: "smooth", block: "center" }); card.classList.add("flash"); }
      };
    };
  }


  // ---------- админ: покупки Лайнов ----------
  let ordersFilter = "open";
  const ORDER_ST = { created: "ждёт оплаты", paid: "💰 оплачено — проверьте", done: "✅ зачислено", rejected: "✖ отклонено" };
  async function loadAdminOrders() {
    try {
      const d = await api(`/admin/orders?status=${ordersFilter}`);
      window.__ordersPaid = d.paid;
      updateAdminBadge();
      $("#admin-orders").innerHTML = `
        <div class="claims-head"><span class="subtitle" style="margin:0">ПОКУПКИ ЛАЙНОВ ${d.paid ? `<span class="live-badge">${d.paid}</span>` : ""}</span>
          <span class="chips">${[["open", "открытые"], ["done", "зачислены"], ["all", "все"]].map(([k, n]) =>
            `<button class="chip ${ordersFilter === k ? "on" : ""}" data-ofilter="${k}">${n}</button>`).join("")}</span></div>
        ${d.orders.length ? d.orders.map((o) => {
          const p = o.player || {};
          const contact = p.tg_username ? `https://t.me/${p.tg_username}` : o.player_id.startsWith("tg:") ? `tg://user?id=${o.player_id.slice(3)}` : "";
          return `<div class="claim frame ${o.status === "paid" ? "order-paid" : ""}">
            <div class="s-name">№${o.id} · ${o.uah} грн → ${fmt(o.amount)} ${esc(curName(o.currency))} <span class="btn-note">${ORDER_ST[o.status]}</span></div>
            <div class="btn-note">${esc(p.nickname || "без ника")}${p.tg_username ? " · @" + esc(p.tg_username) : ""} · ${esc(o.player_id)} · ${dt(o.created_at)}</div>
            <div class="claim-btns">
              ${contact ? `<button class="chip" data-url="${esc(contact)}">💬 Написать</button>` : ""}
              ${["created", "paid"].includes(o.status) ? `<button class="btn" data-ocredit="${o.id}">✅ ЗАЧИСЛИТЬ ${fmt(o.amount)}</button><button class="btn red" data-oreject="${o.id}">✖ ОТКЛОНИТЬ</button>` : ""}
            </div></div>`;
        }).join("") : `<div class="btn-note" style="padding:6px 2px">Заказов нет</div>`}`;
    } catch (e) { /* не админ */ }
  }
  function updateAdminBadge() {
    const n = (window.__claimsPending || 0) + (window.__ordersPaid || 0);
    $("#btn-admin").classList.toggle("has-badge", n > 0);
    $("#btn-admin").dataset.badge = n || "";
  }
  async function resolveOrder(id, credit) {
    if (!(await ask(credit ? `Зачислить Лайны по заказу №${id}? Проверьте, что деньги пришли.` : `Отклонить заказ №${id}?`))) return;
    try {
      await api(`/admin/orders/${id}/${credit ? "credit" : "reject"}`, { method: "POST" });
      toast(credit ? "Зачислено. Игроку пришло уведомление" : "Заказ отклонён");
      loadAdminOrders(); loadAdminDonations(); loadPlayers($("#admin-q").value);
    } catch (e) { toast(e.message, true); }
  }


  // ---------- админ: донаты ----------
  async function loadAdminDonations() {
    try {
      const d = await api("/admin/donations");
      $("#admin-donations").innerHTML = `
        <div class="claims-head"><span class="subtitle" style="margin:0">ДОНАТЫ</span></div>
        <div class="don-sum">
          <div class="frame"><b>${fmt(d.uah)}</b><span>грн</span></div>
          <div class="frame"><b>${fmt(d.stars)}</b><span>⭐ Stars</span></div>
          <div class="frame"><b>${d.donors}</b><span>донатеров</span></div>
        </div>
        ${d.top.length ? d.top.slice(0, 5).map((t, i) => `
          <button class="kv link-row" data-player="${esc(t.id)}"><span>${["🥇", "🥈", "🥉"][i] || `${i + 1}.`} ${esc(t.nickname || "без ника")}${t.tg_username ? ` <span class="btn-note">@${esc(t.tg_username)}</span>` : ""}</span>
          <b>${donLabel(t)}</b></button>`).join("") : `<div class="btn-note" style="padding:4px 2px">Донатов пока нет</div>`}`;
    } catch (e) { /* не админ */ }
  }
  async function addDonation() {
    const pid = adminPlayer.player.id;
    const uah = parseInt(($("#don-uah").value || "").replace(/\D/g, ""), 10);
    if (!uah) return toast("Введите сумму в гривнах", true);
    try {
      await api(`/admin/players/${encodeURIComponent(pid)}/donations`, { method: "POST", body: JSON.stringify({ uah, note: $("#don-note").value || null }) });
      toast(`Записано: ${fmt(uah)} грн`);
      await openPlayer(pid); loadAdminDonations(); loadPlayers($("#admin-q").value);
    } catch (e) { toast(e.message, true); }
  }
  async function delDonation(id) {
    if (!(await ask("Удалить эту запись о донате?"))) return;
    try {
      await api(`/admin/donations/${id}/delete`, { method: "POST" });
      await openPlayer(adminPlayer.player.id); loadAdminDonations(); loadPlayers($("#admin-q").value);
    } catch (e) { toast(e.message, true); }
  }


  // ---------- шкалы (контейнер «САНТА» за 12 «Прайд») ----------
  function renderMilestones() {
    const box = $("#milestones");
    if (!box) return;
    const defs = catalog.milestones || [];
    box.innerHTML = defs.map((m) => {
      const st = (state.milestones || []).find((x) => x.id === m.id) || { value: 0, every: m.every };
      const reward = catalog.items.find((i) => i.id === m.reward.item);
      const src = catalog.items.find((i) => i.id === m.counts_opened);
      const have = state.inventory[m.reward.item] || 0;
      const pct = Math.round((st.value / st.every) * 100);
      return `<div class="ms frame" data-item="${esc(m.reward.item)}">
        ${icon(reward.image, "ms-pic")}
        <div class="ms-body">
          <div class="ms-t">${esc(m.title || reward.name)} ${have ? `<span class="ms-have">в складе: ${have}</span>` : ""}</div>
          <div class="ms-s">Откройте ${st.every} контейнеров ${esc(src.name.replace(/^Контейнер\s*/, ""))}</div>
          <div class="ms-bar"><i style="width:${pct}%"></i><span>${st.value} / ${st.every}</span></div>
        </div></div>`;
    }).join("");
  }


  // ---------- окно валюты: пояснение и вывод ----------
  function fmtMinutes(n) {
    n = Math.floor(Number(n) || 0);
    const d = Math.floor(n / 1440), h = Math.floor((n % 1440) / 60), m = n % 60;
    return [d ? `${d} дн` : "", h ? `${h} ч` : "", m || (!d && !h) ? `${m} мин` : ""].filter(Boolean).join(" ");
  }
  function openCurrency(id) {
    const c = catalog.currencies.find((x) => x.id === id);
    const have = Math.floor(Number(state.balances[id] || 0));
    const isMin = c.unit === "минут";
    const w = c.withdraw;
    const exch = (catalog.exchange || []).find((x) => x.to === id || x.from === id);
    openSheet(`
      ${icon(c.image, "hero cur-hero")}
      <h3>${esc(c.name)}</h3>
      ${c.info ? `<p>${esc(c.info)}</p>` : ""}
      <div class="kv"><span>На балансе</span><b>${fmt(state.balances[id] || 0, 2)}${isMin ? ` <span class="btn-note">≈ ${fmtMinutes(have)}</span>` : ""}</b></div>
      ${exch ? `<div style="height:10px"></div><button class="btn block" data-exopen="${esc(exch.from)}">💱 ОБМЕН ${esc(curName(exch.from))} → ${esc(curName(exch.to))}</button>` : ""}
      ${w ? `
        <div class="subtitle">ВЫВОД НА ИГРОВОЙ АККАУНТ</div>
        <div class="kv"><span>Минимум</span><b>${fmt(w.min)}${isMin ? ` <span class="btn-note">= ${fmtMinutes(w.min)}</span>` : ""}</b></div>
        <input id="wd-amount" class="inp" inputmode="numeric" placeholder="Сколько вывести (от ${w.min})" value="${have >= w.min ? have : ""}">
        <div id="wd-hint" class="btn-note" style="margin:4px 2px 8px"></div>
        <input id="wd-note" class="inp" maxlength="200" placeholder="Ваш игровой ник или ID">
        <div id="wd-err" class="err-text"></div>
        <button class="btn block" id="wd-go" data-wdcur="${esc(id)}" ${have >= w.min ? "" : "disabled"}>ВЫВЕСТИ</button>
        ${have >= w.min ? "" : `<p class="btn-note" style="text-align:center">Нужно ещё ${fmt(w.min - have)} ${esc(c.name)}${isMin ? ` (${fmtMinutes(w.min - have)})` : ""}</p>`}
        <p class="btn-note">После заявки ${esc(c.name)} спишутся с баланса. Администратор начислит их на ваш аккаунт; если заявку отклонят — вернутся.</p>
        <div id="wd-claims"></div>` : ""}`);
    if (w) {
      const upd = () => {
        const a = parseInt($("#wd-amount").value, 10) || 0;
        $("#wd-hint").textContent = isMin && a ? `= ${fmtMinutes(a)} премиума` : "";
        let err = "";
        if (a && a < w.min) err = `Минимум ${w.min}`;
        else if (a > have) err = `На балансе только ${fmt(have)}`;
        $("#wd-err").textContent = err;
        $("#wd-go").disabled = !a || !!err;
      };
      $("#wd-amount").addEventListener("input", upd); upd();
      loadWithdrawClaims(id);
    }
  }
  async function loadWithdrawClaims(id) {
    try {
      const d = await api("/claims");
      const rows = d.claims.filter((c) => c.item_id === id);
      const box = $("#wd-claims"); if (!box) return;
      box.innerHTML = rows.length ? `<div class="subtitle">МОИ ЗАЯВКИ</div>` + rows.map((c) =>
        `<div class="hist"><span>#${c.id} · ${fmt(c.amount)} · ${CLAIM_ST[c.status]}</span><span>${dt(c.created_at)}</span></div>`).join("") : "";
    } catch (_) {}
  }
  async function doWithdraw(id) {
    const c = catalog.currencies.find((x) => x.id === id);
    const amount = parseInt($("#wd-amount").value, 10) || 0;
    const note = ($("#wd-note").value || "").trim();
    if (!note) { $("#wd-err").textContent = "Укажите ваш игровой ник или ID"; return; }
    if (!(await ask(`Вывести ${fmt(amount)} ${c.name} на аккаунт «${note}»?`))) return;
    try {
      const r = await api("/withdraw", { method: "POST", body: JSON.stringify({ currency: id, amount, note }) });
      toast(`Заявка #${r.claim.id} отправлена. Администратор начислит ${c.name} на ваш аккаунт`);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      await sync(); openCurrency(id);
    } catch (e) { toast(e.message, true); }
  }


  // ---------- «использовать все» ----------
  async function useAll(id) {
    const it = catalog.items.find((i) => i.id === id);
    const times = Math.floor((state.inventory[id] || 0) / it.use.cost);
    const res = catalog.items.find((i) => i.id === it.use.result);
    if (!(await ask(`Использовать ${times * it.use.cost} × ${it.name} и получить ${times} × ${res.name}?`))) return;
    try {
      state = await api(`/items/${id}/use_many`, { method: "POST", body: JSON.stringify({ count: 0 }) });
      syncedAt = Date.now(); renderAll();
      toast(`Получено: ${state.result.qty} × ${state.result.name}`);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      openItem(state.result.crafted);
    } catch (e) { toast(e.message, true); }
  }

  // ---------- открыть ×5: награды в линию с интервалом 0,5 с ----------
  async function openFive(id) {
    const it = catalog.items.find((i) => i.id === id);
    let res;
    try { res = await api(`/items/${id}/use_many`, { method: "POST", body: JSON.stringify({ count: 5 }) }); }
    catch (e) { return toast(e.message, true); }
    closeSheet();
    const results = res.result.results;
    $("#multi-title").textContent = `${it.name.toUpperCase()} ×5`;
    $("#multi-result").innerHTML = "";
    $("#multi-row").innerHTML = results.map((r) => {
      const d = it.use.drops[r.drop_index];
      const x = dropInfo(d, r.reward.amount);
      return `<div class="mslot" style="--rc:${rarity(d.rarity)}">
        <div class="face back">?</div>
        <div class="face front">${icon(x.image)}<div class="cn">${esc(x.label)}</div></div></div>`;
    }).join("");
    $("#multi").classList.remove("hidden");
    const slots = [...document.querySelectorAll(".mslot")];
    for (let i = 0; i < slots.length; i++) {
      await new Promise((r) => setTimeout(r, i === 0 ? 400 : 500));
      slots[i].classList.add("open");
      if (tg && tg.HapticFeedback) tg.HapticFeedback.impactOccurred(["common", "blue"].includes(it.use.drops[results[i].drop_index].rarity) ? "light" : "heavy");
    }
    await new Promise((r) => setTimeout(r, 450));
    state = res; syncedAt = Date.now(); renderAll();
    const sum = {};
    results.forEach((r) => { const k = r.reward.kind + ":" + r.reward.id; sum[k] = sum[k] || { ...r.reward, amount: 0 }; sum[k].amount += Number(r.reward.amount); });
    const left = res.result.left;
    $("#multi-result").innerHTML = `
      <div class="sub">Итого: ${Object.values(sum).map((x) => `${fmt(x.amount)} ${esc(x.name)}`).join(" · ")}</div>
      ${(res.result.bonus || []).map((b) => `<div class="bonus">🎅 Шкала заполнена: +${b.qty} ${esc(b.name)}!</div>`).join("")}
      <div class="two">
        <button class="btn" id="multi-close">ЗАБРАТЬ</button>
        <button class="btn" id="multi-again" ${left >= 5 ? "" : "disabled"}>ЕЩЁ ×5</button>
      </div>
      <div class="sub" style="margin-top:8px">Осталось контейнеров: ${left}</div>`;
    Object.values(sum).forEach((x) => x.kind === "currency" && bumpCurrency(x.id));
    if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
    $("#multi-close").onclick = () => { $("#multi").classList.add("hidden"); openItem(id); };
    $("#multi-again").onclick = () => openFive(id);
  }

  // ---------- снежный шар ----------
  let globePending = 0, globeTimer = null, globeBusy = false;
  function globeTap(ev) {
    const cfg = catalog.clicker; if (!cfg) return;
    const g = $("#globe");
    g.classList.remove("tap"); void g.offsetWidth; g.classList.add("tap");
    const r = g.getBoundingClientRect();
    const x = (ev.touches && ev.touches[0] ? ev.touches[0].clientX : ev.clientX) || r.left + r.width / 2;
    const y = (ev.touches && ev.touches[0] ? ev.touches[0].clientY : ev.clientY) || r.top;
    const plus = document.createElement("div");
    plus.className = "float-plus"; plus.textContent = `+${String(cfg.per_tap).replace(".", ",")} ❤`;
    plus.style.left = x + "px"; plus.style.top = (y - 20) + "px";
    document.body.appendChild(plus); setTimeout(() => plus.remove(), 900);
    for (let i = 0; i < 4; i++) {
      const f = document.createElement("div");
      f.className = "flake"; f.textContent = "❄";
      f.style.left = (r.left + r.width / 2) + "px"; f.style.top = (r.top + r.height / 2.4) + "px";
      f.style.setProperty("--dx", `${(Math.random() - 0.5) * 90}px`); f.style.setProperty("--dy", `${-20 - Math.random() * 60}px`);
      document.body.appendChild(f); setTimeout(() => f.remove(), 800);
    }
    if (tg && tg.HapticFeedback) tg.HapticFeedback.impactOccurred("light");
    globePending++;
    // мгновенно показываем прирост (сервер потом подтвердит)
    state.balances[cfg.currency] = String(Number(state.balances[cfg.currency] || 0) + Number(cfg.per_tap));
    tickCurrencies();
    clearTimeout(globeTimer);
    globeTimer = setTimeout(flushGlobe, globePending >= 30 ? 0 : 900);
  }
  async function flushGlobe() {
    if (globeBusy || !globePending) return;
    globeBusy = true;
    const taps = globePending; globePending = 0;
    try {
      const r = await api("/clicker", { method: "POST", body: JSON.stringify({ taps }) });
      const extra = globePending * Number(catalog.clicker.per_tap);   // нажатия, сделанные пока шёл запрос
      state = r; syncedAt = Date.now();
      state.balances[catalog.clicker.currency] = String(Number(state.balances[catalog.clicker.currency]) + extra);
      renderAll();
      if (r.result.accepted < r.result.sent) toast("Слишком быстро! Часть нажатий не засчитана", true);
      $("#globe-total").textContent = `Всего нажатий: ${fmt(r.result.total_taps)}`;
    } catch (e) { toast(e.message, true); }
    globeBusy = false;
    if (globePending) globeTimer = setTimeout(flushGlobe, 300);
  }

  // ---------- админ: оплаты Stars ----------
  async function openStars() {
    toast("Сверяем оплаты с Telegram…");
    try {
      const d = await api("/admin/stars");
      const ST = { ok: ["выдано", "ok"], granted_now: ["ДОВЫДАНО сейчас", "ok"], refunded: ["возврат", "off"],
                   owned: ["пас уже был — нужен возврат", "bad"], unknown_item: ["не пас", "off"] };
      const fresh = d.payments.filter((p) => p.status === "granted_now").length;
      openSheet(`
        <h3>⭐ ОПЛАТЫ STARS</h3>
        <div class="don-sum">
          <div class="frame"><b>${d.balance != null ? fmt(d.balance) : "—"}</b><span>баланс бота ⭐</span></div>
          <div class="frame"><b>${fmt(d.total_stars)}</b><span>получено всего ⭐</span></div>
          <div class="frame"><b>${d.payments.length}</b><span>оплат</span></div>
        </div>
        ${fresh ? `<div class="btn-note" style="color:#9fe6c2">Довыдано пропусков по недошедшим оплатам: ${fresh}</div>` : ""}
        ${d.payments.length ? d.payments.map((p) => { const [t, c] = ST[p.status] || [p.status, "off"];
          return `<div class="bc-card" style="margin-top:8px"><div class="bc-top"><b>${p.amount} ⭐ · ${esc(p.username ? "@" + p.username : p.first_name || "")}</b><span class="bc-st ${c}">${t}</span></div>
            <div class="btn-note">ID ${p.user_id} · ${p.date ? new Date(p.date * 1000).toLocaleString("ru-RU") : ""}</div></div>`; }).join("")
          : `<div class="btn-note">Оплат звёздами пока нет</div>`}
        <div class="btn-note" style="margin-top:10px">Звёзды копятся на балансе бота: @BotFather → ваш бот → Balance. Вывод через Fragment, звёзды становятся доступны к выводу через 21 день.</div>`);
    } catch (e) { toast(e.message, true); }
  }

  // ---------- админ: покупки за Лайны ----------
  let purchDays = 0;
  async function openPurchases() {
    try {
      const d = await api(`/admin/purchases?days=${purchDays}`);
      const cats = { containers: "КОНТЕЙНЕРЫ", certificates: "СЕРТИФИКАТЫ" };
      const groups = {};
      d.items.forEach((r) => (groups[r.category] = groups[r.category] || []).push(r));
      const totalSpent = d.items.reduce((a, r) => a + Number(r.spent), 0);
      openSheet(`
        <h3>📊 ПОКУПКИ ЗА ЛАЙНЫ</h3>
        <div class="chips" style="margin:8px 0">${[[1, "сегодня"], [7, "7 дней"], [30, "30 дней"], [0, "всё время"]].map(([k, n]) =>
          `<button class="chip ${purchDays === k ? "on" : ""}" data-pdays="${k}">${n}</button>`).join("")}</div>
        <div class="don-sum">
          <div class="frame"><b>${fmt(d.items.filter((r) => r.category === "containers").reduce((a, r) => a + r.qty, 0))}</b><span>контейнеров</span></div>
          <div class="frame"><b>${fmt(d.items.filter((r) => r.category !== "containers").reduce((a, r) => a + r.qty, 0))}</b><span>сертификатов</span></div>
          <div class="frame"><b>${fmt(totalSpent)}</b><span>Лайнов потрачено</span></div>
        </div>
        ${Object.keys(groups).length ? Object.entries(groups).map(([cat, rows]) => `
          <div class="subtitle">${cats[cat] || cat.toUpperCase()}</div>
          ${rows.map((r) => `<div class="purch">${icon(r.image)}<div><b>${esc(r.name)}</b>
            <div class="btn-note">${r.purchases} покупок · ${r.buyers} игроков · ${fmt(r.spent)} ${esc(curName(r.currency || "line"))}</div></div>
            <span class="pq">×${fmt(r.qty)}</span></div>`).join("")}`).join("") : `<div class="btn-note">За этот период покупок нет</div>`}`);
    } catch (e) { toast(e.message, true); }
  }


  // ---------- Ялинка ----------
  let justPlaced = null;
  function renderTree() {
    const t = catalog.tree, w = catalog.wheel; if (!t) return;
    const slots = state.tree || [];
    $("#tree-scene").innerHTML = `<img class="bg" src="${esc(t.image)}" alt="">`
      + t.slots.map((p, i) => {
        const it = slots[i] ? catalog.items.find((x) => x.id === slots[i]) : null;
        return it
          ? `<button class="tslot full ${justPlaced === i ? "just" : ""}" data-slot="${i}" style="left:${p.x}%;top:${p.y}%"><img src="${esc(it.image)}" alt=""></button>`
          : `<button class="tslot empty" data-slot="${i}" style="left:${p.x}%;top:${p.y}%"></button>`;
      }).join("")
      + (w ? `<button class="tree-wheel" id="tree-wheel"><img src="${esc(w.image)}" alt=""><span>КРУТИТЬ · ${fmt(w.cost.amount)} ❤</span></button>` : "");
    justPlaced = null;
    const placed = slots.filter(Boolean).length;
    const inStock = catalog.items.filter((i) => i.category === t.category).reduce((a, i) => a + (state.inventory[i.id] || 0), 0);
    $("#tree-info").innerHTML = `
      <div class="kv"><span>Игрушек на ёлке</span><b>${placed} / ${t.slots.length}</b></div>
      <div class="kv"><span>Шариков на складе</span><b>${inStock}</b></div>
      <p class="btn-note">Нажмите на светящееся место, чтобы повесить шарик. Шарики выпадают из рулетки слева от ёлки.</p>`;
  }
  function openTree() { $("#yalynka").classList.remove("hidden"); renderTree(); }

  function openSlot(i) {
    const t = catalog.tree;
    const cur = (state.tree || [])[i];
    const own = catalog.items.filter((x) => x.category === t.category && (state.inventory[x.id] || 0) > 0);
    const curIt = cur ? catalog.items.find((x) => x.id === cur) : null;
    openSheet(`
      <h3>${curIt ? esc(curIt.name) : "Место для игрушки"}</h3>
      ${curIt ? `<div class="hero icon" style="height:140px"><img src="${esc(curIt.image)}" alt=""></div>
        <button class="btn block red" data-tplace="${i}" data-titem="">СНЯТЬ НА СКЛАД</button>` : ""}
      <div class="subtitle">${curIt ? "ЗАМЕНИТЬ НА" : "ВЫБЕРИТЕ ШАРИК"}</div>
      ${own.length ? `<div class="orn-grid">${own.map((x) => `<button class="orn" data-tplace="${i}" data-titem="${esc(x.id)}">
          <img src="${esc(x.image)}" alt=""><span class="q">×${state.inventory[x.id]}</span><div class="t">${esc(x.name.replace("Шарик ", ""))}</div></button>`).join("")}</div>`
        : `<p class="btn-note">На складе нет шариков. Крутите рулетку слева от ёлки — за ${fmt(catalog.wheel.cost.amount)} ❤ ФАНАТ.</p>
           <button class="btn block" id="sheet-wheel">🎡 К РУЛЕТКЕ</button>`}`);
  }
  async function placeOrnament(slot, itemId) {
    try {
      state = await api("/tree/place", { method: "POST", body: JSON.stringify({ slot, item_id: itemId || null }) });
      syncedAt = Date.now();
      if (itemId) justPlaced = slot;
      closeSheet(); renderAll(); renderTree();
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      toast(itemId ? "Шарик на ёлке! 🎄" : "Шарик снят на склад");
    } catch (e) { toast(e.message, true); }
  }

  // ---------- рулетка: огонёк бежит по шарикам и останавливается на выигрыше ----------
  let wheelBusy = false;
  function openWheel() {
    const w = catalog.wheel;
    closeSheet();
    $("#wheel-box").innerHTML = `<img src="${esc(w.image)}" alt="">` + w.segments.map((sg, i) =>
      `<div class="wseg" data-wi="${i}" style="left:${sg.x}%;top:${sg.y}%"></div>`).join("");
    $("#wheel-res").innerHTML = `<div class="btn-note">Выпадает один из ${w.segments.length} именных шариков</div>`;
    updWheelBtn();
    $("#wheel-ov").classList.remove("hidden");
  }
  function updWheelBtn() {
    const w = catalog.wheel, have = Number(state.balances[w.cost.currency] || 0), cost = Number(w.cost.amount);
    $("#wheel-spin").textContent = `КРУТИТЬ ЗА ${fmt(cost)} ❤`;
    $("#wheel-spin").disabled = wheelBusy || have < cost;
    $("#wheel-bal").textContent = `На балансе: ${fmt(have, 1)} ${curName(w.cost.currency)}` + (have < cost ? ` · не хватает ${fmt(cost - have, 1)}` : "");
  }
  async function spinWheel() {
    if (wheelBusy) return;
    const w = catalog.wheel;
    wheelBusy = true; updWheelBtn();
    let res;
    try { res = await api("/wheel/spin", { method: "POST" }); }
    catch (e) { wheelBusy = false; updWheelBtn(); return toast(e.message, true); }
    const target = res.result.segment, n = w.segments.length;
    const segs = [...document.querySelectorAll(".wseg")];
    segs.forEach((el) => el.classList.remove("on", "win"));
    $("#wheel-res").innerHTML = "";
    const steps = n * 3 + target;              // 3 полных круга + до выигрыша
    let cur = 0;
    for (let s = 0; s <= steps; s++) {
      segs.forEach((el) => el.classList.remove("on"));
      segs[cur % n].classList.add("on");
      if (tg && tg.HapticFeedback) tg.HapticFeedback.selectionChanged();
      const t = s / steps;
      await new Promise((r) => setTimeout(r, 45 + Math.pow(t, 3) * 420));   // замедление к концу
      if (s < steps) cur++;
    }
    segs[target].classList.add("win");
    state = res; syncedAt = Date.now(); renderAll(); renderTree();
    const it = catalog.items.find((x) => x.id === res.result.item);
    $("#wheel-res").innerHTML = `<div class="n">🎉 ${esc(it.name)}!</div><div class="btn-note">Шарик уже на складе — повесьте его на ёлку</div>`;
    if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
    wheelBusy = false; updWheelBtn();
  }


  // ---------- объявления: плашка в ангаре ----------
  const seenNews = () => { try { return JSON.parse(localStorage.getItem("news_closed") || "[]"); } catch (_) { return []; } };
  function closeNews(id) {
    const s = seenNews(); s.push(id);
    try { localStorage.setItem("news_closed", JSON.stringify(s.slice(-50))); } catch (_) {}
    window.__newsClosed = (window.__newsClosed || []).concat(id);
    renderNews();
  }
  function renderNews() {
    const box = $("#news"); if (!box) return;
    const closed = new Set([...seenNews(), ...(window.__newsClosed || [])]);
    box.innerHTML = (state.news || []).filter((n) => !closed.has(n.id)).map((n) => `
      <div class="news frame"><span class="ic">📢</span>
        <div class="tx">${esc(n.text)}<small>${dt(n.at)}</small></div>
        <button class="x" data-newsx="${n.id}">×</button></div>`).join("");
  }

  // ---------- админ: объявления ----------
  let annPoll = null;
  // ---------- админ: бонус-коды ----------
  let bcEdit = null, bcCodes = [], bcHist = null;
  function bcOptions(sel) {
    const o = (v, t) => `<option value="${v}" ${v === sel ? "selected" : ""}>${esc(t)}</option>`;
    let h = `<optgroup label="Валюты">${catalog.currencies.map((c) => o("c:" + c.id, c.name)).join("")}</optgroup>`;
    h += `<optgroup label="Опыт">${o("xp", "Опыт (XP)")}</optgroup>`;
    for (const cat of catalog.item_categories) {
      const items = catalog.items.filter((i) => i.category === cat.id);
      if (items.length) h += `<optgroup label="${esc(cat.name)}">${items.map((i) => o("i:" + i.id, i.name)).join("")}</optgroup>`;
    }
    return h;
  }
  function bcRow(r) {
    const v = r ? (r.currency ? "c:" + r.currency : r.item ? "i:" + r.item : "xp") : "c:gold";
    const n = r ? (r.amount || r.qty || r.xp) : "";
    return `<div class="bc-rw"><select class="inp bc-type">${bcOptions(v)}</select>
      <input class="inp bc-amt" inputmode="decimal" placeholder="Кол-во" value="${esc(n)}">
      <button class="chip danger" data-bcdel>✖</button></div>`;
  }
  function renderBonusForm() {
    const e = bcEdit && bcCodes.find((c) => c.id === bcEdit);
    const loc = (iso) => { if (!iso) return ""; const d = new Date(iso); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 16); };
    $("#bc-form").innerHTML = `
      <div class="bc-lbl">${e ? `Редактирование кода <b>${esc(e.code)}</b>` : "Новый бонус-код"}</div>
      <input id="bc-code" class="inp" maxlength="32" autocapitalize="characters" spellcheck="false" placeholder="Код, например PRYDE2026" value="${esc(e ? e.code : "")}">
      <div class="two">
        <label class="bc-f"><span>${e ? "Осталось активаций" : "Количество активаций"}</span>
          <input id="bc-max" class="inp" type="number" min="${e ? 0 : 1}" inputmode="numeric" placeholder="50" value="${e ? e.left : ""}"></label>
        <label class="bc-f"><span>Действует до (необяз.)</span>
          <input id="bc-exp" class="inp" type="datetime-local" value="${e ? loc(e.expires_at) : ""}"></label>
      </div>
      <div class="bc-lbl">Награда</div>
      <div id="bc-rewards">${(e ? e.rewards : [null]).map(bcRow).join("")}</div>
      <button class="link-btn bc-add" id="bc-add">+ добавить награду</button>
      <button class="btn block" id="bc-save">${e ? "💾 СОХРАНИТЬ ИЗМЕНЕНИЯ" : "🎁 СОЗДАТЬ БОНУС-КОД"}</button>
      ${e ? `<button class="link-btn" id="bc-cancel">Отмена</button>` : ""}`;
  }
  const BC_ST = { active: ["активен", "ok"], exhausted: ["исчерпан", "off"], disabled: ["отключён", "bad"] };
  function renderBonusList() {
    $("#bc-list").innerHTML = bcCodes.length ? bcCodes.map((c) => {
      const [st, cls] = BC_ST[c.status];
      return `<div class="bc-card ${bcEdit === c.id ? "editing" : ""}">
        <div class="bc-top"><b class="bc-code">${esc(c.code)}</b><span class="bc-st ${cls}">${st}</span></div>
        <div class="bc-rwd">🎁 ${esc(rewardText(c.rewards))}</div>
        <div class="bc-num"><span>Всего: <b>${c.max}</b></span><span>Использовано: <b>${c.used}</b></span><span>Осталось: <b>${c.left}</b></span></div>
        ${c.expires_at ? `<div class="btn-note">Действует до ${dt(c.expires_at)}</div>` : ""}
        <div class="bc-btns">
          <button class="chip" data-bcedit="${c.id}">✎ изменить</button>
          <button class="chip" data-bctoggle="${c.id}">${c.active ? "⏸ отключить" : "▶ включить"}</button>
          <button class="chip" data-bchist="${c.id}">📜 история</button>
          <button class="chip danger" data-bcrm="${c.id}">🗑</button>
        </div>
        ${bcHist && bcHist.id === c.id ? bcHistHtml(bcHist.data) : ""}
      </div>`;
    }).join("") : `<div class="empty-msg">Бонус-кодов пока нет</div>`;
    if (bcHist && bcHist.id === 0) $("#bc-hist-all").innerHTML = bcHistHtml(bcHist.data, true);
    else $("#bc-hist-all").innerHTML = "";
  }
  function bcHistHtml(d, withCode) {
    if (!d.history.length) return `<div class="bc-hist"><div class="btn-note">Активаций пока нет</div></div>`;
    return `<div class="bc-hist"><div class="btn-note">Активаций: ${d.total}${d.total > d.history.length ? ` (показаны последние ${d.history.length})` : ""}</div>
      ${d.history.map((h) => `<div class="hist"><span><b>${esc(h.nickname || "без ника")}</b>${h.tg_username ? ` <span class="btn-note">@${esc(h.tg_username)}</span>` : ""}
        ${withCode ? ` · <b class="bc-code sm">${esc(h.code)}</b>` : ""}<span class="btn-note">${esc(rewardText(h.rewards))}</span></span>
        <span class="btn-note">${dt(h.at)}</span></div>`).join("")}</div>`;
  }
  async function loadBonus() {
    try {
      const d = await api("/admin/bonus");
      bcCodes = d.codes;
      if (!$("#bc-form")) {
        $("#admin-bonus").innerHTML = `<div class="adm-stream frame">
          <div class="s-name">🎁 БОНУС-КОДЫ</div>
          <div id="bc-form" class="bc-form"></div>
          <div class="bc-lbl">Все коды</div>
          <div id="bc-list" class="bc-list"></div>
          <button class="btn block ghost" id="bc-allhist">📜 ИСТОРИЯ ВСЕХ АКТИВАЦИЙ</button>
          <div id="bc-hist-all"></div></div>`;
        renderBonusForm();
      }
      renderBonusList();
    } catch (_) {}
  }
  function bcCollect() {
    const rewards = [...document.querySelectorAll("#bc-rewards .bc-rw")].map((row) => {
      const t = row.querySelector(".bc-type").value, n = row.querySelector(".bc-amt").value.trim().replace(",", ".");
      if (t === "xp") return { xp: n };
      if (t.startsWith("c:")) return { currency: t.slice(2), amount: n };
      return { item: t.slice(2), qty: Number(n) };
    });
    const exp = $("#bc-exp").value;
    return { code: $("#bc-code").value.trim(), num: $("#bc-max").value, rewards, expires_at: exp ? new Date(exp).toISOString() : null };
  }
  async function bcSave() {
    const f = bcCollect();
    if (!f.code) return toast("Впишите код", true);
    if (f.num === "") return toast(bcEdit ? "Укажите, сколько активаций осталось" : "Укажите количество активаций", true);
    if (f.rewards.some((r) => !(Number(r.amount || r.qty || r.xp) > 0))) return toast("Укажите количество для каждой награды", true);
    try {
      let d;
      if (bcEdit) {
        const body = { code: f.code, rewards: f.rewards, remaining: Number(f.num) };
        if (f.expires_at) body.expires_at = f.expires_at; else body.clear_expires = true;
        d = await api(`/admin/bonus/${bcEdit}`, { method: "PUT", body: JSON.stringify(body) });
        toast("Бонус-код сохранён");
      } else {
        d = await api("/admin/bonus", { method: "POST", body: JSON.stringify({ code: f.code, max_activations: Number(f.num), rewards: f.rewards, expires_at: f.expires_at }) });
        toast(`Бонус-код ${f.code} создан`);
      }
      bcEdit = null; bcCodes = d.codes; renderBonusForm(); renderBonusList();
    } catch (e) { toast(e.message, true); }
  }
  async function bcAction(e) {
    const t = (sel) => e.target.closest(sel);
    if (t("#bc-add")) {
      if (document.querySelectorAll("#bc-rewards .bc-rw").length >= 10) return toast("Не больше 10 наград", true);
      return $("#bc-rewards").insertAdjacentHTML("beforeend", bcRow(null));
    }
    if (t("[data-bcdel]")) {
      if (document.querySelectorAll("#bc-rewards .bc-rw").length <= 1) return toast("Нужна хотя бы одна награда", true);
      return t("[data-bcdel]").closest(".bc-rw").remove();
    }
    if (t("#bc-save")) return bcSave();
    if (t("#bc-cancel")) { bcEdit = null; renderBonusForm(); return renderBonusList(); }
    const ed = t("[data-bcedit]");
    if (ed) { bcEdit = Number(ed.dataset.bcedit); renderBonusForm(); renderBonusList(); return $("#bc-form").scrollIntoView({ behavior: "smooth", block: "center" }); }
    const tg_ = t("[data-bctoggle]");
    if (tg_) {
      const c = bcCodes.find((x) => x.id === Number(tg_.dataset.bctoggle));
      if (c.active && !(await ask(`Временно отключить код ${c.code}?`))) return;
      try { bcCodes = (await api(`/admin/bonus/${c.id}`, { method: "PUT", body: JSON.stringify({ active: !c.active }) })).codes; renderBonusList(); toast(c.active ? "Код отключён" : "Код снова активен"); }
      catch (err) { toast(err.message, true); }
      return;
    }
    const rm = t("[data-bcrm]");
    if (rm) {
      const c = bcCodes.find((x) => x.id === Number(rm.dataset.bcrm));
      if (!(await ask(`Удалить бонус-код ${c.code} полностью? История активаций сохранится.`))) return;
      try {
        bcCodes = (await api(`/admin/bonus/${c.id}`, { method: "DELETE" })).codes;
        if (bcEdit === c.id) { bcEdit = null; renderBonusForm(); }
        renderBonusList(); toast("Бонус-код удалён");
      } catch (err) { toast(err.message, true); }
      return;
    }
    const hi = t("[data-bchist]") || t("#bc-allhist");
    if (hi) {
      const id = hi.dataset.bchist ? Number(hi.dataset.bchist) : 0;
      if (bcHist && bcHist.id === id) { bcHist = null; return renderBonusList(); }
      try { bcHist = { id, data: await api(`/admin/bonus/history${id ? `?code_id=${id}` : ""}`) }; renderBonusList(); }
      catch (err) { toast(err.message, true); }
    }
  }

  async function loadAnnouncements() {
    try { renderAnnouncements(await api("/admin/announcements")); } catch (_) {}
  }
  function renderAnnouncements(d) {
    clearTimeout(annPoll);
    const prev = $("#ann-text") ? $("#ann-text").value : "";
    const st = (b) => !b ? "" : ` · рассылка: ${b.status === "sending" ? "идёт" : b.status === "done" ? "готово" : "прервана"} ${b.sent}/${b.total}${b.failed ? `, не доставлено ${b.failed}` : ""}`;
    if (d.announcements.some((a) => a.broadcast && a.broadcast.status === "sending")) annPoll = setTimeout(loadAnnouncements, 2000);
    $("#admin-announce").innerHTML = `
      <div class="adm-stream frame">
        <div class="s-name">📢 ОБЪЯВЛЕНИЕ</div>
        <textarea id="ann-text" class="inp" rows="3" maxlength="3500" placeholder="Например: 🎄 В игре появилась Ялинка! Крути рулетку и наряжай ёлку">${esc(prev)}</textarea>
        <label class="chk"><input type="checkbox" id="ann-game" checked> Показать в игре (плашка в ангаре)</label>
        <label class="chk"><input type="checkbox" id="ann-bot" checked> Разослать в бота (получателей: ${d.recipients})</label>
        <button class="btn block" id="ann-send">📢 ОТПРАВИТЬ</button>
        ${d.bot_enabled ? "" : `<div class="btn-note">BOT_TOKEN не задан — только в игре</div>`}
        ${d.announcements.length ? `<div class="ann-list">${d.announcements.slice(0, 6).map((a) => `
          <div class="hist"><span>${esc(a.text.length > 90 ? a.text.slice(0, 90) + "…" : a.text)}
            <span class="btn-note">${dt(a.created_at)}${a.in_game ? (a.active ? " · в игре" : " · скрыто") : ""}${st(a.broadcast)}</span></span>
            ${a.in_game && a.active ? `<button class="chip danger" data-annhide="${a.id}">скрыть</button>` : ""}</div>`).join("")}</div>` : ""}
      </div>`;
  }
  async function sendAnnouncement() {
    const text = ($("#ann-text").value || "").trim();
    const in_game = $("#ann-game").checked, notify = $("#ann-bot").checked;
    if (!text) return toast("Напишите текст объявления", true);
    if (!in_game && !notify) return toast("Выберите: в игре и/или в бота", true);
    if (!(await ask(notify ? "Отправить объявление всем игрокам в бота?" : "Показать объявление в игре?"))) return;
    try {
      const d = await api("/admin/announcements", { method: "POST", body: JSON.stringify({ text, in_game, notify }) });
      $("#ann-text").value = "";
      renderAnnouncements(d);
      toast(notify ? "Объявление отправлено, рассылка идёт" : "Объявление показано в игре");
      sync();
    } catch (e) { toast(e.message, true); }
  }

  // ---------- события ----------
  document.addEventListener("click", (e) => {
    const up = e.target.closest("[data-upgrade]");
    if (up) { e.stopPropagation(); return upgrade(Number(up.dataset.upgrade), up); }
    const qb = e.target.closest("[data-qty]");
    if (qb) { buyQty = Math.max(1, Math.min(100, buyQty + Number(qb.dataset.qty))); return openItem(currentItem, true); }
    const buy = e.target.closest("[data-buy]");
    if (buy) return buyItem(buy.dataset.buy);
    const op = e.target.closest("[data-open]");
    if (op) return openCase(op.dataset.open);
    const use = e.target.closest("[data-use]");
    if (use) return useItem(use.dataset.use);
    const lk = e.target.closest("[data-locked]");
    if (lk) {
      const t = (state.locked_tanks || []).find((x) => x.tank_id === lk.dataset.locked);
      return toast(t ? t.hint : "Танк заблокирован");
    }
    const tank = e.target.closest("[data-tank]");
    if (tank) return openTank(Number(tank.dataset.tank));
    const tab = e.target.closest("[data-tab]");
    if (tab) { storageTab = tab.dataset.tab; return renderStorage(); }
    const item = e.target.closest("[data-item]");
    if (item) return openItem(item.dataset.item);
    if (e.target.closest("[data-sheet-close]")) return closeSheet();
    const pl = e.target.closest("[data-player]");
    if (pl) return openPlayer(pl.dataset.player);
    const xs = e.target.closest("[data-exset]");
    if (xs) { $("#ex-amount").value = xs.dataset.exset; return window.__exUpd && window.__exUpd(); }
    const xg = e.target.closest("#ex-go");
    if (xg) return doExchange(xg.dataset.exfrom, xg.dataset.exto);
    if (e.target.closest("#buy-line")) return buyLine();
    const nx = e.target.closest("[data-newsx]");
    if (nx) return closeNews(Number(nx.dataset.newsx));
    if (e.target.closest("#ann-send")) return sendAnnouncement();
    const ah = e.target.closest("[data-annhide]");
    if (ah) return api(`/admin/announcements/${ah.dataset.annhide}/hide`, { method: "POST" }).then((d) => { renderAnnouncements(d); sync(); }).catch((er) => toast(er.message, true));
    const ts = e.target.closest("[data-slot]");
    if (ts) return openSlot(Number(ts.dataset.slot));
    const tp = e.target.closest("[data-tplace]");
    if (tp) return placeOrnament(Number(tp.dataset.tplace), tp.dataset.titem);
    if (e.target.closest("#tree-wheel") || e.target.closest("#sheet-wheel")) return openWheel();
    if (e.target.closest("#wheel-x")) { $("#wheel-ov").classList.add("hidden"); return renderTree(); }
    if (e.target.closest("#wheel-spin")) return spinWheel();
    const ua = e.target.closest("[data-useall]");
    if (ua) return useAll(ua.dataset.useall);
    const o5 = e.target.closest("[data-open5]");
    if (o5) return openFive(o5.dataset.open5);
    const pd = e.target.closest("[data-pdays]");
    if (pd) { purchDays = Number(pd.dataset.pdays); return openPurchases(); }
    if (e.target.closest("#admin-purch")) return openPurchases();
    if (e.target.closest("#admin-stars")) return openStars();
    const wg = e.target.closest("#wd-go");
    if (wg) return doWithdraw(wg.dataset.wdcur);
    const eo = e.target.closest("[data-exopen]");
    if (eo) return openExchange(eo.dataset.exopen);
    const cc = e.target.closest(".cur[data-cur]");
    if (cc && catalog.currencies.find((x) => x.id === cc.dataset.cur && (x.withdraw || x.info))) return openCurrency(cc.dataset.cur);
    if (cc) {   // нажатие на любую монету открывает обмен (если для неё есть правило — его, иначе основной)
      const r = (catalog.exchange || []).find((x) => x.from === cc.dataset.cur || x.to === cc.dataset.cur);
      return openExchange(r ? r.from : "pride");
    }
    if (e.target.closest("#don-add")) return addDonation();
    const dd = e.target.closest("[data-deldon]");
    if (dd) return delDonation(Number(dd.dataset.deldon));
    const ps = e.target.closest("[data-psort]");
    if (ps) { playersSort = ps.dataset.psort; document.querySelectorAll("[data-psort]").forEach((b) => b.classList.toggle("on", b === ps)); return loadPlayers($("#admin-q").value); }
    const oc = e.target.closest("[data-ocredit]");
    if (oc) return resolveOrder(Number(oc.dataset.ocredit), true);
    const orj = e.target.closest("[data-oreject]");
    if (orj) return resolveOrder(Number(orj.dataset.oreject), false);
    const of = e.target.closest("[data-ofilter]");
    if (of) { ordersFilter = of.dataset.ofilter; return loadAdminOrders(); }
    const gp = e.target.closest("[data-givepass]");
    if (gp) return givePass(gp.dataset.givepass);
    const cl = e.target.closest("[data-claim]");
    if (cl) return createClaim(cl.dataset.claim);
    const cd = e.target.closest("[data-cdone]");
    if (cd) return resolveClaim(Number(cd.dataset.cdone), true);
    const cr = e.target.closest("[data-crej]");
    if (cr) return resolveClaim(Number(cr.dataset.crej), false);
    const cf = e.target.closest("[data-cfilter]");
    if (cf) { claimsFilter = cf.dataset.cfilter; return loadAdminClaims(); }
    const u = e.target.closest("[data-url]");
    if (u) return openUrl(u.dataset.url);
    const lv = e.target.closest("[data-live]");
    if (lv) return streamLive(lv.dataset.live);
    const en = e.target.closest("[data-end]");
    if (en) return streamEnd(en.dataset.end);
    const pk = e.target.closest("[data-pick]");
    if (pk && $("#g-asset")) { $("#g-asset").value = pk.dataset.pick; updHave(); $("#g-asset").scrollIntoView({ behavior: "smooth", block: "center" }); return; }
    if (e.target.closest("[data-amtclear]")) { $("#g-amount").value = ""; return; }
    if (e.target.closest("[data-grantall]")) return adminGrantAll();
    const gt = e.target.closest("[data-givetank]");
    if (gt) return adminTank(gt.dataset.givetank, true);
    const tt = e.target.closest("[data-taketank]");
    if (tt) return adminTank(tt.dataset.taketank, false);
    const rp = e.target.closest("[data-revokepass]");
    if (rp) return revokePass(rp.dataset.revokepass);
    const amt = e.target.closest("[data-amt]");
    if (amt) { const i = $("#g-amount"); i.value = String((Number(i.value.replace(",", ".")) || 0) + Number(amt.dataset.amt)); return; }
    const gr = e.target.closest("[data-grant]");
    if (gr) return adminGrant(Number(gr.dataset.grant));
    if (e.target.closest("#g-rename")) return adminRename();
    const close = e.target.closest("[data-close]");
    if (close) return $("#" + close.dataset.close).classList.add("hidden");
  });
  $("#sheet-backdrop").addEventListener("click", closeSheet);
  $("#btn-storage").addEventListener("click", () => { renderStorage(); $("#storage").classList.remove("hidden"); });
  $("#btn-nick").addEventListener("click", openProfile);
  $("#btn-rating").addEventListener("click", () => openRating());
  $("#admin-bonus").addEventListener("click", bcAction);
  document.querySelectorAll("[data-rtab]").forEach((b) => b.addEventListener("click", () => openRating(b.dataset.rtab)));
  $("#profile-body").addEventListener("click", (e) => {
    const cp = e.target.closest("[data-copy]");
    if (cp) return copyText(cp.dataset.copy);
    if (e.target.closest("#pf-ava")) return openAvatars();
    if (e.target.closest("#pf-nick")) return openNick(false);
    if (e.target.closest("#pf-share")) return shareRef();
    if (e.target.closest("#pf-rating")) return openRating("ref");
    if (e.target.closest("#bonus-go")) return activateBonus();
  });
  $("#profile-body").addEventListener("input", (e) => { if (e.target.id === "bonus-input") bonusDraft = e.target.value; });
  $("#profile-body").addEventListener("keydown", (e) => { if (e.target.id === "bonus-input" && e.key === "Enter") activateBonus(); });
  $("#ava-grid").addEventListener("click", (e) => { const b = e.target.closest("[data-ava]"); if (b && !b.disabled) pickAvatar(b.dataset.ava); });
  $("#nick-save").addEventListener("click", saveNick);
  $("#nick-input").addEventListener("keydown", (e) => { if (e.key === "Enter") saveNick(); });
  $("#nick-cancel").addEventListener("click", () => { if (!nickForced) $("#nick-modal").classList.add("hidden"); });
  $("#btn-admin").addEventListener("click", openAdmin);
  $("#btn-streams").addEventListener("click", openStreams);
  $("#btn-pass").addEventListener("click", openPass);
  $("#btn-tree").addEventListener("click", openTree);
  $("#globe").addEventListener("click", globeTap);
  document.addEventListener("visibilitychange", () => { if (document.hidden) flushGlobe(); });
  $("#btn-exchange").addEventListener("click", () => openExchange("pride"));
  $("#btn-support").addEventListener("click", openSupport);
  $("#case-skip").addEventListener("click", () => caseFinish && caseFinish());
  $("#admin-me").addEventListener("click", () => openPlayer(state.profile.id));
  $("#admin-q").addEventListener("input", (e) => { clearTimeout(adminTimer); adminTimer = setTimeout(() => loadPlayers(e.target.value), 300); });

  function renderAll() {
    renderProfile(); renderNews(); renderMilestones(); renderTanks(); tickCurrencies(); renderPassBadge();
    if (!$("#pass").classList.contains("hidden")) renderPass();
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
    checkLive(); setInterval(checkLive, 60000);
    if (state.profile && state.profile.is_admin) {
      loadAdminClaims(); loadAdminOrders();
      setInterval(() => { loadAdminClaims(); loadAdminOrders(); }, 60000);
    }
    document.addEventListener("visibilitychange", () => { if (!document.hidden) sync(); });
    // переход из кнопок бота: ?screen=profile / ?screen=rating
    const scr = new URLSearchParams(location.search).get("screen") || (tg && tg.initDataUnsafe && tg.initDataUnsafe.start_param);
    if (scr === "profile" && state && !state.profile.needs_nickname) openProfile();
    if (scr === "rating") openRating("ref");
  }
  boot();
})();
