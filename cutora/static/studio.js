"use strict";
const app = document.querySelector("#app");
const telegram = window.Telegram?.WebApp;
const notice = document.querySelector("#notice");
const titles = {UPLOADED:"Загружен", QUEUED:"В очереди", VALIDATING:"Проверка", PREPROCESSING:"Подготовка", TRANSCRIBING:"Распознавание", ANALYZING:"Монтажный план", RENDERING:"Экспорт", VALIDATING_RESULT:"Проверка экспорта", COMPLETED:"Готов", FAILED:"Ошибка"};
const idle = ["UPLOADED", "COMPLETED", "FAILED"];
const defaults = {cut_mode:"smart", ratio:"9:16", style:"glass", language:"auto", subtitles:true, enhance_audio:false};
let profile, presets, timer, routeNumber = 0;
const esc = value => String(value ?? "").replace(/[&<>"']/g, character => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[character]));
const time = value => Number(value).toFixed(2) + " с";

async function api(path, method = "GET", payload, extraHeaders = {}) {
  const options = {method, headers:extraHeaders};
  if (payload instanceof FormData) options.body = payload;
  else if (payload !== undefined) {
    options.headers = {"Content-Type":"application/json", ...extraHeaders};
    options.body = JSON.stringify(payload);
  }
  const response = await fetch("/api" + path, options);
  if (response.status === 204) return null;
  const body = await response.json();
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "Проверьте введённые данные");
  return body;
}

function showError(error) { notice.textContent = error.message; }
function bind(selector, handler) {
  const element = document.querySelector(selector);
  if (!element) return;
  const event = element.tagName === "FORM" ? "submit" : "click";
  element.addEventListener(event, async action => {
    action.preventDefault();
    notice.textContent = "";
    const buttons = element.matches("button") ? [element] : [...element.querySelectorAll("button")];
    buttons.forEach(button => button.disabled = true);
    try { await handler(element); } catch (error) { showError(error); }
    finally { buttons.forEach(button => button.disabled = false); }
  });
}

function projectList(list) {
  return list.length ? list.map(item => `<a class="panel project" href="#project/${item.id}"><div><strong>${esc(item.name)}</strong><small>${time(item.duration)}</small></div><span class="state">${esc(titles[item.status])} →</span></a>`).join("") :
    '<p>Здесь появятся ваши ролики.</p><a class="button" href="#studio">Загрузить видео</a>';
}

function fields(values, includeAnalysis) {
  const select = (key, label, options) => `<label>${label}<select name="${key}">${Object.entries(options).map(([value, name]) => `<option value="${value}" ${value === values[key] ? "selected" : ""}>${name}</option>`).join("")}</select></label>`;
  return `<fieldset><legend>Параметры</legend><div class="controls">
    ${includeAnalysis ? select("cut_mode", "Нарезка", {smart:"Умная", light:"Лёгкая", none:"Без нарезки"}) + select("language", "Язык", {auto:"Авто", ru:"Русский", en:"Английский"}) : ""}
    ${select("ratio", "Формат", {original:"Оригинал", "9:16":"9:16", "16:9":"16:9", "1:1":"1:1", "4:5":"4:5"})}
    </div></fieldset><fieldset><legend>Оформление субтитров</legend><div class="grid">
    ${Object.entries(presets).map(([key, style]) => `<label class="preset"><span class="preview ${key}" style="--tone:${style.accent}">${style.upper ? "СЕГОДНЯ Я" : "Сегодня я"} <b>${style.upper ? "РАССКАЖУ" : "расскажу"}</b></span><span><input type="radio" name="style" value="${key}" ${values.style === key ? "checked" : ""}> ${({punch:"Punch",glass:"Glass",karaoke:"Karaoke",minimal:"Minimal",bold:"Bold",cinematic:"Cinematic"})[key]}</span></label>`).join("")}
    </div><div class="controls" style="margin-top:1rem">
    <label>Субтитры<input name="subtitles" type="checkbox" ${values.subtitles ? "checked" : ""}></label>
    <label>Цвет акцента<input name="accent" placeholder="Цвет стиля" value="${esc(values.accent)}" pattern="#[0-9a-fA-F]{6}"></label>
    <label>Размер текста<input type="number" min="16" max="160" name="font_size" placeholder="Авто" value="${esc(values.font_size)}"></label>
    </div></fieldset><fieldset><legend>Звук</legend>
    <label><input name="enhance_audio" type="checkbox" ${values.enhance_audio ? "checked" : ""}> Уменьшить шум и выровнять громкость</label>
    </fieldset>`;
}

function settings(form, prior) {
  const data = new FormData(form);
  const value = key => data.get(key) || null;
  return {...prior, ratio:value("ratio"), style:value("style"), subtitles:data.has("subtitles"),
    enhance_audio:data.has("enhance_audio"),
    cut_mode:value("cut_mode") || prior.cut_mode, language:value("language") || prior.language,
    accent:value("accent"), font_size:Number(value("font_size")) || null};
}

async function queue(id, params, key) {
  await api(`/projects/${id}/render`, "POST", params, {"Idempotency-Key":key});
  const destination = "#project/" + id;
  if (location.hash === destination) await route();
  else location.hash = destination;
}

async function studio() {
  app.innerHTML = '<h1>Новый ролик</h1><p>Один файл с аудиодорожкой, от 5 секунд до 5 минут.</p><form id="pick" class="panel"><label class="drop">Выбрать видео<input type="file" name="file" accept="video/*,.mkv,.avi" required></label><p>MP4, MOV, MKV, WEBM, AVI</p><button class="primary">Загрузить и оформить →</button></form>';
  bind("#pick", async form => {
    const {id} = await api("/projects", "POST", new FormData(form));
    location.hash = "#project/" + id;
  });
}

async function details(id, current) {
  const item = await api("/projects/" + id);
  if (current !== routeNumber) return;
  const busy = !idle.includes(item.status);
  const url = "/api/projects/" + id + "/video?v=" + encodeURIComponent(item.result_version || "");
  app.innerHTML = `<h2>${esc(item.name)}</h2><p class="state">${esc(titles[item.status])}</p>
    ${item.error ? `<p role="alert">${esc(item.error)}</p>` : ""}
    ${item.has_result ? `<div class="panel"><video controls playsinline preload="metadata" src="${url}"></video></div>
    <div class="row"><a class="button primary" href="${url}&amp;download=true">Скачать MP4</a>
    <a class="button" id="cover" href="/api/projects/${id}/cover?at=0">Сохранить текущий кадр PNG</a></div>` : ""}
    ${busy ? "" : `<form id="options" style="margin-top:1rem">${fields(item.settings || defaults, !item.has_plan)}<div id="revision"></div><p id="quote" aria-live="polite"></p><button class="primary">${item.has_plan ? "Сохранить и экспортировать" : "Запустить монтаж"}</button></form>
    <details style="margin-top:1rem"><summary>Удалить проект</summary><p>Удалятся исходник, расшифровка и экспорт.</p><button id="delete">Удалить проект</button></details>`}`;
  if (item.has_result) {
    const player = app.querySelector("video");
    const cover = app.querySelector("#cover");
    const selectFrame = () => { cover.href = `/api/projects/${id}/cover?at=${player.currentTime.toFixed(3)}`; };
    player.addEventListener("timeupdate", selectFrame);
    cover.addEventListener("click", selectFrame);
  }
  if (busy) {
    timer = setTimeout(async () => {
      try { await details(id, current); }
      catch (error) { if (current === routeNumber) showError(error); }
    }, 1800);
    return;
  }
  let draft;
  if (item.has_plan) {
    draft = await api(`/projects/${id}/transcript`);
    if (current !== routeNumber) return;
    const reasons = {pause:"Пауза", filler:"Мычание", restart:"Повтор начала слова"};
    document.querySelector("#revision").innerHTML = `<fieldset><legend>Расшифровка по исходным таймкодам</legend>
      <div class="wordlist">${draft.words.map((word, i) => `<label><small>${time(word.start)}</small><input name="word" required maxlength="100" value="${esc(word.text)}" aria-label="Слово ${i + 1}"></label>`).join("") || "<p>Речь не обнаружена.</p>"}</div></fieldset>
      ${draft.cuts.length ? `<fieldset><legend>Восстановить фрагменты</legend>${draft.cuts.map((cut, i) => `<label class="row"><span>${reasons[cut.reason]} · ${time(cut.start)} – ${time(cut.end)}</span><input name="restore" value="${i}" type="checkbox" ${cut.restored ? "checked" : ""}></label>`).join("")}</fieldset>` : ""}`;
  }
  const form = document.querySelector("#options");
  const display = document.querySelector("#quote");
  const submit = form.querySelector("button");
  let revision = 0, ceiling, attempt;
  async function estimate() {
    const number = ++revision;
    submit.disabled = true;
    try {
      const quote = await api(`/projects/${id}/quote`, "POST", settings(form, item.settings || defaults));
      if (number !== revision || current !== routeNumber) return;
      ceiling = quote.credits;
      display.textContent = quote.trial ? "Пробный экспорт с водяным знаком · 0 кредитов" :
        quote.credits ? `Стоимость экспорта · ${quote.credits} кр.` : "";
      submit.disabled = false;
    } catch (error) {
      if (number === revision && current === routeNumber) showError(error);
    }
  }
  form.addEventListener("change", estimate);
  void estimate();
  bind("#options", async form => {
    const params = {...settings(form, item.settings || defaults), max_credits:ceiling};
    const signature = JSON.stringify(params);
    if (attempt?.signature !== signature) {
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      attempt = {signature, key:Array.from(bytes, byte => byte.toString(16).padStart(2,"0")).join("")};
    }
    if (draft) {
      const data = new FormData(form);
      await api(`/projects/${id}/transcript`, "PATCH", {words:data.getAll("word"), restored:data.getAll("restore").map(Number)});
    }
    try { await queue(id, params, attempt.key); }
    catch (error) { void estimate(); throw error; }
  });
  bind("#delete", async () => { await api("/projects/" + id, "DELETE"); location.hash = "#projects"; });
}

async function route() {
  clearTimeout(timer);
  const current = ++routeNumber;
  const [page, id] = (location.hash.slice(1) || "home").split("/");
  document.querySelectorAll("nav a").forEach(link => {
    if (link.hash === "#" + (page === "project" ? "projects" : page)) link.setAttribute("aria-current","page");
    else link.removeAttribute("aria-current");
  });
  if (!profile) return;
  try {
    if (page === "studio") return await studio();
    if (page === "project" && /^[a-f0-9]{32}$/.test(id)) return await details(id, current);
    if (page === "profile") {
      const wallet = await api("/wallet/balance");
      if (current !== routeNumber) return;
      app.innerHTML = `<h1>Профиль</h1><div class="panel"><strong>${profile.owner ? "Telegram ID " + profile.owner : "Локальный режим"}</strong><p>Доступ к роликам привязан к этому аккаунту.</p></div>
        ${wallet.enabled ? `<section class="panel"><h2>${wallet.available} кр.</h2>
        ${wallet.trial ? "<p>Доступен один пробный экспорт для Glass или Minimal, до 60 секунд.</p>" : ""}
        <button id="purchase" class="primary">${wallet.pack} кр. за ${wallet.stars} Stars</button></section>
        ${wallet.operations.length ? `<h2>Операции</h2>${wallet.operations.map(tx => `<div class="panel row"><span>${tx.operation === "export" ? "Экспорт" : "Пополнение"}</span><strong>${tx.credits > 0 ? "+" : ""}${tx.credits} кр.</strong></div>`).join("")}` : ""}` : ""}`;
      bind("#purchase", async () => {
        if (!telegram?.openInvoice) throw new Error("Откройте профиль в Telegram");
        const {url} = await api("/payments/invoice", "POST");
        telegram.openInvoice(url, status => {
          if (status === "paid") {
            notice.textContent = "Оплата принята. Зачисление может занять несколько секунд.";
            [1000, 3500, 8000].forEach(delay => setTimeout(() => {
              if (location.hash === "#profile") void route();
            }, delay));
          }
        });
      });
      if (profile.admin) {
        const overview = await api("/admin/overview");
        if (current !== routeNumber) return;
        app.insertAdjacentHTML("beforeend", `<section class="panel"><h2>Администрирование</h2><p>Пользователи с проектами · ${overview.users}</p><p>Оплачено · ${overview.paid_stars} Stars</p>
          ${Object.entries(overview.projects).map(([status, count]) => `<div class="row"><span>${esc(titles[status] || status)}</span><strong>${count}</strong></div>`).join("")}</section>`);
      }
      return;
    }
    const items = await api("/projects");
    if (current !== routeNumber) return;
    if (page === "projects" || page === "results") {
      app.innerHTML = `<h1>${page === "results" ? "Результаты" : "Проекты"}</h1>${projectList(page === "results" ? items.filter(item => item.has_result) : items)}`;
      return;
    }
    app.innerHTML = '<section class="hero"><div class="wave" aria-hidden="true"></div><h1>Монтаж<br>в ритме речи</h1><p>Сократите паузы, оформите субтитры и получите MP4 для любой площадки.</p><a class="button primary" href="#studio">Новый ролик →</a></section><h2>Последние проекты</h2>' + projectList(items.slice(0, 4));
  } catch (error) {
    if (current === routeNumber) { app.innerHTML = "<h2>Не удалось открыть раздел</h2>"; showError(error); }
  }
}

async function init() {
  telegram?.ready();
  telegram?.expand();
  try {
    if (telegram?.initData) await api("/auth/telegram", "POST", {init_data:telegram.initData});
    profile = await api("/users/me");
  } catch {
    if (telegram?.initData) {
      app.innerHTML = "<h2>Сессия Telegram истекла</h2><p>Закройте и снова откройте Cutora AI в боте.</p>";
      return;
    }
    app.innerHTML = '<h1>Вход в студию</h1><p>Откройте Cutora AI через Telegram. Для локального запуска используйте ключ разработчика.</p><form class="panel" id="login"><label>Локальный ключ <input name="key" type="password" required></label> <button class="primary">Войти</button></form>';
    bind("#login", async form => { await api("/auth/telegram","POST",{local_key:new FormData(form).get("key")}); await init(); });
    return;
  }
  document.querySelector("#connection").textContent = profile.owner ? "" : "Локальный режим";
  presets = await api("/styles");
  await route();
}
window.addEventListener("hashchange", route);
init().catch(showError);
