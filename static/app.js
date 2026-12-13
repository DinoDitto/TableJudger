"use strict";
/* TableJudger 前端：純 JavaScript，無需建置工具。 */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const QUICK_QUESTIONS = ["這回合我能做什麼？", "我的上一步有做錯嗎？", "現在輪到誰、該做什麼？", "怎樣算贏？"];
const EMPTY_THREAD = $("#thread").innerHTML;

const state = {
  games: [],
  game: null,
  loadedId: null,
  tab: "judge",
  tutorial: null,
  step: 0,
  inPreIntro: true,
  setupDone: {},
  explain: {}, // step (-1 for preintro, 0..4 for steps) -> { text, times, done }
  sessionId: null,
  cards: [],
  busy: false,
  tts: localStorage.getItem("tj.tts") === "1",
  match: null,
  houseRules: [],
  houseGroup: "全部",
  health: null,
  timer: null,
};

/* ============================== API ============================== */
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      msg = j.detail || msg;
    } catch {}
    throw new Error(msg);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("json") ? res.json() : res.text();
}
const jsonBody = (method, body) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** POST 並讀取 Server-Sent Events 串流。 */
async function sse(path, body, onEvent) {
  const res = await fetch(path, jsonBody("POST", body));
  if (!res.ok) {
    let msg = `${res.status}`;
    try {
      msg = (await res.json()).detail || msg;
    } catch {}
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, i);
      buf = buf.slice(i + 2);
      for (const line of chunk.split("\n")) if (line.startsWith("data: ")) onEvent(JSON.parse(line.slice(6)));
    }
  }
}

/* ============================== 小工具 ============================== */
/** 讓螢幕閱讀器念出訊息（先清空再填，同一句話重複也會念）。 */
function announce(msg) {
  const el = $("#sr-live");
  el.textContent = "";
  requestAnimationFrame(() => (el.textContent = msg));
}

let toastTimer;
function toast(msg, ms = 2800) {
  const el = $("#toast");
  el.textContent = msg;
  el.hidden = false;
  announce(msg);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), ms);
}

/** 在表單裡顯示錯誤訊息；msg 為空就收起來。 */
function formError(form, msg = "") {
  const el = $(".form-error", form);
  if (!el) return msg && toast(msg);
  el.textContent = msg;
  el.hidden = !msg;
}

const reduceMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

let sheetOpener = null;
function openSheet(html) {
  const sheet = $("#sheet");
  if (sheet.hidden) sheetOpener = document.activeElement;
  sheet.innerHTML = html;
  const title = $("h2", sheet);
  if (title) {
    title.id = "sheet-title";
    sheet.setAttribute("aria-labelledby", "sheet-title");
  } else sheet.removeAttribute("aria-labelledby");
  sheet.hidden = false;
  $("#sheet-backdrop").hidden = false;
  // 面板打開時，後面的畫面不能被點到或用 Tab 走到
  $$(".view").forEach((v) => (v.inert = true));
  $$("[data-close]", sheet).forEach((b) => (b.onclick = closeSheet));
  // 聚焦面板本身而不是輸入框，手機才不會一打開就跳出鍵盤
  sheet.tabIndex = -1;
  sheet.focus({ preventScroll: true });
  return sheet;
}
function closeSheet() {
  const sheet = $("#sheet");
  if (sheet.hidden) return;
  $$("audio", sheet).forEach((a) => a.pause());
  sheet.hidden = true;
  $("#sheet-backdrop").hidden = true;
  sheet.innerHTML = "";
  $$(".view").forEach((v) => (v.inert = false));
  if (sheetOpener?.isConnected) sheetOpener.focus({ preventScroll: true });
  sheetOpener = null;
}
$("#sheet-backdrop").onclick = closeSheet;
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("#sheet").hidden) closeSheet();
});

function schedule(fn, ms) {
  clearTimeout(state.timer);
  state.timer = setTimeout(fn, ms);
}
function stopPoll() {
  clearTimeout(state.timer);
}

const nearBottom = () => window.innerHeight + window.scrollY >= document.body.scrollHeight - 260;
const toBottom = () => window.scrollTo({ top: document.body.scrollHeight });

/* ============================== 語音 ============================== */
const Speech = {
  voice: null,
  ok: "speechSynthesis" in window,
  init() {
    if (!this.ok) return;
    const pick = () => {
      const vs = speechSynthesis.getVoices();
      this.voice = vs.find((v) => /zh[-_]TW/i.test(v.lang)) || vs.find((v) => /^zh/i.test(v.lang)) || null;
    };
    pick();
    speechSynthesis.onvoiceschanged = pick;
  },
  speak(text) {
    if (!this.ok || !text) return;
    speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text.slice(0, 600));
    u.lang = this.voice?.lang || "zh-TW";
    if (this.voice) u.voice = this.voice;
    u.rate = 1.05;
    speechSynthesis.speak(u);
  },
  stop() {
    if (this.ok) speechSynthesis.cancel();
  },
};

const Recognizer = window.SpeechRecognition || window.webkitSpeechRecognition;
const Listen = {
  supported: !!Recognizer,
  rec: null,
  active: false,
  start(onDone) {
    Speech.stop();
    const rec = new Recognizer();
    rec.lang = "zh-TW";
    rec.interimResults = true;
    rec.continuous = true;
    let finalText = "";
    let interim = "";
    let cancelled = false;
    rec.onresult = (e) => {
      finalText = "";
      interim = "";
      for (const r of e.results) (r.isFinal ? (finalText += r[0].transcript) : (interim += r[0].transcript));
      $("#listen-text").textContent = finalText + interim || "聆聽中…";
    };
    rec.onerror = (e) => {
      if (e.error === "not-allowed" || e.error === "service-not-allowed")
        toast("無法使用麥克風。手機請用 HTTPS 網址開啟，並允許麥克風權限。", 4500);
      else if (!["no-speech", "aborted"].includes(e.error)) toast("語音辨識錯誤：" + e.error);
    };
    rec.onend = () => {
      this.active = false;
      this.rec = null;
      $("#listen-overlay").hidden = true;
      if (!cancelled) onDone((finalText + interim).trim());
    };
    rec.cancel = () => {
      cancelled = true;
      rec.abort();
    };
    this.rec = rec;
    this.active = true;
    $("#listen-text").textContent = "聆聽中…";
    $("#listen-overlay").hidden = false;
    try {
      rec.start();
    } catch {
      this.active = false;
      $("#listen-overlay").hidden = true;
    }
  },
  stop() {
    this.rec?.stop();
  },
};

/** 按住說話、放開送出。 */
function bindHold(btn, onText) {
  if (!Listen.supported) {
    btn.onclick = () => {
      toast("這個瀏覽器不支援語音輸入，請用打字（建議用 Chrome 或 Safari）", 3500);
      $("#ask-input").focus();
    };
    return;
  }
  const end = () => {
    btn.classList.remove("listening");
    if (Listen.active) Listen.stop();
  };
  const begin = () => {
    if (Listen.active) return;
    btn.classList.add("listening");
    Listen.start((text) => {
      btn.classList.remove("listening");
      if (text) onText(text);
      else toast("沒聽到聲音，再試一次");
    });
  };
  btn.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    if (Listen.active) return;
    // 手指或滑鼠移出按鈕再放開，仍算放開（不會卡在聆聽中）
    btn.setPointerCapture?.(e.pointerId);
    begin();
  });
  btn.addEventListener("pointerup", end);
  btn.addEventListener("pointercancel", end);
  btn.addEventListener("lostpointercapture", end);
  btn.addEventListener("contextmenu", (e) => e.preventDefault());
  // 鍵盤：按住空白鍵或 Enter 說話，放開送出
  const isHoldKey = (e) => e.key === " " || e.key === "Enter";
  btn.addEventListener("keydown", (e) => {
    if (!isHoldKey(e)) return;
    e.preventDefault();
    if (!e.repeat) begin();
  });
  btn.addEventListener("keyup", (e) => {
    if (!isHoldKey(e)) return;
    e.preventDefault();
    end();
  });
  btn.addEventListener("blur", end);
}

/** 點一下麥克風：把說的話填進指定輸入框。 */
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-mic-target]");
  if (!btn) return;
  const target = $(btn.dataset.micTarget);
  if (!Listen.supported) return toast("這個瀏覽器不支援語音輸入");
  if (Listen.active) return Listen.stop();
  Listen.start((text) => {
    if (text && target) target.value = (target.value ? target.value + " " : "") + text;
  });
});

/* ============================== 深淺色 ============================== */
const THEME_LABEL = { auto: "自動", light: "淺色", dark: "深色" };
const THEME_ICON = {
  auto: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8" /><path d="M12 4a8 8 0 010 16z" fill="currentColor" /></svg>`,
  light: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></svg>`,
  dark: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 14.5A8 8 0 019.5 4a8 8 0 1010.5 10.5z" /></svg>`,
};
/** 套用目前的外觀設定（tjTheme 定義在 index.html 的 <head>），並更新首頁右上角的按鈕。 */
function renderTheme() {
  const pref = window.tjTheme();
  const btn = $("#btn-theme");
  btn.innerHTML = `${THEME_ICON[pref]}<span>${THEME_LABEL[pref]}</span>`;
  btn.setAttribute("aria-label", `外觀：${THEME_LABEL[pref]}，點一下切換`);
}
$("#btn-theme").onclick = () => {
  const order = ["auto", "light", "dark"];
  const next = order[(order.indexOf(window.tjTheme()) + 1) % order.length];
  localStorage.setItem("tj.theme", next);
  renderTheme();
  const now = document.documentElement.dataset.theme === "light" ? "淺色" : "深色";
  toast(next === "auto" ? `外觀：跟著手機設定（現在是${now}）` : `外觀：${THEME_LABEL[next]}`);
};
// 選「自動」時，手機切換深淺色（例如日落自動切換）畫面跟著變
matchMedia("(prefers-color-scheme: light)").addEventListener("change", renderTheme);
renderTheme();

/* ============================== 卡牌名稱上色 ============================== */
// 卡名清單來自 5 分鐘教學（AI 依規則書整理，每張卡一個顏色），所以任何遊戲都適用
const TERM_COLORS = ["red", "orange", "yellow", "green", "teal", "blue", "purple", "pink", "brown", "gray"];
let termMatcher = null; // { re, color: Map<名稱, 顏色>, term: Map<名稱, termObj> }

function buildTerms() {
  const color = new Map();
  const term = new Map();
  for (const t of state.tutorial?.data?.terms || []) {
    const c = TERM_COLORS.includes(t.color) ? t.color : "gray";
    for (const n of [t.name, ...(t.aliases || [])]) {
      const s = String(n || "").trim();
      if (s.length >= 2 && !color.has(s)) {
        color.set(s, c);
        term.set(s, t);
      }
    }
  }
  if (!color.size) return (termMatcher = null);
  // 長的先比對：「爆炸小小兵卡」優先於「爆炸小小兵」
  const names = [...color.keys()].sort((a, b) => b.length - a.length).map((s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  termMatcher = { re: new RegExp(names.join("|"), "g"), color, term };
}

/** 把 root 裡文字中的卡名包成有顏色的 <span>。有功能說明時升級為可點擊標籤。 */
function highlightTerms(root) {
  if (!termMatcher || !root) return;
  const { re, color, term } = termMatcher;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.parentElement?.closest("button, input, textarea, .term, .trail") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  const hits = [];
  for (let n; (n = walker.nextNode()); ) {
    re.lastIndex = 0;
    if (re.test(n.data)) hits.push(n);
  }
  for (const n of hits) {
    const frag = document.createDocumentFragment();
    let last = 0;
    n.data.replace(re, (m, at) => {
      frag.append(n.data.slice(last, at));
      const span = document.createElement("span");
      const info = term.get(m);
      const clickable = !!(info && (info.brief || info.timing || info.refs?.length));
      span.className = `term c-${color.get(m)}${clickable ? " term-btn" : ""}`;
      span.textContent = m;
      if (clickable) {
        span.dataset.term = info.name;
        span.setAttribute("role", "button");
        span.tabIndex = 0;
        span.title = "點一下查看功能說明";
      }
      frag.append(span);
      last = at + m.length;
      return m;
    });
    frag.append(n.data.slice(last));
    n.replaceWith(frag);
  }
}

function houseRulesForTerm(t) {
  if (!t || !state.houseRules?.length) return [];
  const names = [t.name, ...(t.aliases || [])].map((s) => String(s || "").trim()).filter((s) => s.length >= 2);
  if (!names.length) return [];
  return state.houseRules.filter(
    (r) => r.enabled && names.some((n) => (r.text || "").includes(n) || (r.overrides || "").includes(n))
  );
}

function openTermSheet(name) {
  const t = (state.tutorial?.data?.terms || []).find((x) => x.name === name);
  if (!t) return;
  const c = TERM_COLORS.includes(t.color) ? t.color : "gray";
  const hr = houseRulesForTerm(t);
  const sheet = openSheet(`
    <h2><span class="term c-${c}">${esc(t.name)}</span>${t.category ? ` <span class="muted" style="font-size:.85rem">${esc(t.category)}</span>` : ""}</h2>
    ${t.timing ? `<p><span class="card-timing">${esc(t.timing)}</span></p>` : ""}
    ${
      hr.length
        ? `<div class="house-notice" style="margin:.6rem 0">
            <div class="house-notice-head"><strong>⚖️ 本桌家規已調整此卡用法</strong></div>
            <ul>${hr
              .map((r) => `<li>#${r.id} ${esc(r.text)}${r.overrides ? `<br><span class="muted">原規則：${esc(r.overrides)}</span>` : ""}</li>`)
              .join("")}</ul>
          </div>`
        : ""
    }
    <p class="say-text">${esc(t.brief || "規則書沒有額外的功能簡介。")}</p>
    ${t.aliases?.length ? `<p class="muted" style="font-size:.85rem">常見簡稱：${esc(t.aliases.join("、"))}</p>` : ""}
    <div class="refs">${refChips(t.refs)}</div>
    <div class="row-gap" style="margin-top:1rem">
      <button class="btn primary" id="term-ask">問 AI 裁判這張卡</button>
      <button class="btn ghost" data-close>關閉</button>
    </div>`);
  $$(".ref-chip", sheet).forEach((b) => (b.onclick = () => showRef(b.dataset.ref)));
  $("#term-ask", sheet).onclick = () => {
    closeSheet();
    ask(`「${t.name}」怎麼用？有什麼限制或容易搞錯的地方？`);
  };
}

document.addEventListener("click", (e) => {
  const el = e.target.closest(".term-btn");
  if (el?.dataset.term) openTermSheet(el.dataset.term);
});
document.addEventListener("keydown", (e) => {
  if ((e.key === "Enter" || e.key === " ") && e.target.classList?.contains("term-btn")) {
    e.preventDefault();
    openTermSheet(e.target.dataset.term);
  }
});

function groupTerms(terms) {
  const map = new Map();
  for (const t of terms) {
    const cat = (t.category || "").trim() || "核心項目";
    if (!map.has(cat)) map.set(cat, []);
    map.get(cat).push(t);
  }
  return [...map.entries()];
}

function renderCardItems(terms, openAll = false) {
  const groups = groupTerms(terms);
  const expandAll = openAll || terms.length <= 8;
  return `<div class="card-groups">${groups
    .map(
      ([cat, items], idx) => `<details class="card-group" ${expandAll || idx === 0 ? "open" : ""}>
      <summary><span>${esc(cat)}</span><span class="cg-count">${items.length} 項</span></summary>
      <div class="card-list">${items
        .map((t) => {
          const c = TERM_COLORS.includes(t.color) ? t.color : "gray";
          const hr = houseRulesForTerm(t);
          return `<div class="card-item c-${c}" style="--tc:var(--c-${c})">
            <div class="card-item-head">
              <span class="term c-${c}">${esc(t.name)}</span>
              ${t.timing ? `<span class="card-timing">${esc(t.timing)}</span>` : ""}
              ${hr.length ? `<span class="card-timing house-tag">家規調整</span>` : ""}
            </div>
            ${
              hr.length
                ? hr.map((r) => `<div class="card-house-note"><strong>家規 #${r.id}：</strong>${esc(r.text)}</div>`).join("")
                : ""
            }
            ${t.brief ? `<p class="card-brief">${esc(t.brief)}</p>` : `<p class="card-brief muted">（舊版資料，重新產生教學後會補上功能說明）</p>`}
            <div class="card-item-foot">
              <div class="refs">${refChips(t.refs)}</div>
              <button type="button" class="btn ghost btn-xs" data-card-ask="${esc(t.name)}">問裁判</button>
            </div>
          </div>`;
        })
        .join("")}</div></details>`
    )
    .join("")}</div>`;
}

function openGlossarySheet() {
  const terms = state.tutorial?.data?.terms || [];
  if (!terms.length) return toast("教學準備完成後，這裡會顯示卡牌與核心配件小抄");
  const label = state.tutorial?.data?.card_intro?.label || "卡牌與配件";
  const hasBrief = terms.some((t) => t.brief);
  const sheet = openSheet(`
    <h2>${esc(label)}小抄</h2>
    <p class="muted">對局中隨時查功能，點頁碼看原文，不確定就按「問裁判」。</p>
    ${hasBrief ? "" : `<div class="row-gap" style="margin:.4rem 0"><span class="muted">目前為舊版教學資料，尚無功能簡介。</span><button class="btn ghost btn-xs" id="g-regen">重新產生</button></div>`}
    <input id="g-search" class="glossary-search" placeholder="搜尋卡名、分類或功能…" autocomplete="off" />
    <div id="g-body"></div>
    <div class="close-row"><button class="btn block" data-close>關閉</button></div>`);

  const draw = (q = "") => {
    const kw = q.trim().toLowerCase();
    const filtered = kw
      ? terms.filter((t) => [t.name, ...(t.aliases || []), t.category, t.brief, t.timing].join(" ").toLowerCase().includes(kw))
      : terms;
    const body = $("#g-body", sheet);
    body.innerHTML = filtered.length ? renderCardItems(filtered, !!kw) : `<p class="muted">找不到符合「${esc(q)}」的項目。</p>`;
    $$(".ref-chip", body).forEach((b) => (b.onclick = () => showRef(b.dataset.ref)));
    $$("[data-card-ask]", body).forEach(
      (b) =>
        (b.onclick = () => {
          closeSheet();
          ask(`「${b.dataset.cardAsk}」怎麼用？有什麼限制或容易搞錯的地方？`);
        })
    );
  };
  $("#g-search", sheet).oninput = (e) => draw(e.target.value);
  $("#g-regen", sheet)?.addEventListener("click", () => {
    closeSheet();
    regenerateTutorial();
  });
  draw();
}
$("#btn-glossary").onclick = openGlossarySheet;

/* ============================== 路由 ============================== */
function route() {
  const m = location.hash.match(/^#\/g\/([a-f0-9]+)(?:\/(\w+))?/);
  if (m) openGame(m[1], m[2] || "teach");
  else showHome();
}
window.addEventListener("hashchange", route);

/* ============================== 首頁 ============================== */
async function showHome() {
  stopPoll();
  $("#view-game").hidden = true;
  $("#view-home").hidden = false;
  try {
    await refreshGames();
  } catch (err) {
    toast("讀取遊戲清單失敗：" + err.message);
  }
}

/** 表單轉 FormData，去掉沒選檔案的欄位（選填的錄音欄）。 */
function uploadData(form) {
  const fd = new FormData();
  for (const [k, v] of new FormData(form)) if (!(v instanceof File) || v.size > 0) fd.append(k, v);
  return fd;
}

async function refreshGames() {
  if ($("#view-home").hidden) return;
  state.games = await api("/api/games");
  const el = $("#game-list");
  el.innerHTML = state.games.length
    ? state.games
        .map(
          (g) => `<button class="game-card" data-id="${g.id}">
            <span><strong>${esc(g.name)}</strong>
            <span class="meta">${g.files.length} 個檔案 · ${g.page_count || 0} 頁${g.media?.length ? ` · ${g.media.length} 段錄音` : ""}</span></span>
            <span class="state ${g.status}">${{ ready: "可以開始", indexing: "讀取中…", error: "發生錯誤", empty: "沒有檔案" }[g.status] || g.status}</span>
          </button>`
        )
        .join("")
    : `<p class="muted" style="padding:0 .25rem">還沒有遊戲。從下面上傳第一本規則書吧。</p>`;
  $$(".game-card", el).forEach((b) => (b.onclick = () => (location.hash = `#/g/${b.dataset.id}/teach`)));
  if (state.games.some((g) => g.status === "indexing")) schedule(refreshGames, 2500);
}

$("#new-game").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const btn = $("button[type=submit]", form);
  btn.disabled = true;
  btn.textContent = "上傳中…";
  formError(form);
  try {
    const g = await api("/api/games", { method: "POST", body: uploadData(form) });
    form.reset();
    location.hash = `#/g/${g.id}/teach`;
  } catch (err) {
    formError(form, err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "上傳並讀取規則書";
  }
};

/* ============================== 遊戲頁 ============================== */
async function openGame(id, tab) {
  stopPoll();
  if (state.loadedId !== id) {
    let game;
    try {
      game = await api(`/api/games/${id}`);
    } catch (err) {
      toast(err.message);
      location.hash = "#/";
      return;
    }
    let setupDone = {};
    try {
      setupDone = JSON.parse(sessionStorage.getItem(`tj.chk.${id}`) || "{}");
    } catch {}
    Object.assign(state, {
      game,
      loadedId: id,
      cards: [],
      tutorial: null,
      explain: {},
      step: +sessionStorage.getItem(`tj.step.${id}`) || 0,
      inPreIntro: sessionStorage.getItem(`tj.inpre.${id}`) !== "0",
      setupDone,
      sessionId: sessionStorage.getItem(`tj.sid.${id}`),
      match: loadMatch(id),
      houseRules: [],
      houseGroup: "全部",
    });
    buildTerms();
    $("#thread").innerHTML = EMPTY_THREAD;
    $("#game-name").textContent = game.name;
    $("#house-export").href = `/api/games/${id}/house_rules/export`;
    updateWrongLatest();
    loadHouseRules();
  }
  $("#view-home").hidden = true;
  $("#view-game").hidden = false;
  renderTurn();
  renderTts();
  setTab(tab);
  tick();
}

function setTab(tab) {
  if (!["teach", "judge", "house", "book"].includes(tab)) tab = "judge";
  state.tab = tab;
  history.replaceState(null, "", `#/g/${state.game.id}/${tab}`);
  for (const t of ["teach", "judge", "house", "book"]) $(`#tab-${t}`).hidden = t !== tab;
  $$(".tabbar button").forEach((b) => {
    const on = b.dataset.tab === tab;
    b.classList.toggle("active", on);
    if (on) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  $("#composer").hidden = !(tab === "judge" || tab === "teach");
  if (tab === "teach") renderTeach();
  if (tab === "house") renderHouse();
  if (tab === "book") renderBook();
  if (tab === "judge") toBottom();
  else window.scrollTo({ top: 0 });
}
$$(".tabbar button").forEach((b) => (b.onclick = () => setTab(b.dataset.tab)));
$("#btn-back").onclick = () => (location.hash = "#/");

/** 輪詢索引與教學的進度。 */
async function tick() {
  const id = state.game?.id;
  if (!id || $("#view-game").hidden) return;
  try {
    const [g, t] = await Promise.all([api(`/api/games/${id}`), api(`/api/games/${id}/tutorial`)]);
    if (state.game?.id !== id) return;
    const tutorialChanged = !state.tutorial || state.tutorial.status !== t.status || state.tutorial.updated_at !== t.updated_at;
    const statusChanged = state.game.status !== g.status || state.game.status_detail !== g.status_detail;
    // 只播報「讀取完成／失敗、教學好了」這種轉折，不念每一次進度
    if (state.game.status === "indexing" && g.status === "ready") announce("規則書讀取完成，可以開始了");
    if (state.game.status !== "error" && g.status === "error") announce("讀取規則書失敗：" + (g.error || ""));
    if (state.tutorial?.status === "generating" && t.status === "ready") announce("五分鐘教學準備好了");
    state.game = g;
    state.tutorial = t;
    if (tutorialChanged) {
      buildTerms();
      renderChips();
      // 教學（卡名清單）晚一步到時，已經顯示的回答和家規也補上顏色
      highlightTerms($("#thread"));
      highlightTerms($("#house-list"));
    }
    renderStatus();
    if (state.tab === "teach" && (tutorialChanged || statusChanged)) renderTeach();
    if (state.tab === "book" && statusChanged) renderBook();
    if (g.status === "indexing" || t.status === "generating") schedule(tick, 2000);
  } catch (err) {
    schedule(tick, 5000);
  }
}

function renderStatus() {
  const g = state.game;
  const el = $("#game-status");
  el.classList.remove("error");
  if (g.status === "indexing") {
    el.textContent = `正在讀取規則書：${g.status_detail || "處理中…"}`;
    el.hidden = false;
  } else if (g.status === "error") {
    el.textContent = `讀取規則書失敗：${g.error}`;
    el.classList.add("error");
    el.hidden = false;
  } else if (g.status === "ready" && g.status_detail) {
    el.textContent = g.status_detail;
    el.hidden = false;
  } else el.hidden = true;
}

function renderTts() {
  $("#btn-tts").classList.toggle("on", state.tts);
}
$("#btn-tts").onclick = () => {
  state.tts = !state.tts;
  localStorage.setItem("tj.tts", state.tts ? "1" : "0");
  renderTts();
  if (!state.tts) Speech.stop();
  toast(state.tts ? "會自動念出回答" : "已關閉自動朗讀");
};

/* ============================== 對局狀態 ============================== */
const defaultMatch = () => ({ players: [], current: 0, round: 1, log: [] });
function loadMatch(id) {
  try {
    return { ...defaultMatch(), ...JSON.parse(localStorage.getItem(`tj.match.${id}`)) };
  } catch {
    return defaultMatch();
  }
}
function saveMatch() {
  localStorage.setItem(`tj.match.${state.game.id}`, JSON.stringify(state.match));
  renderTurn();
  if (state.tab === "teach") renderTeach();
}
function curPlayer() {
  const p = state.match.players;
  return p.length ? p[state.match.current % p.length] : "";
}
function renderTurn() {
  const m = state.match;
  $("#turn-pill").textContent = m.players.length ? `輪到：${curPlayer()} · 第 ${m.round} 回合` : "設定玩家與對局紀錄";
}
function nextPlayer() {
  const m = state.match;
  if (!m.players.length) return;
  m.current = (m.current + 1) % m.players.length;
  if (m.current === 0) m.round++;
  saveMatch();
}
function matchPayload() {
  const m = state.match;
  if (!m.players.length && !m.log.length) return null;
  return { players: m.players, current: m.current, round: m.round, log: m.log.slice(-12) };
}

function openMatchSheet(focusEntry = false) {
  const m = state.match;
  const sheet = openSheet(`
    <h2>對局紀錄</h2>
    <p class="muted">記下每一步，問「我的上一步有做錯嗎？」時，AI 會拿紀錄對照規則檢查。</p>
    <label class="field"><span>玩家（依座位順序，用逗號或空白分隔）</span>
      <input id="m-players" autocomplete="off" value="${esc(m.players.join("、"))}" placeholder="例如：小明、小華、阿美" /></label>
    <div class="row-gap">
      <button class="btn primary" id="m-next">下一位</button>
      <button class="btn ghost" id="m-reset">新的一局</button>
    </div>
    <h3 style="margin-top:1rem" id="m-who"></h3>
    <div class="input-row">
      <input id="m-entry" placeholder="例如：移動 2 步，拿了紅色牌" aria-label="這一步做了什麼" autocomplete="off" enterkeyhint="done" />
      <button type="button" class="icon-btn" data-mic-target="#m-entry" aria-label="用說的">
        <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0014 0M12 18v3" /></svg></button>
      <button class="btn" id="m-add">記錄</button>
    </div>
    <div class="log-list" id="m-log"></div>
    <div class="close-row"><button class="btn block" data-close>完成</button></div>`);

  const renderLog = () => {
    $("#m-who", sheet).textContent = m.players.length ? `輪到 ${curPlayer()}（第 ${m.round} 回合）` : "紀錄";
    $("#m-log", sheet).innerHTML =
      m.log
        .map(
          (e, i) => `<div class="log-item"><span>第 ${e.round} 回合 ${esc(e.player)}：${esc(e.text)}</span>
          <button class="icon-btn" data-del="${i}" aria-label="刪除"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div>`
        )
        .reverse()
        .join("") || `<p class="muted">還沒有紀錄。</p>`;
    $$("[data-del]", sheet).forEach(
      (b) =>
        (b.onclick = () => {
          m.log.splice(+b.dataset.del, 1);
          saveMatch();
          renderLog();
        })
    );
  };
  $("#m-players", sheet).onchange = (e) => {
    m.players = e.target.value.split(/[,，、\s]+/).map((s) => s.trim()).filter(Boolean);
    m.current = m.players.length ? m.current % m.players.length : 0;
    saveMatch();
    renderLog();
  };
  $("#m-next", sheet).onclick = () => {
    nextPlayer();
    renderLog();
  };
  $("#m-reset", sheet).onclick = () => {
    if (!confirm("清除紀錄，開始新的一局？")) return;
    Object.assign(m, { current: 0, round: 1, log: [] });
    saveMatch();
    renderLog();
  };
  const add = () => {
    const input = $("#m-entry", sheet);
    const text = input.value.trim();
    if (!text) return;
    m.log.push({ round: m.round, player: curPlayer() || "玩家", text });
    input.value = "";
    saveMatch();
    renderLog();
  };
  $("#m-add", sheet).onclick = add;
  $("#m-entry", sheet).onkeydown = (e) => e.key === "Enter" && add();
  renderLog();
  if (focusEntry) $("#m-entry", sheet).focus();
}
$("#turn-pill").onclick = () => openMatchSheet();

/* ============================== 裁判問答 ============================== */
const chips = $("#quick-chips");
function renderChips() {
  // 教學裡整理出的「對局常見問題」優先放前面
  const faq = (state.tutorial?.data?.faq || []).map((f) => f.question);
  const qs = [...new Set([...faq.slice(0, 4), ...QUICK_QUESTIONS])];
  chips.innerHTML =
    `<button class="chip" data-log>記錄這一步</button>` + qs.map((q) => `<button class="chip" data-q="${esc(q)}">${esc(q)}</button>`).join("");
}
renderChips();
chips.onclick = (e) => {
  const b = e.target.closest(".chip");
  if (!b) return;
  if (b.hasAttribute("data-log")) openMatchSheet(true);
  else ask(b.dataset.q);
};

bindHold($("#btn-hold"), (text) => ask(text));
$("#ask-form").onsubmit = (e) => {
  e.preventDefault();
  const input = $("#ask-input");
  const v = input.value;
  input.value = "";
  ask(v);
};

function teachContext() {
  if (state.tab !== "teach" || state.tutorial?.status !== "ready") return null;
  const d = state.tutorial.data;
  if (!d) return null;
  if (state.inPreIntro) {
    const label = d.card_intro?.label || "卡牌與配件";
    return `玩家目前正在看「開局前先修：認識${label}功能」。總覽：${d.card_intro?.say || ""}`;
  }
  const s = d.steps?.[state.step];
  if (!s) return null;
  return `玩家目前正在看教學第 ${state.step + 1} 步「${s.title}」：${s.say}`;
}

async function ask(question) {
  question = (question || "").trim();
  if (!question) return;
  if (state.busy) return toast("上一題還在回答中");
  if (state.game.status !== "ready") return toast("規則書還在讀取中，請稍候");
  const context = teachContext();
  if (state.tab !== "judge") setTab("judge");
  $(".empty-thread", $("#thread"))?.remove();

  Speech.stop();
  const card = newCard(question);
  state.busy = true;
  updateWrongLatest();
  try {
    await sse(
      "/api/chat",
      { game_id: state.game.id, question, session_id: state.sessionId, match: matchPayload(), context },
      (ev) => onChatEvent(card, ev)
    );
  } catch (err) {
    card.error = err.status === 409 ? err.message : `連線失敗：${err.message}`;
  } finally {
    state.busy = false;
    card.done = true;
    renderCard(card);
    updateWrongLatest();
    if (nearBottom()) toBottom();
    if (!card.error && state.tts) Speech.speak(cardSpeech(card));
  }
}

function newCard(question) {
  const thread = $("#thread");
  const q = document.createElement("div");
  q.className = "q-bubble";
  q.textContent = question;
  const el = document.createElement("article");
  el.className = "answer latest";
  $$(".answer.latest", thread).forEach((a) => a.classList.remove("latest"));
  thread.append(q, el);
  const card = { question, el, raw: "", cites: [], searches: [], status: "思考中…", done: false, error: null, cp: 0, cpCites: 0, feedback: null };
  state.cards.push(card);
  renderCard(card);
  toBottom();
  return card;
}

function addCiteMarker(card, c) {
  const key = `${c.source}|${c.cited_text}`;
  let n = card.cites.findIndex((x) => `${x.source}|${x.cited_text}` === key);
  if (n < 0) n = card.cites.push(c) - 1;
  // 標記插在結尾空白之前，避免把下一行的「信心：」擠掉
  const tail = card.raw.match(/\s*$/)[0];
  card.raw = card.raw.slice(0, card.raw.length - tail.length) + `\u0001${n}\u0002` + tail;
}

function onChatEvent(card, ev) {
  switch (ev.type) {
    case "session":
      state.sessionId = ev.session_id;
      sessionStorage.setItem(`tj.sid.${state.game.id}`, ev.session_id);
      break;
    case "checkpoint":
      card.cp = card.raw.length;
      card.cpCites = card.cites.length;
      break;
    case "rollback":
      card.raw = card.raw.slice(0, card.cp);
      card.cites.length = card.cpCites;
      break;
    case "status":
      card.status = ev.text;
      break;
    case "search":
      card.searches.push(ev.query);
      card.status = "整理答案中…";
      break;
    case "text":
      card.raw += ev.text;
      break;
    case "cite":
      ev.citations.forEach((c) => addCiteMarker(card, c));
      break;
    case "done":
      card.truncated = ev.truncated;
      break;
    case "error":
      card.error = ev.text;
      break;
  }
  if (!card.raf) {
    card.raf = requestAnimationFrame(() => {
      card.raf = null;
      const stick = nearBottom();
      renderCard(card);
      if (stick) toBottom();
    });
  }
}

const SECTION_KEYS = { 判定: "verdict", 信心: "conf", 規則重點: "rule", 解釋: "why", 建議: "tip" };
const SECTION_RE = /^\s*(?:\u0001\d+\u0002)*[*#>\-\s]*(判定|信心|規則重點|解釋|建議)\s*\**\s*[:：]\s*\**\s*(.*)$/;

function parseAnswer(raw) {
  const out = { structured: false, preface: "" };
  let cur = "preface";
  for (const line of raw.split("\n")) {
    const m = line.match(SECTION_RE);
    if (m) {
      cur = SECTION_KEYS[m[1]];
      out.structured = true;
      out[cur] = out[cur] ? `${out[cur]}\n${m[2]}` : m[2];
    } else out[cur] = out[cur] ? `${out[cur]}\n${line}` : line;
  }
  for (const k of Object.values(SECTION_KEYS).concat("preface")) if (out[k]) out[k] = out[k].trim();
  return out;
}

const stripMarks = (s) => (s || "").replace(/\u0001\d+\u0002/g, "").replace(/\*\*/g, "");
const isHouse = (c) => (c.source || "").startsWith("house:");
const isAudio = (c) => (c.source || "").startsWith("audio:");
const citeClass = (c) => (isHouse(c) ? "house" : isAudio(c) ? "audio" : "");
function citeLabel(c) {
  if (isHouse(c)) return `家規#${c.source.split(":")[1]}`;
  if (isAudio(c)) return `錄音 ${fmtTime(+c.source.split(":")[2])}`;
  const t = (c.title || "").split("｜")[0].trim();
  return t.replace(/^規則書\s*/, "") || "出處";
}

function fmt(text, card) {
  return esc(text)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/\u0001(\d+)\u0002/g, (_, n) => {
      const c = card.cites[+n];
      return c ? `<button class="cite ${citeClass(c)}" data-cite="${n}">${esc(citeLabel(c))}</button>` : "";
    })
    .replace(/\n/g, "<br>");
}

function confClass(conf) {
  if (/高/.test(conf)) return "high";
  if (/中/.test(conf)) return "mid";
  return "low";
}

function notInRulebook(p) {
  return /沒有寫到|沒寫到|未提及|沒有提到|沒有規定|沒有明確/.test(p.verdict || "") || /低/.test(p.conf || "");
}

function cardSpeech(card) {
  const p = parseAnswer(card.raw);
  if (!p.structured) return stripMarks(card.raw);
  return [p.verdict, p.why].filter(Boolean).map(stripMarks).join("。");
}

function renderCard(card) {
  const p = parseAnswer(card.raw);
  let html = "";

  const trail = [];
  if (!card.done) trail.push(`<span class="spin"></span>${esc(card.status || "思考中…")}`);
  if (card.searches.length) trail.push("查了 " + card.searches.map((q) => `「${esc(q)}」`).join(" "));
  if (trail.length) html += `<div class="trail">${trail.join(" · ")}</div>`;

  // 依本桌家規判定時，在頂部呈現醒目的原規則 vs 家規對照徽章
  const citedHouseIds = [...new Set(card.cites.filter(isHouse).map((c) => +c.source.split(":")[1]))];
  if (!citedHouseIds.length && card.done && p.structured) {
    for (const m of `${p.verdict || ""} ${p.rule || ""}`.matchAll(/(?:家規|本桌約定)\s*#(\d+)/g)) {
      citedHouseIds.push(+m[1]);
    }
  }
  const usedRules = [...new Set(citedHouseIds)]
    .map((id) => (state.houseRules || []).find((r) => r.id === id) || { id, text: "", overrides: "" })
    .filter(Boolean);
  if (usedRules.length) {
    html += `<div class="house-verdict-banner">
      <strong>⚖️ 依本桌家規 ${usedRules.map((r) => `#${r.id}`).join("、")} 判定（高於原規則書）</strong>
      ${usedRules
        .filter((r) => r.overrides)
        .map((r) => `<span class="orig-line">對照原規則：${esc(r.overrides)}</span>`)
        .join("")}
    </div>`;
  }

  if (p.structured) {
    if (p.preface) html += `<div class="sec-body muted">${fmt(p.preface, card)}</div>`;
    if (p.verdict) html += `<div class="verdict">${fmt(p.verdict, card)}</div>`;
    if (p.conf) html += `<span class="conf ${confClass(p.conf)}">信心：${esc(stripMarks(p.conf))}</span>`;
    for (const [label, key] of [["規則重點", "rule"], ["解釋", "why"], ["建議", "tip"]]) {
      if (p[key]) html += `<div class="sec"><div class="sec-label">${label}</div><div class="sec-body">${fmt(p[key], card)}</div></div>`;
    }
  } else if (card.raw.trim()) {
    html += `<div class="plain">${fmt(card.raw.trim(), card)}</div>`;
  }
  if (card.truncated) html += `<p class="muted">（回答過長被截斷）</p>`;
  if (card.error) html += `<p class="error">${esc(card.error)}</p>`;

  if (card.cites.length) {
    html += `<div class="sources"><div class="sec-label">依據原文</div>${card.cites
      .map(
        (c, i) => `<div class="source ${citeClass(c)}" data-src="${i}">
          <div class="src-title">${esc(c.title || citeLabel(c))}</div>「${esc((c.cited_text || "").trim())}」
          ${isAudio(c) ? `<button class="btn ghost listen-btn" data-listen="${i}">▶ 聽老師原音</button>` : ""}</div>`
      )
      .join("")}</div>`;
  } else if (card.done && !card.error && p.structured) {
    html += `<p class="muted" style="margin-top:.6rem">這個回答沒有附上原文出處，請自行核對規則書。</p>`;
  }

  if (card.done && !card.error) {
    if (p.structured && notInRulebook(p)) {
      html += `<button class="btn house block save-house" data-act="save">規則書沒寫？存成本桌約定</button>`;
    }
    if (card.feedback === "ok") html += `<div class="confirmed">✓ 已確認，記錄為正確判定</div>`;
    else if (card.feedback === "wrong") html += `<div class="confirmed" style="color:var(--house)">已標記判錯並處理</div>`;
    html += `<div class="answer-actions">
      ${card.feedback ? "" : `<button class="btn" data-act="ok">OK，照這樣玩</button><button class="btn danger-ghost" data-act="wrong">判錯了</button>`}
      <button class="btn say" data-act="say" aria-label="念出來"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9v6h4l5 4V5L8 9H4z"/><path d="M16 8.5a5 5 0 010 7"/></svg></button>
    </div>`;
  }
  card.el.innerHTML = html;
  highlightTerms(card.el);

  $$(".cite", card.el).forEach(
    (b) =>
      (b.onclick = () => {
        const src = $(`[data-src="${b.dataset.cite}"]`, card.el);
        if (!src) return;
        src.scrollIntoView({ behavior: reduceMotion() ? "auto" : "smooth", block: "center" });
        src.classList.remove("flash");
        void src.offsetWidth;
        src.classList.add("flash");
      })
  );
  $$("[data-act]", card.el).forEach((b) => (b.onclick = () => cardAction(card, b.dataset.act)));
  $$("[data-listen]", card.el).forEach((b) => {
    const [, j, t] = card.cites[+b.dataset.listen].source.split(":");
    b.onclick = () => openTranscript(state.game.media?.[+j], +t);
  });
}

async function sendFeedback(card, verdict, correction = "") {
  if (state.game) {
    state.game.feedback = state.game.feedback || { ok: 0, wrong: 0 };
    if (verdict in state.game.feedback) state.game.feedback[verdict]++;
  }
  try {
    await api(
      "/api/feedback",
      jsonBody("POST", {
        game_id: state.game.id,
        session_id: state.sessionId,
        verdict,
        question: card.question,
        answer: stripMarks(card.raw),
        correction,
      })
    );
  } catch {}
}

function cardAction(card, act) {
  if (act === "say") return Speech.speak(cardSpeech(card));
  if (act === "ok") {
    card.feedback = "ok";
    sendFeedback(card, "ok");
    renderCard(card);
    return;
  }
  if (act === "wrong") return openWrongSheet(card);
  if (act === "save") {
    const p = parseAnswer(card.raw);
    return openSaveHouseSheet(card, stripMarks(p.tip || ""), "not_in_rulebook");
  }
}

function latestCard() {
  return state.cards[state.cards.length - 1];
}
function updateWrongLatest() {
  const c = latestCard();
  $("#btn-wrong-latest").disabled = !c || !c.done || !!c.error || state.busy;
}
$("#btn-wrong-latest").onclick = () => {
  const c = latestCard();
  if (c) openWrongSheet(c);
};

function renderHouseCheckResult(box, res, { textEl, overridesEl, onRuleDisabled }) {
  box.hidden = false;
  const conflicts = res.conflicts || [];
  box.innerHTML = `
    ${res.fallback_error ? `<div class="muted">（僅用本機檢索：${esc(res.fallback_error)}）</div>` : ""}
    ${
      res.polished_text && res.polished_text !== textEl.value.trim()
        ? `<div><strong>建議條文：</strong>${esc(res.polished_text)} <button type="button" class="btn ghost btn-xs" id="chk-apply-text">套用</button></div>`
        : `<div><strong>條文檢查：</strong>表達已清楚明確。</div>`
    }
    ${
      res.overrides_guess
        ? `<div><strong>對應原規則：</strong>${esc(res.overrides_guess)}${
            overridesEl && res.overrides_guess !== "規則書未明確提及"
              ? ` <button type="button" class="btn ghost btn-xs" id="chk-apply-ov">帶入</button>`
              : ""
          }</div>`
        : ""
    }
    ${
      conflicts.length
        ? conflicts
            .map(
              (c) => `<div class="house-conflict">
                <span>⚠ 可能與家規 #${c.rule_id} 衝突：${esc(c.reason)}</span>
                <button type="button" class="btn danger-ghost btn-xs" data-disable-rule="${c.rule_id}">停用舊家規 #${c.rule_id}</button>
              </div>`
            )
            .join("")
        : `<div class="muted">✓ 與目前啟用的其他家規無明顯衝突</div>`
    }`;
  $("#chk-apply-text", box)?.addEventListener("click", () => {
    textEl.value = res.polished_text;
  });
  $("#chk-apply-ov", box)?.addEventListener("click", () => {
    if (overridesEl) overridesEl.value = res.overrides_guess;
  });
  $$("[data-disable-rule]", box).forEach(
    (b) =>
      (b.onclick = async () => {
        const rid = +b.dataset.disableRule;
        await api(`/api/games/${state.game.id}/house_rules/${rid}`, jsonBody("PATCH", { enabled: false }));
        b.disabled = true;
        b.textContent = `已停用 #${rid}`;
        await loadHouseRules();
        onRuleDisabled?.(rid);
      })
  );
}

async function runHouseCheck({ btn, box, textEl, overridesEl }) {
  const text = textEl.value.trim();
  if (!text) return toast("請先輸入家規內容");
  const origLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = "檢查中…";
  box.hidden = false;
  box.innerHTML = `<span class="trail"><span class="spin"></span>AI 正在整理條文、比對原規則與現有家規…</span>`;
  try {
    const res = await api(`/api/games/${state.game.id}/house_rules/check`, jsonBody("POST", { text }));
    renderHouseCheckResult(box, res, { textEl, overridesEl });
  } catch (err) {
    box.innerHTML = `<span class="error">${esc(err.message)}</span>`;
  } finally {
    btn.disabled = false;
    btn.textContent = origLabel;
  }
}

function defaultOverrideFromCard(card, p) {
  const ruleCite = card.cites.find((c) => (c.source || "").startsWith("rule:"));
  const where = ruleCite ? citeLabel(ruleCite) : "";
  const v = stripMarks(p.verdict || "").slice(0, 45);
  if (where && v) return `${where}：${v}`;
  return where || v || "";
}

function openWrongSheet(card) {
  const p = parseAnswer(card.raw);
  const preOverride = defaultOverrideFromCard(card, p);
  const sheet = openSheet(`
    <h2>這個判定哪裡不對？</h2>
    <p class="muted">「${esc(card.question)}」→ ${esc(stripMarks(p.verdict || card.raw).slice(0, 60))}</p>
    <p class="muted">你們是最終決策者。選一種處理方式：</p>
    <div class="option">
      <strong>請 AI 重新查證</strong>
      <textarea id="w-reason" rows="2" aria-label="哪裡不對（選填）" placeholder="（選填）哪裡不對？例如：這張卡應該可以在別人回合打出"></textarea>
      <button class="btn primary block" id="w-recheck">重新查證</button>
    </div>
    <div class="option">
      <strong>我們知道正確規則 → 存成家規</strong>
      <div class="input-row">
        <textarea id="w-rule" rows="2" aria-label="正確的規則" placeholder="輸入正確的規則，之後 AI 會以這條為準"></textarea>
        <button type="button" class="icon-btn" data-mic-target="#w-rule" aria-label="用說的">
          <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0014 0M12 18v3" /></svg></button>
      </div>
      <div class="house-extra-fields">
        <input id="w-overrides" value="${esc(preOverride)}" placeholder="對照原規則（選填）" aria-label="對照原規則" autocomplete="off" />
        <input id="w-group" placeholder="分桌群組（選填，預設「預設」）" aria-label="分桌群組" autocomplete="off" />
      </div>
      <div id="w-check-box" class="house-check-box" hidden></div>
      <div class="row-gap">
        <button class="btn ghost" type="button" id="w-check">AI 整理與查衝突</button>
        <button class="btn house" style="flex:1" id="w-save">存成家規</button>
      </div>
    </div>
    <div class="close-row"><button class="btn ghost block" data-close>取消</button></div>`);

  $("#w-check", sheet).onclick = () =>
    runHouseCheck({ btn: $("#w-check", sheet), box: $("#w-check-box", sheet), textEl: $("#w-rule", sheet), overridesEl: $("#w-overrides", sheet) });

  $("#w-recheck", sheet).onclick = () => {
    const reason = $("#w-reason", sheet).value.trim();
    card.feedback = "wrong";
    sendFeedback(card, "wrong", reason);
    renderCard(card);
    closeSheet();
    ask(`我覺得上一個判定不對${reason ? "：" + reason : ""}。請重新查規則書確認。`);
  };
  $("#w-save", sheet).onclick = async () => {
    const text = $("#w-rule", sheet).value.trim();
    if (!text) return toast("請輸入正確的規則");
    const overrides = $("#w-overrides", sheet).value.trim();
    const group = $("#w-group", sheet).value.trim() || "預設";
    try {
      const rule = await api(
        `/api/games/${state.game.id}/house_rules`,
        jsonBody("POST", { text, overrides, group, note: `糾正自：「${card.question}」`, source: "correction" })
      );
      card.feedback = "wrong";
      sendFeedback(card, "wrong", text);
      renderCard(card);
      closeSheet();
      loadHouseRules();
      toast(`已存成家規 #${rule.id}，之後的判定會以它為準`);
    } catch (err) {
      toast(err.message);
    }
  };
}

function openSaveHouseSheet(card, prefill, source) {
  const sheet = openSheet(`
    <h2>存成本桌約定</h2>
    <p class="muted">規則書沒寫到的情況，大家講好怎麼玩，之後 AI 就照這條判。</p>
    <div class="input-row">
      <textarea id="h-text" rows="3" aria-label="約定內容">${esc(prefill)}</textarea>
      <button type="button" class="icon-btn" data-mic-target="#h-text" aria-label="用說的">
        <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0014 0M12 18v3" /></svg></button>
    </div>
    <div class="house-extra-fields">
      <input id="h-overrides" value="規則書未明確提及" placeholder="對照原規則（選填）" aria-label="對照原規則" autocomplete="off" />
      <input id="h-group" placeholder="分桌群組（選填，預設「預設」）" aria-label="分桌群組" autocomplete="off" />
    </div>
    <div id="h-check-box" class="house-check-box" hidden></div>
    <div class="row-gap" style="margin-top:.6rem">
      <button class="btn ghost" type="button" id="h-check">AI 整理與查衝突</button>
      <button class="btn house" style="flex:1" id="h-save">存成家規</button>
      <button class="btn ghost" data-close>取消</button>
    </div>`);
  $("#h-check", sheet).onclick = () =>
    runHouseCheck({ btn: $("#h-check", sheet), box: $("#h-check-box", sheet), textEl: $("#h-text", sheet), overridesEl: $("#h-overrides", sheet) });
  $("#h-save", sheet).onclick = async () => {
    const text = $("#h-text", sheet).value.trim();
    if (!text) return toast("請輸入約定內容");
    const overrides = $("#h-overrides", sheet).value.trim();
    const group = $("#h-group", sheet).value.trim() || "預設";
    try {
      const rule = await api(
        `/api/games/${state.game.id}/house_rules`,
        jsonBody("POST", { text, overrides, group, note: `問題：「${card.question}」`, source })
      );
      closeSheet();
      loadHouseRules();
      toast(`已存成家規 #${rule.id}`);
    } catch (err) {
      toast(err.message);
    }
  };
}

/* ============================== 5 分鐘教學 ============================== */
function playerCountMatches(label, n) {
  if (!n) return false;
  const range = label.match(/(\d+)\s*[-–~～到至]\s*(\d+)/);
  if (range) return n >= +range[1] && n <= +range[2];
  const plus = label.match(/(\d+)\s*\+/);
  if (plus) return n >= +plus[1];
  const nums = [...label.matchAll(/\d+/g)].map((m) => +m[0]);
  return nums.includes(n);
}

function renderHouseNotice() {
  const active = (state.houseRules || []).filter((r) => r.enabled);
  if (!active.length) return "";
  return `<div class="house-notice">
    <div class="house-notice-head">
      <strong>本桌特別約定（已啟用 ${active.length} 條家規，優先於原規則）</strong>
      <button type="button" class="btn ghost btn-xs" id="t-go-house">管理家規</button>
    </div>
    <ul>${active.map((r) => `<li>#${r.id} ${esc(r.text)}</li>`).join("")}</ul>
  </div>`;
}

function renderSetupExtras(data) {
  const notes = data.player_count_notes || [];
  const checks = data.setup_checklist || [];
  if (!notes.length && !checks.length) return "";
  const curN = state.match?.players?.length || 0;
  let html = `<div class="setup-box">`;
  if (notes.length) {
    html += `<div><div class="sec-label">依人數調整設置${curN ? `（目前設定 ${curN} 人）` : ""}</div>
      <div class="player-notes">${notes
        .map((n) => `<div class="pnote ${playerCountMatches(n.players, curN) ? "active" : ""}"><strong>${esc(n.players)}</strong>${esc(n.note)}</div>`)
        .join("")}</div></div>`;
  }
  if (checks.length) {
    html += `<div><div class="sec-label">開局擺設核對清單（邊擺邊打勾）</div>
      <div class="checklist">${checks
        .map(
          (item, idx) => `<label class="check-item ${state.setupDone[idx] ? "checked" : ""}">
          <input type="checkbox" data-chk="${idx}" ${state.setupDone[idx] ? "checked" : ""} />
          <span>${esc(item)}</span></label>`
        )
        .join("")}</div></div>`;
  }
  return html + `</div>`;
}

function renderTeach() {
  const body = $("#teach-body");
  const g = state.game;
  const t = state.tutorial;
  if (g.status !== "ready") {
    body.innerHTML = `<div class="panel"><p class="big">規則書讀取完成後，會自動產生 5 分鐘教學。</p><p class="muted">${esc(g.status === "error" ? g.error : g.status_detail || "")}</p></div>`;
    return;
  }
  if (!t || t.status === "none") {
    body.innerHTML = `<div class="panel"><p class="big">還沒有教學。</p><button class="btn primary block" id="t-gen">產生 5 分鐘教學</button></div>`;
    $("#t-gen").onclick = regenerateTutorial;
    return;
  }
  if (t.status === "generating") {
    body.innerHTML = `<div class="panel"><p class="big"><span class="trail"><span class="spin"></span></span>AI 正在讀整本規則書，準備五步教學…</p><p class="muted">大約 30 秒到 2 分鐘。這段時間可以先到「裁判」頁問問題。</p></div>`;
    return;
  }
  if (t.status === "error" || !t.data?.steps?.length) {
    body.innerHTML = `<div class="panel"><p class="big">教學產生失敗</p><p class="error">${esc(t.error || "沒有內容")}</p><button class="btn primary block" id="t-gen">再試一次</button></div>`;
    $("#t-gen").onclick = regenerateTutorial;
    return;
  }

  const d = t.data;
  const steps = d.steps;
  const i = Math.min(Math.max(state.step, 0), steps.length - 1);
  state.step = i;
  const intro = d.card_intro || {};
  const introLabel = intro.label || "卡牌與配件";
  const terms = d.terms || [];
  const hasCardIntro = !!(intro.say || terms.some((x) => x.brief));
  const meta = [d.players, d.play_time].filter(Boolean).join(" · ");
  const totalBars = steps.length + 1;

  const summaryHtml = `
    <div class="panel teach-summary">
      <p class="big">${esc(d.summary)}</p>${meta ? `<p class="meta">${esc(meta)}</p>` : ""}
    </div>
    ${renderHouseNotice()}`;

  let mainHtml = "";
  if (state.inPreIntro) {
    const ex = state.explain[-1];
    mainHtml = hasCardIntro
      ? `<div class="step-card">
          <div class="step-progress">${Array.from({ length: totalBars }, (_, j) => `<span class="${j === 0 ? "done" : ""}"></span>`).join("")}</div>
          <div class="step-count">開局前先修 · 認識${esc(introLabel)}</div>
          <div class="step-title">先認識有哪些${esc(introLabel)}</div>
          ${intro.key_points?.length ? `<ul class="key-points">${intro.key_points.map((k) => `<li>${esc(k)}</li>`).join("")}</ul>` : ""}
          ${intro.say ? `<p class="say-text">${esc(intro.say)}</p>` : ""}
          ${terms.length ? renderCardItems(terms) : ""}
          <div class="refs">${refChips(intro.refs)}</div>
          ${
            ex
              ? `<div class="explain-box"><div class="sec-label">換個說法${ex.times > 1 ? `（第 ${ex.times} 次）` : ""}</div>
                 <div class="sec-body">${ex.text ? esc(ex.text).replace(/\n/g, "<br>") : `<span class="trail"><span class="spin"></span>想一個更簡單的說法…</span>`}</div></div>`
              : ""
          }
        </div>
        <div class="step-nav">
          <button class="btn" id="st-skip-pre">略過介紹</button>
          <button class="btn" id="st-say">重聽</button>
          <button class="btn" id="st-confused" ${ex && !ex.done ? "disabled" : ""}>聽不懂</button>
          <button class="btn next" id="st-enter">進入教學</button>
        </div>`
      : `<div class="step-card">
          <div class="step-count">開局前先修 · 認識${esc(introLabel)}</div>
          <div class="step-title">這份教學是舊版格式</div>
          <p class="say-text">尚未包含各張卡牌／配件的功能簡介。點下方重新產生一次教學，就能啟用完整先修介紹與點擊卡名小卡。</p>
          <div class="row-gap" style="margin-top:.8rem">
            <button class="btn primary" id="st-regen-pre">重新產生教學</button>
            <button class="btn ghost" id="st-skip-pre">先略過，看 5 步教學</button>
          </div>
        </div>`;
  } else {
    const s = steps[i];
    const ex = state.explain[i];
    const doneIdx = i + 1;
    const isSetupStep = i === 1;
    mainHtml = `
      <div class="step-card">
        <div class="step-progress">${Array.from({ length: totalBars }, (_, j) => `<span class="${j <= doneIdx ? "done" : ""}"></span>`).join("")}</div>
        <div class="step-count">第 ${i + 1} 步 / 共 ${steps.length} 步</div>
        <div class="step-title">${esc(s.title)}</div>
        <ul class="key-points">${(s.key_points || []).map((k) => `<li>${esc(k)}</li>`).join("")}</ul>
        <p class="say-text">${esc(s.say)}</p>
        ${isSetupStep ? renderSetupExtras(d) : ""}
        ${s.teacher_tip ? `<div class="teacher-tip"><div class="sec-label">老師這樣講</div>${esc(s.teacher_tip)}</div>` : ""}
        <div class="refs">${refChips(s.refs)}</div>
        ${
          ex
            ? `<div class="explain-box"><div class="sec-label">換個說法${ex.times > 1 ? `（第 ${ex.times} 次）` : ""}</div>
               <div class="sec-body">${ex.text ? esc(ex.text).replace(/\n/g, "<br>") : `<span class="trail"><span class="spin"></span>想一個更簡單的說法…</span>`}</div></div>`
            : ""
        }
      </div>
      <div class="step-nav">
        <button class="btn" id="st-prev">上一步</button>
        <button class="btn" id="st-say">重聽</button>
        <button class="btn" id="st-confused" ${ex && !ex.done ? "disabled" : ""}>聽不懂</button>
        <button class="btn next" id="st-next">${i === steps.length - 1 ? "開始玩" : "下一步"}</button>
      </div>`;
  }

  body.innerHTML =
    summaryHtml +
    mainHtml +
    faqPanel(d.faq) +
    correctionsPanel(d.corrections) +
    `<div class="panel row-between"><span class="muted">教學內容不對或規則書更新了？</span><button class="btn ghost" id="st-regen">重新產生</button></div>`;

  $("#t-go-house")?.addEventListener("click", () => setTab("house"));

  // 開局核對清單勾選
  $$("[data-chk]", body).forEach(
    (cb) =>
      (cb.onchange = () => {
        state.setupDone[cb.dataset.chk] = cb.checked;
        sessionStorage.setItem(`tj.chk.${g.id}`, JSON.stringify(state.setupDone));
        cb.closest(".check-item")?.classList.toggle("checked", cb.checked);
      })
  );

  // 先修步驟按鈕
  const enterSteps = (speak = false) => {
    state.inPreIntro = false;
    state.step = 0;
    sessionStorage.setItem(`tj.inpre.${g.id}`, "0");
    sessionStorage.setItem(`tj.step.${g.id}`, "0");
    renderTeach();
    window.scrollTo({ top: 0 });
    if (speak && state.tts) speakStep();
  };
  $("#st-skip-pre")?.addEventListener("click", () => enterSteps(false));
  $("#st-enter")?.addEventListener("click", () => enterSteps(true));
  $("#st-regen-pre")?.addEventListener("click", () => regenerateTutorial());

  // 標準 5 步導覽
  const go = (j) => {
    state.step = j;
    sessionStorage.setItem(`tj.step.${g.id}`, j);
    renderTeach();
    window.scrollTo({ top: 0 });
    if (state.tts) speakStep();
  };
  $("#st-prev")?.addEventListener("click", () => {
    if (i === 0) {
      state.inPreIntro = true;
      sessionStorage.setItem(`tj.inpre.${g.id}`, "1");
      renderTeach();
      window.scrollTo({ top: 0 });
      if (state.tts) speakStep();
      return;
    }
    go(i - 1);
  });
  $("#st-next")?.addEventListener("click", () => {
    if (i < steps.length - 1) return go(i + 1);
    setTab("judge");
    toast("開始遊戲！有問題就按住下方按鈕問");
  });
  $("#st-say")?.addEventListener("click", () => speakStep(true));
  $("#st-confused")?.addEventListener("click", () => explainStep(state.inPreIntro ? -1 : i));
  $("#st-regen").onclick = () => confirm("重新產生 5 分鐘教學？") && regenerateTutorial();
  $$(".ref-chip", body).forEach((b) => (b.onclick = () => showRef(b.dataset.ref)));
  $$("[data-faq-ask]", body).forEach((b) => (b.onclick = () => ask(b.dataset.faqAsk)));
  $$("[data-card-ask]", body).forEach((b) => (b.onclick = () => ask(`「${b.dataset.cardAsk}」怎麼用？有什麼限制或容易搞錯的地方？`)));
  highlightTerms(body);
}

const AUDIO_REF = /^(.+?)\s*(\d{1,2}(?::\d{2}){1,2})\s*$/;
function refChips(refs) {
  return (refs || [])
    .map((r) => `<button class="ref-chip ${AUDIO_REF.test(r) && !/p\.?\s*\d/i.test(r) ? "audio" : ""}" data-ref="${esc(r)}">${esc(r)}</button>`)
    .join("");
}

function faqPanel(faq) {
  if (!faq?.length) return "";
  return `<div class="panel faq"><h3>對局常見問題</h3>
    <p class="muted">開打後最常被問的規則，點開看答案，或直接問 AI 裁判。</p>
    ${faq
      .map(
        (f) => `<details class="faq-item"><summary>${esc(f.question)}</summary>
        <p>${esc(f.answer)}</p><div class="refs">${refChips(f.refs)}</div>
        <button class="btn ghost" data-faq-ask="${esc(f.question)}">問 AI 裁判</button></details>`
      )
      .join("")}</div>`;
}

function correctionsPanel(list) {
  if (!list?.length) return "";
  return `<div class="panel corrections"><h3>錄音裡要注意的地方</h3>
    <p class="muted">教學錄音和規則書不一致的說法，以規則書為準。</p>
    ${list
      .map(
        (c) => `<div class="correction"><div><span class="tag said">錄音說</span>${esc(c.said)}</div>
        <div><span class="tag rule">規則書</span>${esc(c.rule)}</div><div class="refs">${refChips(c.refs)}</div></div>`
      )
      .join("")}</div>`;
}

function speakStep(force) {
  if (state.inPreIntro) {
    const intro = state.tutorial?.data?.card_intro;
    const ex = state.explain[-1];
    if (force && ex?.text) return Speech.speak(ex.text);
    if (intro?.say) Speech.speak(`先認識有哪些${intro.label || "卡牌與配件"}。${intro.say}`);
    return;
  }
  const s = state.tutorial?.data?.steps?.[state.step];
  if (!s) return;
  const ex = state.explain[state.step];
  Speech.speak(force && ex?.text ? ex.text : `${s.title}。${s.say}`);
}

async function explainStep(i) {
  const prev = state.explain[i];
  const times = (prev?.times || 0) + 1;
  const previous_text = prev?.text || "";
  const ex = (state.explain[i] = { text: "", times, done: false });
  const isCurrent = () => state.tab === "teach" && ((i === -1 && state.inPreIntro) || (i >= 0 && !state.inPreIntro && state.step === i));
  renderTeach();
  try {
    await sse(`/api/games/${state.game.id}/tutorial/explain`, { step: i, times, previous_text }, (ev) => {
      if (ev.type === "text") ex.text += ev.text;
      if (ev.type === "error") ex.text = ev.text;
      if (isCurrent()) renderTeach();
    });
  } catch (err) {
    ex.text = `連線失敗：${err.message}`;
  }
  ex.done = true;
  if (isCurrent()) {
    renderTeach();
    if (state.tts) Speech.speak(ex.text);
  }
}

async function regenerateTutorial() {
  try {
    state.tutorial = await api(`/api/games/${state.game.id}/tutorial`, { method: "POST" });
    state.explain = {};
    state.step = 0;
    state.inPreIntro = true;
    sessionStorage.removeItem(`tj.inpre.${state.game.id}`);
    renderTeach();
    tick();
  } catch (err) {
    toast(err.message);
  }
}

async function showRef(ref) {
  const m = ref.match(/(.+?)\s*p\.?\s*(\d+)/i);
  if (!m) {
    const a = ref.match(AUDIO_REF);
    const media = a && (state.game.media || []).find((x) => x.label === a[1].trim());
    if (media) openTranscript(media, parseTime(a[2]));
    else toast("找不到這段出處");
    return;
  }
  try {
    const page = await api(`/api/games/${state.game.id}/pages/${encodeURIComponent(m[1].trim())}/${m[2]}`);
    openSheet(`<h2>${esc(ref)}</h2><div class="result">${esc(page.text)}</div>
      <div class="close-row"><button class="btn block" data-close>關閉</button></div>`);
  } catch (err) {
    toast("找不到這一頁：" + err.message);
  }
}

/* ============================== 教學錄音 ============================== */
function fmtTime(sec) {
  sec = Math.floor(sec || 0);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const mm = h ? String(m).padStart(2, "0") : m;
  return `${h ? `${h}:` : ""}${mm}:${String(s).padStart(2, "0")}`;
}
function parseTime(text) {
  return text.split(":").reduce((acc, x) => acc * 60 + +x, 0);
}

/** 逐字稿＋原始錄音：點任何一句就從那裡播放，用來核對 AI 引用的老師講法。 */
async function openTranscript(media, at = 0) {
  if (!media) return toast("找不到這段錄音");
  let tr;
  try {
    tr = await api(`/api/games/${state.game.id}/media/${encodeURIComponent(media.name)}/transcript`);
  } catch (err) {
    return toast(err.message);
  }
  const base = `/api/games/${state.game.id}/media/${encodeURIComponent(media.name)}`;
  const sheet = openSheet(`<h2>${esc(media.label)}<span class="muted">（教學錄音 ${fmtTime(tr.duration)}）</span></h2>
    <audio id="tr-audio" controls preload="metadata" src="${base}"></audio>
    <p class="muted">語音自動轉寫，可能有錯字。點一句話從那裡播放。</p>
    <div class="transcript">${tr.segments
      .map((s, i) => `<button type="button" class="seg" data-i="${i}" data-t="${s.start}"><span class="ts">${fmtTime(s.start)}</span>${esc(s.text)}</button>`)
      .join("")}</div>
    <div class="close-row"><button class="btn block" data-close>關閉</button></div>`);
  const audio = $("#tr-audio", sheet);
  const segs = $$(".seg", sheet);
  // 出處的時間取整數秒（audio:j:151 代表 151.0–151.9 秒開始的那句），初次定位時放寬 1 秒
  const mark = (t, slack = 0.05) => {
    let cur = null;
    for (const el of segs) if (+el.dataset.t < t + slack) cur = el;
    segs.forEach((el) => el.classList.toggle("active", el === cur));
    return cur;
  };
  // 錄音的長度資訊還沒載入前就點句子，要等載入後再跳過去（不能被初始位置蓋掉）
  let seekTo = at;
  const seek = (t) => {
    seekTo = t;
    if (audio.readyState >= 1) audio.currentTime = t;
  };
  segs.forEach(
    (el) =>
      (el.onclick = () => {
        seek(+el.dataset.t);
        mark(+el.dataset.t);
        audio.play().catch(() => {});
      })
  );
  audio.ontimeupdate = () => mark(audio.currentTime);
  audio.onloadedmetadata = () => (audio.currentTime = seekTo);
  mark(at, 1)?.scrollIntoView({ block: "center" });
}

function renderMedia() {
  const g = state.game;
  const list = $("#media-list");
  list.innerHTML =
    (g.media || [])
      .map(
        (m) => `<div class="file-row"><span><strong>${esc(m.label)}</strong><br>
        <span class="muted">${esc(m.name)}${m.duration ? ` · ${fmtTime(m.duration)} · ${m.segments} 句` : g.status === "indexing" ? " · 轉文字中…" : ""}</span>
        ${m.error ? `<br><span class="error">轉文字失敗：${esc(m.error)}</span>` : ""}</span>
        <span class="row-gap">${m.duration ? `<button class="btn" data-tr="${esc(m.name)}">逐字稿</button>` : ""}
        <button class="btn danger-ghost" data-rm-media="${esc(m.name)}">移除</button></span></div>`
      )
      .join("") || `<p class="muted">沒有教學錄音。加入錄音後，教學會參考老師的講法並整理對局常見問題。</p>`;
  $$("[data-tr]", list).forEach((b) => (b.onclick = () => openTranscript(g.media.find((m) => m.name === b.dataset.tr))));
  $$("[data-rm-media]", list).forEach(
    (b) =>
      (b.onclick = async () => {
        if (!confirm(`移除錄音 ${b.dataset.rmMedia} 並重建索引？`)) return;
        state.game = await api(`/api/games/${g.id}/media/${encodeURIComponent(b.dataset.rmMedia)}`, { method: "DELETE" });
        renderBook();
        tick();
      })
  );
}

/* ============================== 家規 ============================== */
async function loadHouseRules() {
  try {
    state.houseRules = await api(`/api/games/${state.game.id}/house_rules`);
  } catch {
    state.houseRules = [];
  }
  if (state.tab === "house") renderHouse();
  if (state.tab === "teach") renderTeach();
}

const SOURCE_LABEL = { manual: "手動新增", correction: "糾正 AI", not_in_rulebook: "規則書沒寫", import: "匯入" };

function openEditHouseSheet(r) {
  const sheet = openSheet(`
    <h2>編輯家規 #${r.id}</h2>
    <p class="muted">直接修正語音錯字、補上對照的原規則或調整分桌群組（編號不變）。</p>
    <div class="input-row">
      <textarea id="e-text" rows="3" aria-label="家規內容">${esc(r.text)}</textarea>
      <button type="button" class="icon-btn" data-mic-target="#e-text" aria-label="用說的">
        <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0014 0M12 18v3" /></svg></button>
    </div>
    <div class="house-extra-fields">
      <label class="field"><span>對應原規則（選填）</span>
        <input id="e-overrides" value="${esc(r.overrides || "")}" placeholder="例：規則書 p.3 規定休想不能擋拆除" autocomplete="off" /></label>
      <label class="field"><span>分桌群組</span>
        <input id="e-group" value="${esc(r.group || "預設")}" placeholder="預設" autocomplete="off" /></label>
      <label class="field"><span>備註（選填）</span>
        <input id="e-note" value="${esc(r.note || "")}" autocomplete="off" /></label>
    </div>
    <div id="e-check-box" class="house-check-box" hidden></div>
    <div class="row-gap" style="margin-top:.75rem">
      <button class="btn ghost" type="button" id="e-check">AI 整理與查衝突</button>
      <button class="btn primary" style="flex:1" id="e-save">儲存變更</button>
      <button class="btn ghost" data-close>取消</button>
    </div>`);
  $("#e-check", sheet).onclick = () =>
    runHouseCheck({ btn: $("#e-check", sheet), box: $("#e-check-box", sheet), textEl: $("#e-text", sheet), overridesEl: $("#e-overrides", sheet) });
  $("#e-save", sheet).onclick = async () => {
    const text = $("#e-text", sheet).value.trim();
    if (!text) return toast("家規內容不能是空的");
    try {
      await api(
        `/api/games/${state.game.id}/house_rules/${r.id}`,
        jsonBody("PATCH", {
          text,
          overrides: $("#e-overrides", sheet).value.trim(),
          group: $("#e-group", sheet).value.trim() || "預設",
          note: $("#e-note", sheet).value.trim(),
        })
      );
      closeSheet();
      loadHouseRules();
      toast(`已更新家規 #${r.id}`);
    } catch (err) {
      toast(err.message);
    }
  };
}

function openImportHouseSheet() {
  const sheet = openSheet(`
    <h2>匯入家規</h2>
    <p class="muted">可上傳之前匯出的 .txt 檔案，或直接貼上多條家規（支援匯出格式、JSON 或每行一條）。</p>
    <label class="field"><span>選擇檔案（選填）</span>
      <input id="imp-file" type="file" accept=".txt,.json,text/plain,application/json" /></label>
    <label class="field"><span>或直接貼上家規內容</span>
      <textarea id="imp-text" rows="6" placeholder="#1 休想卡可以擋拆除卡&#10;    原規則：規則書 p.3 不能取消拆除卡"></textarea></label>
    <div class="house-extra-fields">
      <label class="field"><span>預設群組名稱</span>
        <input id="imp-group" value="預設" placeholder="例如：新手桌、老手局" autocomplete="off" /></label>
      <label class="field"><span>匯入方式</span>
        <select id="imp-mode" style="min-height:44px;border-radius:10px;border:1px solid var(--line);background:var(--panel-2);color:var(--text);padding:0 .6rem;font:inherit">
          <option value="merge">合併新增（保留現有家規，跳過重複）</option>
          <option value="replace">全部覆蓋（清除現有家規後匯入）</option>
        </select></label>
    </div>
    <div class="row-gap" style="margin-top:.85rem">
      <button class="btn primary" style="flex:1" id="imp-submit">開始匯入</button>
      <button class="btn ghost" data-close>取消</button>
    </div>`);
  $("#imp-file", sheet).onchange = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    $("#imp-text", sheet).value = await file.text();
  };
  $("#imp-submit", sheet).onclick = async () => {
    const text = $("#imp-text", sheet).value.trim();
    if (!text) return toast("請選擇檔案或貼上要匯入的內容");
    const mode = $("#imp-mode", sheet).value;
    if (mode === "replace" && !confirm("確定要清除現有全部家規並以匯入內容取代嗎？")) return;
    try {
      const res = await api(
        `/api/games/${state.game.id}/house_rules/import`,
        jsonBody("POST", { text, mode, group: $("#imp-group", sheet).value.trim() || "預設" })
      );
      closeSheet();
      loadHouseRules();
      toast(`已匯入 ${res.added} 條家規`);
    } catch (err) {
      toast(err.message);
    }
  };
}

function renderHouse() {
  const list = $("#house-list");
  const groupsEl = $("#house-groups");
  const rules = state.houseRules;
  const groups = ["全部", ...new Set(rules.map((r) => (r.group || "預設").trim() || "預設"))];
  if (!groups.includes(state.houseGroup)) state.houseGroup = "全部";

  if (groupsEl) {
    groupsEl.innerHTML =
      groups.length > 2
        ? groups.map((g) => `<button type="button" class="chip ${state.houseGroup === g ? "active" : ""}" data-hg="${esc(g)}">${esc(g)}</button>`).join("") +
          (state.houseGroup !== "全部" ? `<button type="button" class="chip" id="hg-activate">只啟用「${esc(state.houseGroup)}」</button>` : "")
        : "";
    $$("[data-hg]", groupsEl).forEach(
      (b) =>
        (b.onclick = () => {
          state.houseGroup = b.dataset.hg;
          renderHouse();
        })
    );
    $("#hg-activate", groupsEl)?.addEventListener("click", async () => {
      await api(`/api/games/${state.game.id}/house_rules/group`, jsonBody("POST", { group: state.houseGroup }));
      toast(`已切換為只啟用「${state.houseGroup}」群組家規`);
      loadHouseRules();
    });
  }

  const shown = state.houseGroup === "全部" ? rules : rules.filter((r) => ((r.group || "預設").trim() || "預設") === state.houseGroup);
  const on = rules.filter((r) => r.enabled).length;
  list.innerHTML = shown.length
    ? `<p class="muted">啟用中 ${on} 條 / 共 ${rules.length} 條</p>` +
      shown
        .map(
          (r) => `<div class="house-item ${r.enabled ? "" : "off"}">
          <div class="text">#${r.id} ${esc(r.text)}</div>
          ${
            r.overrides
              ? `<div class="house-compare"><div><span class="orig-tag">原規則</span>${esc(r.overrides)}</div></div>`
              : ""
          }
          <div class="note">${r.group && r.group !== "預設" ? `<span class="grp-badge">${esc(r.group)}</span>` : ""}<span class="src-badge">${SOURCE_LABEL[r.source] || r.source}</span>${r.note ? ` · ${esc(r.note)}` : ""}</div>
          <div class="row-gap">
            <button class="btn" data-edit="${r.id}">編輯</button>
            <button class="btn" data-toggle="${r.id}">${r.enabled ? "停用" : "啟用"}</button>
            <button class="btn danger-ghost" data-del="${r.id}">刪除</button>
          </div></div>`
        )
        .join("")
    : `<p class="muted">${rules.length ? "這個群組裡沒有家規。" : "還沒有家規。"}</p>`;
  $$("[data-edit]", list).forEach(
    (b) =>
      (b.onclick = () => {
        const r = rules.find((x) => x.id === +b.dataset.edit);
        if (r) openEditHouseSheet(r);
      })
  );
  $$("[data-toggle]", list).forEach(
    (b) =>
      (b.onclick = async () => {
        const r = rules.find((x) => x.id === +b.dataset.toggle);
        await api(`/api/games/${state.game.id}/house_rules/${r.id}`, jsonBody("PATCH", { enabled: !r.enabled }));
        loadHouseRules();
      })
  );
  $$("[data-del]", list).forEach(
    (b) =>
      (b.onclick = async () => {
        if (!confirm(`刪除家規 #${b.dataset.del}？`)) return;
        await api(`/api/games/${state.game.id}/house_rules/${b.dataset.del}`, { method: "DELETE" });
        loadHouseRules();
      })
  );
  highlightTerms(list);
  const fb = state.game.feedback || { ok: 0, wrong: 0 };
  $("#feedback-stats").textContent = `判定回饋：OK ${fb.ok} 次 · 判錯 ${fb.wrong} 次`;
}

if ($("#btn-house-check")) {
  $("#btn-house-check").onclick = () => {
    const form = $("#house-form");
    runHouseCheck({
      btn: $("#btn-house-check"),
      box: $("#house-check-box"),
      textEl: $("textarea", form),
      overridesEl: $("input[name=overrides]", form),
    });
  };
}

if ($("#house-import-btn")) $("#house-import-btn").onclick = openImportHouseSheet;

$("#house-form").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const ta = $("textarea", form);
  const ov = $("input[name=overrides]", form);
  const gp = $("input[name=group]", form);
  const text = ta.value.trim();
  if (!text) return;
  try {
    const r = await api(
      `/api/games/${state.game.id}/house_rules`,
      jsonBody("POST", {
        text,
        overrides: ov.value.trim(),
        group: gp.value.trim() || "預設",
        source: "manual",
      })
    );
    ta.value = "";
    ov.value = "";
    gp.value = "";
    $("#house-check-box").hidden = true;
    $("#house-check-box").innerHTML = "";
    toast(`已新增家規 #${r.id}`);
    loadHouseRules();
  } catch (err) {
    toast(err.message);
  }
};

/* ============================== 規則書 ============================== */
async function renderBook() {
  const g = state.game;
  $("#file-list").innerHTML =
    g.files
      .map(
        (f) => `<div class="file-row"><span><strong>${esc(f.label)}</strong><br>
        <span class="muted">${esc(f.name)} · ${f.pages || "?"} 頁${f.ocr_pages ? ` · ${f.ocr_pages} 頁由 AI 辨識圖片` : ""}</span></span>
        <button class="btn danger-ghost" data-rm="${esc(f.name)}">移除</button></div>`
      )
      .join("") || `<p class="muted">沒有檔案</p>`;
  renderMedia();
  $$("[data-rm]", $("#file-list")).forEach(
    (b) =>
      (b.onclick = async () => {
        if (!confirm(`移除 ${b.dataset.rm} 並重建索引？`)) return;
        state.game = await api(`/api/games/${g.id}/files/${encodeURIComponent(b.dataset.rm)}`, { method: "DELETE" });
        renderBook();
        tick();
      })
  );
  if (!state.health) state.health = await api("/api/health").catch(() => null);
  const h = state.health;
  const emb = h?.embedding;
  $("#system-status").innerHTML = [
    `狀態：${esc({ ready: "就緒", indexing: "建立索引中", error: "錯誤", empty: "沒有檔案" }[g.status] || g.status)}${g.status_detail ? `（${esc(g.status_detail)}）` : ""}`,
    `${g.page_count} 頁 · ${g.chunk_count} 個段落${g.media?.length ? `（含教學錄音逐字稿）` : ""}`,
    `檢索：BM25 關鍵字${g.embed_model ? ` + 向量（${esc(g.embed_model)}）` : "（未使用向量）"}`,
    h ? `模型：${esc(h.model)}${h.provider ? `（${esc(h.provider)}）` : ""}${h.api_key_env ? "" : "（未偵測到 API 金鑰環境變數）"}` : "",
    emb?.error ? `向量模型錯誤：${esc(emb.error)}` : "",
  ]
    .filter(Boolean)
    .join("<br>");
}

$("#add-files").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const btn = $("button[type=submit]", form);
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "上傳中…";
  formError(form);
  try {
    state.game = await api(`/api/games/${state.game.id}/files`, { method: "POST", body: uploadData(form) });
    form.reset();
    toast("已加入，正在重建索引");
    renderBook();
    renderStatus();
    tick();
  } catch (err) {
    formError(form, err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
};
// 使用者重新選檔或改名稱時，把上次的錯誤訊息收起來
$$("#new-game, #add-files").forEach((f) => f.addEventListener("change", () => formError(f)));

$("#search-test").onsubmit = async (e) => {
  e.preventDefault();
  const q = e.target.q.value.trim();
  const out = $("#search-results");
  out.innerHTML = `<p class="muted">搜尋中…</p>`;
  try {
    const hits = await api(`/api/games/${state.game.id}/search?q=${encodeURIComponent(q)}`);
    out.innerHTML =
      hits.map((h) => `<div class="result"><div class="src-title">${esc(h.title)} · ${h.score}</div>${esc(h.text)}</div>`).join("") ||
      `<p class="muted">沒有找到。</p>`;
  } catch (err) {
    out.innerHTML = `<p class="error">${esc(err.message)}</p>`;
  }
};

$("#btn-reindex").onclick = async () => {
  if (!confirm("重新讀取規則書並建立索引？教學也會重新產生。")) return;
  state.game = await api(`/api/games/${state.game.id}/reindex`, { method: "POST" });
  renderStatus();
  renderBook();
  tick();
};

$("#btn-delete-game").onclick = async () => {
  if (!confirm(`刪除「${state.game.name}」以及它的規則書、家規？這個動作無法復原。`)) return;
  await api(`/api/games/${state.game.id}`, { method: "DELETE" });
  state.loadedId = null;
  location.hash = "#/";
};

/* ============================== 啟動 ============================== */
new ResizeObserver(() => {
  const c = $("#composer");
  document.documentElement.style.setProperty("--composer-h", c.hidden ? "0px" : `${c.offsetHeight}px`);
}).observe($("#composer"));

Speech.init();
route();
