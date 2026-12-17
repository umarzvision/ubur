/* uBur — экран панели. Вся работа — в core.js, здесь только то, что видно и нажимается. */
(function () {
  "use strict";
  var $ = function (s) { return document.querySelector(s); };
  var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };
  var S = window.uBurStrip, cep = window.__adobe_cep__, mock = !cep && window.uBurMock;

  // ---------------------------------------------------------------- мелочи
  var lines = [], unsaved = [];
  function stampNow() { var d = new Date(), z = function (n) { return (n < 10 ? "0" : "") + n; }; return d.getFullYear() + "-" + z(d.getMonth() + 1) + "-" + z(d.getDate()) + " " + d.toTimeString().slice(0, 8); }
  function flush() {                                       // тот же журнал, что у движка: панель могут закрыть, а файл останется
    if (mock || !req || !core || !core.st.hello || !unsaved.length) return;
    try { req("fs").appendFileSync(core.st.hello.log, unsaved.join("\n") + "\n"); } catch (e) {}
    unsaved = [];
  }
  function log(m) {
    lines.push(new Date().toTimeString().slice(0, 8) + "  " + m);
    if (lines.length > 400) lines.shift();
    unsaved.push(stampNow() + " панель: " + m);
    flush();
    var el = $("#log"); el.textContent = lines.join("\n"); el.scrollTop = 1e9;
  }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function num(x, d) { return Number(x).toFixed(d == null ? 1 : d).replace(".", ",").replace(/,0$/, ""); }
  function many(n, a, b, c) { var x = n % 100, y = n % 10; return n + " " + (x > 10 && x < 20 ? c : y === 1 ? a : y > 1 && y < 5 ? b : c); }
  function pct(x) { return Math.round(100 * x) + " %"; }
  function show(sel, yes) { $(sel).classList.toggle("hide", !yes); }
  function load(k, d) { try { var v = JSON.parse(localStorage.getItem(k) || "null"); return v == null ? d : v; } catch (e) { return d; } }
  function store(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
  function file(p) { return String(p).split(/[\\\/]/).pop(); }

  // ---------------------------------------------------------------- связь с Premiere и движком
  var core, engine = null, req = null, upd = null, conf = {};
  var sys = function (type) {
    var p = decodeURI(cep.getSystemPath(type));
    return navigator.platform.indexOf("Win") >= 0 ? p.replace("file:///", "") : p.replace("file://", "");
  };
  var hostReady = Promise.resolve();
  if (mock) core = mock.core(log);
  else {
    if (!cep) { document.body.innerHTML = "<p style='padding:20px'>uBur работает внутри Premiere Pro: Окно → Расширения → uBur.</p>"; return; }
    req = window.cep_node ? window.cep_node.require : (typeof require !== "undefined" ? require : null);
    if (!req) { log("Панели нужен CEP с Node.js"); show("#logBox", true); return; }
    var fs = req("fs"), path = req("path"), ext = sys("extension");
    try { conf = JSON.parse(fs.readFileSync(path.join(ext, "config.json"), "utf8").replace(/^﻿/, "")); } catch (e) {}
    var evalES = function (code) { return new Promise(function (res) { cep.evalScript(code, res); }); };
    // Скрипт для Premiere читаем сами и передаём без единой не-латинской буквы: тогда кириллица не зависит от настроек системы,
    // а после обновления не нужен перезапуск Premiere
    try {
      hostReady = evalES(fs.readFileSync(path.join(ext, "jsx", "host.jsx"), "utf8").replace(/[^\x00-\x7f]/g, function (c) {
        return "\\u" + ("000" + c.charCodeAt(0).toString(16)).slice(-4);
      }) + "\n;'ok'").then(function (r) {
        if (r !== "ok") return evalES("$.evalFile(" + JSON.stringify(path.join(ext, "jsx", "host.jsx").replace(/\\/g, "/")) + ")");
      });
    } catch (e) { log("host.jsx: " + e.message); }
    if (!conf.toolDir || !fs.existsSync(path.join(conf.toolDir, "ubur", "server.py"))) {
      fatal("Программа uBur не найдена", "Запустите установщик uBur ещё раз и перезапустите Premiere.");
      return;
    }
    engine = window.uBurEngine.makeEngine({ req: req, toolDir: conf.toolDir, python: conf.python || (navigator.platform.indexOf("Win") >= 0 ? "python" : "python3"), log: log });
    core = window.uBurCore.makeCore({ evalES: evalES, engine: engine, req: req, log: log });
    window.addEventListener("unload", function () { engine.stop(); });
  }
  var st = core.st;

  function fatal(t, h) { $("#hero").innerHTML = "<b class='big err'>" + esc(t) + "</b><div class='hint'>" + esc(h) + "</div>"; show("#bar", false); }

  // ---------------------------------------------------------------- состояние
  var base = load("ubur_base", { style: "normal", tempo: 0, opts: {}, look: { on: false }, talk: { on: false, language: "tgk", ai: "claude", bad: "cover" }, layout: "layers" });
  var ui = { phase: "boot", active: null, quiet: false, files: [], looked: false, talked: null };
  var strip = S.makeStrip($("#big"), $("#small"), {
    onGo: go, describe: describe, onHover: function (t) { $("#hover").textContent = t || "Щёлкните по ленте — Premiere перейдёт в это место"; }
  });

  function cfg() { return st.cfg; }
  function K() { return Math.max(1, st.view ? st.view.lanes.length : st.people || 1); }
  function who(k) { var n = cfg() && cfg().names && cfg().names[k]; return n || "Человек " + (k + 1); }
  function keep() {
    var c = cfg(); if (!c) return;
    ["style", "tempo", "opts", "look", "talk", "cut_pauses", "sens"].forEach(function (k) { if (c[k] !== undefined) base[k] = c[k]; });
    if (!st.info.multicam) base.layout = c.layout;
    store("ubur_base", base);
  }
  function camInfo() {
    var r = {}, c = cfg() || { cams: {} };
    for (var v in c.cams) {
      var role = c.cams[v], sees = (role.match(/S\d+/g) || []).map(function (s) { return +s.slice(1) - 1; });
      r[v] = { wide: role === "wide" || (sees.length > 1 && sees.length >= K()), who: sees, all: role === "all" || /\//.test(role) };
    }
    return r;
  }
  function describe(s) {
    var c = camInfo()["V" + s[2]], what = { reaction: "слушает " + who(s[4]), wide: "общий план", overlap: "говорят вместе", pause: "пауза", open: "начало", close: "финал", cover: "прикрыто" }[s[3]];
    return (s[2] ? "V" + s[2] : "нет картинки") + " · " + (what || (c && c.wide ? "общий план" : "говорит " + who(Math.max(0, s[4])))) + " · " + num(s[1] - s[0]) + " с";
  }

  // ---------------------------------------------------------------- ход работы
  var STEPS = ["Секвенция", "Микрофоны", "Камеры", "План"];
  function work(on, steps) {
    show("#go", !on); show("#prog", on); show("#steps", !!steps);
    if (on) say("Готовлю…", 0, steps ? 1 : 0);
  }
  function say(text, part, step) {
    $("#pTxt").textContent = text; $("#pBar").style.width = Math.round(100 * Math.max(0, Math.min(1, part || 0))) + "%";
    if (step) $("#steps").innerHTML = STEPS.map(function (s, i) { return "<span class='" + (i + 1 < step ? "ok" : i + 1 === step ? "on" : "") + "'>" + s + "</span>"; }).join("");
  }
  $("#stop").onclick = function () { core.stop(); say("Останавливаю…", 1); };
  function oops(e, what) {
    if (e && e.cancelled) { log("Остановлено"); return; }
    log("✖ " + (what ? what + ": " : "") + (e && e.message || e));
    var w = $("#err") || document.createElement("div");
    w.id = "err"; w.className = "card"; w.style.borderColor = "#5c2a27";
    w.innerHTML = "<div class='line'><b class='err'>Не получилось</b><button class='x'>✕</button></div><div style='margin-top:4px;overflow-wrap:anywhere'>" + esc(e && e.message || e) + "</div>";
    w.querySelector("button").onclick = function () { w.remove(); };
    $(".top").after(w);
    window.scrollTo(0, 0);
  }
  function calm() { var w = $("#err"); if (w) w.remove(); }

  // ---------------------------------------------------------------- начало
  function paintHero() {
    var a = ui.active, h = $("#hero"), done = !!st.view && ui.phase !== "boot";
    show("#hero", !done && !ui.sync); show("#work", done); show("#bar", !ui.sync && (done || !!(a && a.id) || ui.phase === "reading"));
    $("#seq").textContent = a && a.name ? a.name : "нет секвенции";
    if (done) strip.draw();                                  // пока блок был скрыт, рисовать было негде
    if (done || ui.sync) return paintBar();
    var t = a && a.end ? Number(a.end) / 254016000000 : 0;
    h.innerHTML = a && a.id ?
      "<b class='big'>" + esc(a.name) + "</b><div class='hint'>" + S.tc(t) + " · исходную секвенцию uBur не меняет, монтаж будет в новой</div>" +
      "<div class='how'><div><i>1</i><span>Послушаю микрофоны: кто и когда говорит</span></div><div><i>2</i><span>Посмотрю камеры: кто на какой</span></div>" +
      "<div><i>3</i><span>Покажу монтаж. Поправите — и готово</span></div></div>" +
      "<div class='alt'><span class='hint'>Камеры и звук ещё не подогнаны друг к другу?</span><button class='btn' id='toSync'>Синхронизировать файлы</button></div>" :
      "<b class='big'>С чего начнём?</b>" +
      "<div class='way'><b>Есть только файлы с камер и рекордеров</b><span class='hint'>uBur подгонит их друг к другу по звуку и соберёт секвенцию</span><button class='btn y' id='toSync'>Синхронизировать файлы</button></div>" +
      "<div class='way'><b>Синхронная секвенция уже есть</b><span class='hint'>Откройте её на таймлайне: камеры друг над другом, под ними звук. Подойдёт и готовый мультикам</span></div>";
    $("#toSync").onclick = function () { ui.sync = true; ui.files = []; ui.why = ""; show("#sync", true); show("#synced", false); paintFiles(); paintHero(); pollFiles(); };
    paintBar();
  }
  function paintBar() {
    var r = ui.phase === "done";
    if (!st.view) { $("#goTxt").textContent = "Разобрать секвенцию"; $("#goSub").textContent = ""; $("#go").disabled = false; return; }
    $("#goTxt").textContent = r ? "Смонтировать ещё раз" : "Смонтировать";
    $("#goSub").textContent = st.view.stats ? many(st.view.stats.cuts, "склейка", "склейки", "склеек") : "";
    $("#go").disabled = !!st.bad;
  }
  $("#go").onclick = function () { if (!st.view) read(); else cut(); };

  function fill(c) {                                       // недостающее — из привычных настроек
    for (var k in base) if (c[k] === undefined) c[k] = JSON.parse(JSON.stringify(base[k]));
    c.opts = c.opts || {}; c.look = c.look || { on: false }; c.talk = c.talk || { on: false, language: "tgk", ai: "claude", bad: "cover" };
    if (st.info.multicam) c.layout = "multicam";
    return c;
  }

  async function read() {
    calm(); ui.phase = "reading"; ui.quiet = true; show("#other", false); show("#done", false); work(true, true); paintHero();
    try {
      await hostReady;
      await core.read(JSON.parse(JSON.stringify(base)), say);
      fill(st.cfg);
      ui.looked = false; ui.talked = null; st.bad = "";
      ui.phase = "ready"; ui.active = { id: st.info.id, name: st.info.name, end: st.info.end };
      var d = st.desc; (d.warnings || []).forEach(function (w) { log("⚠ " + w); });
      log("«" + st.info.name + "»: камер " + d.cams.filter(function (c) { return c.kind === "camera"; }).length + ", людей " + K() + ", " + S.tc(d.duration));
      paintAll();
      if (cfg().look.on) startLook();
      if (cfg().talk.on) startTalk(true);
      if (cfg().layout !== base.layout) keep();
    } catch (e) { ui.phase = "idle"; oops(e, "Разбор"); }
    ui.quiet = false; work(false); paintHero();
  }
  $("#otherGo").onclick = function () { st.view = null; read(); };

  // ---------------------------------------------------------------- пересчёт
  var wait = null, full = false;
  function replan(now, people) {                             // people — изменился состав людей: перерисовать и «Кто где»
    keep(); clearTimeout(wait); full = full || !!people;
    wait = setTimeout(async function () {
      try { await core.plan(cfg()); st.bad = ""; } catch (e) { st.bad = e.message; }
      paintPlan(); if (full) paintWho(); else paintShares(); full = false; paintBar();
    }, now ? 0 : 90);
  }
  function paintAll() { paintPlan(); paintWho(); paintStyle(); paintFine(); paintSmart(); paintLayout(); paintBar(); }

  function paintPlan() {
    var v = st.view, d = st.desc, s = v && v.stats;
    if (!v) return;
    strip.set(v, camInfo(), d.duration);
    $("#planNote").textContent = many(s.cuts, "склейка", "склейки", "склеек") + " · план " + num(s.avg) + " с";
    $("#legend").innerHTML = s.talk.map(function (t, k) { return "<span><i style='background:" + S.PEOPLE[k % 8] + "'></i>" + esc(who(k)) + "</span>"; }).join("") +
      (s.wide > 0.001 ? "<span><i style='background:" + S.WIDE + "'></i>общий " + pct(s.wide) + "</span>" : "") +
      (s.reactions ? "<span><i class='r'></i>реакций " + s.reactions + "</span>" : "") +
      (s.removed > 0.5 ? "<span><i style='background:#ff5a52'></i>вырежу " + S.tc(s.removed) + "</span>" : "");
    var w = [];
    if (st.bad) w.push(st.bad);
    if (/ — uBur( \d+)?$/.test(st.info.name)) w.push("Это уже готовый монтаж uBur. Для нового варианта лучше открыть исходную секвенцию.");
    (d.warnings || []).concat(v.warnings || []).forEach(function (x) { w.push(x); });
    $("#warns").innerHTML = w.map(function (x) { return "<div class='note'>" + esc(x) + "</div>"; }).join("");
  }

  // ---------------------------------------------------------------- кто где
  function rest(n, not) { var r = []; for (var i = 0; i < n; i++) if (i !== not) r.push("S" + (i + 1)); return r.join("/"); }
  function roleOptions(now) {
    var n = K(), o = [["wide", "Общий"]], k, j;
    for (k = 0; k < n; k++) o.push(["S" + (k + 1), who(k)]);
    if (n > 2) for (k = 0; k < n; k++) for (j = k + 1; j < n; j++) o.push(["S" + (k + 1) + "+S" + (j + 1), who(k) + " и " + who(j)]);
    if (n > 1) o.push(["all", "Кто говорит"]);
    if (n > 2) for (k = 0; k < n; k++) o.push([rest(n, k), "Кто говорит, кроме: " + who(k)]);
    if (!o.some(function (x) { return x[0] === now; }) && /^S\d/.test(now)) o.push([now, "Кто говорит: " + now.split("/").map(function (s) { return who(+s.slice(1) - 1); }).join(", ")]);
    o.push(["ignore", "Не брать"]);
    return o.map(function (x) { return "<option value='" + x[0] + "'" + (x[0] === now ? " selected" : "") + ">" + esc(x[1]) + "</option>"; }).join("");
  }
  function tint(role) {
    var sees = (String(role).match(/S\d+/g) || []);
    return role === "wide" ? S.WIDE : role === "all" || /\//.test(role) ? "#ececef" : sees.length ? S.PEOPLE[(+sees[0].slice(1) - 1) % 8] : "#2a2a31";
  }
  function shareText(k) {
    var c = cfg(), own = Object.keys(c.mics || {}).filter(function (i) { return c.mics[i] === k + 1; })[0] || Object.keys(c.mics || {}).filter(function (i) { return c.mics[i]; })[0], v = st.view;
    return (own || "нет микрофона") + (v && v.stats.talk[k] != null ? " · говорит " + pct(v.stats.talk[k]) : "");
  }
  function paintShares() { $$("#people span").forEach(function (e, k) { e.textContent = shareText(k); }); }
  function paintWho() {
    var d = st.desc, c = cfg(), i, box = $("#people");
    if (!d || !c) return;
    box.innerHTML = "";
    for (i = 0; i < K(); i++) (function (k) {
      var p = document.createElement("div");
      p.className = "person"; p.style.setProperty("--c", S.PEOPLE[k % 8]);
      p.innerHTML = "<i></i><input maxlength='24' placeholder='Человек " + (k + 1) + "' title='Имя — для меток и подписей'><span>" + esc(shareText(k)) + "</span>";
      var inp = p.querySelector("input");
      inp.value = c.names && c.names[k] || "";
      inp.onchange = function () { c.names = c.names || []; while (c.names.length <= k) c.names.push(""); c.names[k] = inp.value.trim(); replan(true, true); };
      inp.onkeydown = function (e) { if (e.key === "Enter") inp.blur(); };
      box.appendChild(p);
    })(i);
    var doubt = [], cams = $("#cams");
    cams.innerHTML = "";
    d.cams.filter(function (x) { return x.kind === "camera" || (c.cams[x.id] && c.cams[x.id] !== "ignore"); }).forEach(function (x) {
      var role = c.cams[x.id] || "ignore", w = st.who[x.id], unsure = w && !w.ok && (w.sure < 0.35 || !w.role), el = document.createElement("div"), pic = st.thumbs[x.id];
      if (unsure && role !== "ignore") doubt.push(x.id);
      el.className = "cam" + (role === "ignore" ? " off" : ""); el.style.setProperty("--c", tint(role));
      el.innerHTML = "<div class='pic'>" + (pic ? "" : "<span class='no'>" + (x.offline ? "файл не найден" : x.nested ? "вложенная секвенция" : "нет кадра") + "</span>") + "<b>" + x.id + "</b>" +
        (unsure && role !== "ignore" ? "<span class='q' title='Не уверен — проверьте'>?</span>" : "") + "</div><select>" + roleOptions(role) + "</select><small title='" + esc(x.name) + "'>" + esc(x.name) + "</small>";
      if (pic) el.querySelector(".pic").style.backgroundImage = 'url("' + pic + '")';
      el.querySelector("select").onchange = function () { c.cams[x.id] = this.value; if (st.who[x.id]) st.who[x.id].ok = true; replan(true); paintWho(); paintStyle(); if (c.look.on) startLook(); };
      cams.appendChild(el);
    });
    var note = $("#whoNote"), why = Object.keys(st.who).map(function (k) { return st.who[k].why; }).filter(Boolean)[0];
    note.textContent = why ? "лица не распознаю — расставьте сами" : doubt.length ? "проверьте " + doubt.join(", ") : st.recalled ? "как в прошлый раз" : "определил сам, взгляните";
    note.className = doubt.length || why ? "warn" : ""; note.title = why || "";
    paintMics();
  }

  function micText(m) {
    var f = st.found[m.id];
    if (m.kind === "offline") return "файл не найден";
    if (f) return { voice: "слышно одного человека · " + S.tc(f.seconds), same: "дубль " + f.like, room: "общий звук, слышно всех", silent: "тишина" }[f.role] || "";
    return { camera: "звук камеры, не слушал", music: "похоже на музыку", short: "короткий звук", recorder: m.muted ? "выключена, не слушал" : "не слушал" }[m.kind] || "";
  }
  function paintMics() {
    var c = cfg(), box = $("#mics"), d = st.desc, used = Object.keys(c.mics || {}).filter(function (i) { return c.mics[i]; });
    box.innerHTML = "";
    d.mics.forEach(function (m) {
      var r = document.createElement("div"), n = Math.max.apply(null, [0].concat(used.map(function (i) { return c.mics[i]; }))), o = "<option value='0'>Не нужен</option>", k, now = c.mics[m.id] || 0;
      r.className = "f";
      for (k = 1; k <= Math.min(8, n + 1); k++) o += "<option value='" + k + "'" + (now === k ? " selected" : "") + ">" + (k > n ? "+ ещё человек" : esc(who(k - 1))) + "</option>";
      r.innerHTML = "<div class='n' title='" + esc(m.name) + "'>" + m.id + " · " + esc(m.name) + "<small>" + esc(micText(m)) + "</small></div><select" + (m.kind === "offline" ? " disabled" : "") + ">" + o + "</select>";
      r.querySelector("select").onchange = async function () {
        c.mics[m.id] = +this.value;
        var ids = Object.keys(c.mics).map(function (i) { return c.mics[i]; }).filter(Boolean), map = {}, j = 0;   // номера людей — без дыр
        ids.sort(function (a, b) { return a - b; }).forEach(function (x) { if (!map[x]) map[x] = ++j; });
        for (var i in c.mics) if (c.mics[i]) c.mics[i] = map[c.mics[i]];
        if (c.mics[m.id] && !st.found[m.id]) {
          work(true); try { await core.listen([m.id], say); } catch (e) { c.mics[m.id] = 0; oops(e, "Звук"); } work(false);
        }
        replan(true, true);
      };
      box.appendChild(r);
    });
    if (used.length === 1) {
      var r = document.createElement("div"), s = (c.split || {})[used[0]] || 1;
      r.className = "f";
      r.innerHTML = "<div class='n'>Сколько людей на " + used[0] + "<small>Один микрофон на всех: различу голоса по тембру</small></div><select>" +
        [1, 2, 3, 4].map(function (x) { return "<option" + (x === s ? " selected" : "") + ">" + x + "</option>"; }).join("") + "</select>";
      r.querySelector("select").onchange = function () { c.split = {}; c.split[used[0]] = +this.value; replan(true, true); };
      box.appendChild(r);
    }
    var t = document.createElement("div");
    t.className = "f";
    t.innerHTML = "<div class='n'>Ловить тихую речь<small>Больше — если пропускает реплики, меньше — если дёргается на шорохи</small></div><input type='range' min='0' max='100' step='10' style='width:110px'>";
    var rg = t.querySelector("input"); rg.value = 100 * (c.sens == null ? 0.5 : c.sens); rg.onchange = function () { c.sens = rg.value / 100; replan(true); };
    box.appendChild(t);
    d.cams.filter(function (x) { return x.kind !== "camera"; }).forEach(function (x) {
      var r = document.createElement("div"); r.className = "f";
      r.innerHTML = "<div class='n' title='" + esc(x.name) + "'>" + x.id + " · " + esc(x.name) + "<small>" + (x.kind === "graphics" ? "титры или графика — не трогаю" : "перебивки — не трогаю") + "</small></div>" +
        (x.kind === "graphics" ? "<span></span>" : "<button class='btn'>Это камера</button>");
      var b = r.querySelector("button"); if (b) b.onclick = function () { c.cams[x.id] = "wide"; replan(true); paintWho(); };
      box.appendChild(r);
    });
    var again = document.createElement("div");
    again.className = "acts";
    again.innerHTML = "<button class='btn'>Определить камеры заново</button>";
    again.firstChild.onclick = async function () { work(true); try { c.cams = await core.who(c, say); replan(true, true); } catch (e) { oops(e, "Камеры"); } work(false); };
    box.appendChild(again);
  }

  // ---------------------------------------------------------------- характер
  var styles = null;
  function val(k) {                                         // значение настройки с учётом характера и темпа — как посчитает движок
    var c = cfg(), o = c.opts || {};
    if (o[k] != null) return o[k];
    var s = (st.hello && st.hello.styles || {})[c.style || "normal"] || {}, f = Math.pow(2, -0.9 * (c.tempo || 0)), x = s[k];
    return k === "min_shot" || k === "max_shot" ? Math.round(10 * x * f) / 10 : x;
  }
  function setOpt(k, v) { cfg().opts[k] = v; replan(); }
  $$("#style button").forEach(function (b) {
    b.onclick = function () { var c = cfg(); c.style = b.dataset.v; c.tempo = 0; c.opts = {}; paintStyle(); paintFine(); replan(true); };
  });
  $("#dice").onclick = function () { var c = cfg(); c.opts.variant = (c.opts.variant || 1) + 1; replan(true); };
  function word(x, w) { return w[Math.min(w.length - 1, Math.floor(x * w.length))]; }
  function slider(id, get, set, text) {
    var el = $(id), out = $(id + "V");
    el.oninput = function () { set(+el.value); out.textContent = text(+el.value); paintFine(true); replan(); };
    return function () { el.value = get(); out.textContent = text(+el.value); };
  }
  var sliders = [
    slider("#tempo", function () { return Math.round(100 * (cfg().tempo || 0)); }, function (v) { cfg().tempo = v / 100; }, function (v) { return Math.abs(v) < 5 ? "как есть" : v < 0 ? "реже" : "чаще"; }),
    slider("#wide", function () { return Math.round(100 * val("wide_amount")); }, function (v) { cfg().opts.wide_amount = v / 100; }, function (v) { return word(v / 101, ["почти нет", "мало", "в меру", "часто", "много"]); }),
    slider("#react", function () { return Math.round(100 * val("reaction_amount")); }, function (v) { cfg().opts.reaction_amount = v / 100; }, function (v) { return v < 3 ? "нет" : word(v / 101, ["редко", "мало", "в меру", "часто", "много"]); })
  ];
  function paintStyle() {
    $$("#style button").forEach(function (b) { b.classList.toggle("on", b.dataset.v === (cfg().style || "normal")); });
    sliders.forEach(function (f) { f(); });
    $("#wide").closest(".sl").classList.toggle("hide", !Object.keys(camInfo()).some(function (v) { return camInfo()[v].wide; }));
    $("#react").closest(".sl").classList.toggle("hide", K() < 2);
  }
  var FINE = [
    ["min_shot", "Самый короткий план, с", "", 0.5, 20, 0.5], ["max_shot", "Самый длинный план, с", "0 — сколько угодно", 0, 120, 1],
    ["ignore_short", "Не прыгать на «ага» короче, с", "Короткое поддакивание не перебьёт говорящего", 0, 5, 0.1], ["lead", "Склейка раньше слова, с", "", 0, 1, 0.02],
    ["overlap_wide", "Говорят вместе — общий план", ""], ["silence_wide", "Долгая пауза — общий план", "", 2.6], ["open_wide", "Начать с общего плана", "", 3], ["close_wide", "Закончить общим планом", "", 2],
    ["zoom", "Второй ракурс наездом", "Та же камера чуть крупнее. Выручает, когда камера одна", 1.15, 1]
  ];
  function paintFine(soft) {
    var box = $("#fineBody");
    if (soft && !$("#fine").open) return;
    box.innerHTML = "";
    FINE.forEach(function (f) {
      var k = f[0], isNum = f.length === 6, r = document.createElement(isNum ? "div" : "label"), v = val(k), off = k === "zoom" ? 1 : 0;
      r.className = "f";
      r.innerHTML = "<div class='n'>" + f[1] + (f[2] ? "<small>" + f[2] + "</small>" : "") + "</div>" +
        (isNum ? "<input type='number' min='" + f[3] + "' max='" + f[4] + "' step='" + f[5] + "'>" : "<span class='sw'><input type='checkbox'><span></span></span>");
      var i = r.querySelector("input");
      if (isNum) { i.value = v; i.onchange = function () { var x = parseFloat(String(i.value).replace(",", ".")); if (x >= f[3] && x <= f[4]) setOpt(k, x); else i.value = val(k); }; }
      else if (k === "overlap_wide") { i.checked = !!v; i.onchange = function () { setOpt(k, i.checked); }; }
      else { i.checked = v > off; i.onchange = function () { setOpt(k, i.checked ? f[3] : off); }; }
      box.appendChild(r);
    });
    var p = document.createElement("div");
    p.className = "f";
    p.innerHTML = "<div class='n'>Вырезать паузы длиннее, с<small>0 — не вырезать. Для мультикама недоступно</small></div><input type='number' min='0' max='10' step='0.1'>";
    var pi = p.querySelector("input"); pi.value = cfg().cut_pauses || 0; pi.disabled = cfg().layout === "multicam";
    pi.onchange = function () { cfg().cut_pauses = Math.max(0, parseFloat(String(pi.value).replace(",", ".")) || 0); paintLayout(); replan(true); };
    box.appendChild(p);
    var a = document.createElement("div");
    a.className = "acts"; a.innerHTML = "<button class='btn'>Вернуть как было</button>";
    a.firstChild.onclick = function () { cfg().opts = {}; cfg().tempo = 0; cfg().cut_pauses = 0; paintStyle(); paintFine(); paintLayout(); replan(true); };
    box.appendChild(a);
  }

  // ---------------------------------------------------------------- умный режим
  var jobs = {};
  function job(id, text, part) {
    var el = $(id);
    el.classList.toggle("hide", text == null);
    if (text != null) { el.querySelector("i").style.width = Math.round(100 * part) + "%"; el.querySelector("span").textContent = text; }
  }
  $("#lookOn").onchange = function () { var c = cfg(); c.look.on = this.checked; if (this.checked) startLook(); else { core.dropLook(); job("#lookJob"); replan(true); } paintSmart(); };
  $("#talkOn").onchange = function () { var c = cfg(); c.talk.on = this.checked; if (!this.checked) { core.dropTalk(); job("#talkJob"); } else startTalk(true); replan(true); paintSmart(); };
  async function startLook() {
    if (jobs.look) return jobs.look;
    jobs.look = (async function () {
      try {
        job("#lookJob", "Смотрю картинку…", 0);
        var r = await core.look(cfg(), function (m, p) { job("#lookJob", m, p); });
        ui.looked = true; ui.faces = r.faces;
        if (r.faces) log("⚠ " + r.faces);
        await core.plan(cfg()); paintPlan(); paintBar();
      } catch (e) { if (!e.cancelled) { cfg().look.on = false; oops(e, "Картинка"); } }
      jobs.look = null; job("#lookJob"); paintSmart();
    })();
    return jobs.look;
  }
  async function startTalk(cached) {
    if (jobs.talk) return jobs.talk;
    jobs.talk = (async function () {
      try {
        if (!cached) job("#talkJob", "Готовлю звук…", 0);
        var c = JSON.parse(JSON.stringify(cfg())); c.talk.cached = !!cached;
        if (cached && !(st.hello.keys[c.talk.ai] || c.talk.ai === "ollama")) c.talk.ai = "";
        var r = await core.talk(c, function (m, p) { if (!cached) job("#talkJob", m, p); });
        ui.talked = r.missing ? null : r;
        (r.warnings || []).forEach(function (w) { log("⚠ " + w); });
        if (!r.missing) { await core.plan(cfg()); paintPlan(); paintBar(); }
      } catch (e) { if (!e.cancelled) oops(e, "Речь"); }
      jobs.talk = null; job("#talkJob"); paintSmart();
    })();
    return jobs.talk;
  }
  function paintSmart() {
    var c = cfg(), t = c.talk, k = st.hello.keys || {}, box = $("#talkBox"), n = [];
    $("#lookOn").checked = !!c.look.on; $("#talkOn").checked = !!t.on;
    if (c.look.on && ui.looked) n.push(ui.faces ? "без лиц" : "картинка ✓");
    if (t.on && ui.talked) n.push("речь ✓");
    $("#smartNote").textContent = n.join(" · ");
    box.classList.toggle("hide", !t.on || !!jobs.talk);
    if (!t.on) return;
    var ready = k.elevenlabs, aiOk = !t.ai || t.ai === "ollama" || k[t.ai];
    function opts(list, now) { return list.map(function (o) { return "<option value='" + o[0] + "'" + (o[0] === now ? " selected" : "") + ">" + o[1] + "</option>"; }).join(""); }
    box.innerHTML = (ready ? "" : "<div class='f'><div class='n'>Ключ ElevenLabs<small>Распознаёт таджикскую речь. elevenlabs.io → API Keys</small></div><input type='password' data-key='elevenlabs' style='width:130px'></div>") +
      "<div class='f'><div class='n'>Язык беседы</div><select id='tLang'>" + opts([["tgk", "Таджикский"], ["rus", "Русский"], ["uzb", "Узбекский"], ["eng", "Английский"], ["", "Определить самому"]], t.language || "") + "</select></div>" +
      "<div class='f'><div class='n'>Смысл разбирает<small>Кто найдёт сильные мысли, шутки и оговорки</small></div><select id='tAi'>" + opts([["claude", "Claude"], ["gemini", "Gemini"], ["ollama", "Ollama на компьютере"], ["", "Никто, только текст"]], t.ai || "") + "</select></div>" +
      (aiOk ? "" : "<div class='f'><div class='n'>Ключ " + (t.ai === "claude" ? "Claude<small>console.anthropic.com → API Keys</small>" : "Gemini<small>aistudio.google.com → Get API key</small>") + "</div><input type='password' data-key='" + t.ai + "' style='width:130px'></div>") +
      "<div class='f'><div class='n'>Оговорки</div><select id='tBad'>" + opts([["cover", "Прикрыть"], ["mark", "Только отметить"], ["off", "Не трогать"]], t.bad || "cover") + "</select></div>" +
      "<label class='f'><div class='n'>Наезд на сильной фразе</div><span class='sw'><input type='checkbox' id='tPunch'" + (t.punch === false ? "" : " checked") + "><span></span></span></label>" +
      "<div class='acts' style='margin:6px 0 8px'>" + (ui.talked ? "<button class='btn' id='tSrt'>Субтитры .srt</button><button class='btn' id='tRun'>Разобрать заново</button>" :
        "<button class='btn y' id='tRun'" + (ready && aiOk ? "" : " disabled") + ">Распознать речь</button><span class='hint'>" + S.tc(st.desc.duration) + " звука уйдёт в ElevenLabs</span>") + "</div>" +
      (ui.talked ? "<div class='hint' style='margin-bottom:8px'>" + many(ui.talked.words, "слово", "слова", "слов") + ", сильных мест: " + ui.talked.strong + "</div>" : "");
    $$("#talkBox [data-key]").forEach(function (i) {
      i.onchange = async function () {
        var s = {}; s[i.dataset.key] = i.value.trim();
        if (!s[i.dataset.key]) return;
        try { st.hello.keys = await core.keys(s); log("Ключ сохранён"); } catch (e) { oops(e, "Ключ"); }
        paintSmart();
      };
    });
    $("#tLang").onchange = function () { t.language = this.value; ui.talked = null; keep(); startTalk(true); };
    $("#tAi").onchange = function () { t.ai = this.value; keep(); paintSmart(); };
    $("#tBad").onchange = function () { t.bad = this.value; replan(true); };
    $("#tPunch").onchange = function () { t.punch = this.checked; replan(true); };
    $("#tRun").onclick = function () { startTalk(false); paintSmart(); };
    if ($("#tSrt")) $("#tSrt").onclick = srt;
  }
  async function srt() {
    try { var r = await core.srt(cfg()); log("Субтитры: " + r.path); this.textContent = "Готово: " + file(r.path); reveal(r.path); } catch (e) { oops(e, "Субтитры"); }
  }
  function reveal(p) {
    if (!req) return;
    var cp = req("child_process");
    try { if (navigator.platform.indexOf("Win") >= 0) cp.spawn("explorer.exe", ["/select,", p.replace(/\//g, "\\")], { detached: true }); else cp.spawn("open", ["-R", p], { detached: true }); } catch (e) {}
  }

  // ---------------------------------------------------------------- что получить
  var HINT = {
    layers: "Каждая камера на своей дорожке. Лишние куски выключены, а не удалены — любую склейку легко поправить. Звук остаётся весь.",
    multicam: "Живой мультикам-клип: ракурс куска меняется цифрой 1–9. Под ним — все дорожки звука. Premiere сам сохранит проект, закроет его и откроет снова, рядом останется копия.",
    single: "Одна чистая видеодорожка: сразу на цвет и графику. Звук остаётся весь."
  };
  $$("#layout button").forEach(function (b) { b.onclick = function () { cfg().layout = b.dataset.v; if (b.dataset.v === "multicam") cfg().cut_pauses = 0; keep(); paintLayout(); paintFine(true); replan(true); }; });
  function paintLayout() {
    var l = cfg().layout, mc = !!st.info.multicam, fx = (st.info.effects || st.info.titles) && !mc;
    $$("#layout button").forEach(function (b) { b.classList.toggle("on", b.dataset.v === l); b.disabled = mc && b.dataset.v !== "multicam"; });
    $("#layoutHint").innerHTML = (mc ? "На таймлайне уже мультикам — переключу ракурсы в его копии. " : "") + HINT[l] +
      (fx && l === "layers" && !cfg().cut_pauses ? " <span class='warn'>В секвенции есть эффекты или титры: режу прямо в Premiere, чтобы их сохранить, это чуть дольше.</span>" : "") +
      (fx && (l === "single" || (l === "layers" && cfg().cut_pauses)) ? " <span class='warn'>Эффекты и титры могут потеряться: для них выберите «Слоями» без вырезания пауз или «Мультикам».</span>" : "");
  }

  // ---------------------------------------------------------------- смонтировать
  async function cut() {
    calm(); ui.quiet = true; show("#done", false); work(true); core.st.result = null;
    var t0 = Date.now();
    try {
      if (jobs.look) { say("Досматриваю картинку", 0.02); await jobs.look; }
      if (jobs.talk) { say("Дослушиваю речь", 0.02); await jobs.talk; }
      keep();
      var r = await core.cut(cfg(), cfg().layout || "layers", say);
      r.took = (Date.now() - t0) / 1000;
      ui.phase = "done"; ui.active = { id: r.id, name: r.name };
      log("✓ «" + r.name + "»: " + many(r.stats.cuts, "склейка", "склейки", "склеек") + " за " + num(r.took) + " с, способ: " + ({ xml: "XML", native: "разрез в Premiere", multicam: "мультикам" }[r.how] || "—"));
      (r.notes || []).forEach(function (n) { log("⚠ " + n); });
      paintDone(); window.scrollTo(0, 0);
    } catch (e) { oops(e, "Монтаж"); }
    ui.quiet = false; work(false); paintHero();
  }
  function paintDone() {
    var r = st.result, s = r && r.stats, c = r && r.checks || [], el = $("#done");
    show("#done", !!r);
    if (!r) return;
    el.innerHTML = "<div class='resh'><span class='dot'>✓</span><span title='" + esc(r.name) + "'>" + esc(r.name) + "</span></div>" +
      "<div class='kv'><div><b>" + s.cuts + "</b><span>склеек</span></div><div><b>" + num(s.avg) + " с</b><span>средний</span></div><div><b>" + pct(s.wide) + "</b><span>общий</span></div><div><b>" +
      (s.removed > 0.5 ? "−" + S.tc(s.removed) : s.reactions) + "</b><span>" + (s.removed > 0.5 ? "паузы" : "реакций") + "</span></div></div>" +
      (r.notes || []).map(function (n) { return "<div class='note'>" + esc(n) + "</div>"; }).join("") +
      (c.length ? "<div class='hint' style='margin-top:9px'>Взгляните на " + many(c.length, "место", "места", "мест") + " — щелчок перенесёт туда:</div><ul class='spots'>" +
        c.map(function (x, i) { return "<li data-i='" + i + "'><b>" + S.tc(x.t0) + "</b><span>" + esc(x.text) + "</span></li>"; }).join("") + "</ul>" : "<div class='hint'>Сомнительных мест не нашёл.</div>") +
      "<div class='acts'><button class='btn' id='dUndo'>Отменить</button>" + (r.restored ? "" : "<button class='btn' id='dDice'>Другой вариант</button>") + (ui.talked && !r.restored ? "<button class='btn' id='dSrt'>Субтитры .srt</button>" : "") + "</div>";
    $$("#done .spots li").forEach(function (li) { li.onclick = function () { core.go(r.id, c[+li.dataset.i].t0).catch(function (e) { log(e.message); }); }; });
    $("#dUndo").onclick = async function () {
      this.disabled = true;
      try { await core.undo(); log("Отменено: «" + r.name + "» удалена"); ui.phase = "ready"; show("#done", false); paintBar(); } catch (e) { oops(e, "Отмена"); this.disabled = false; }
    };
    if ($("#dDice")) $("#dDice").onclick = async function () { var o = cfg().opts; o.variant = (o.variant || 1) + 1; await core.plan(cfg()); paintPlan(); cut(); };
    if ($("#dSrt")) $("#dSrt").onclick = srt;
  }
  function go(t) {
    var r = st.result, id = r && !(r.stats && r.stats.removed > 0.05) ? r.id : st.info.id, mc = st.info.multicam;
    if (mc) {                                                // лента — во времени исходной секвенции, таймлайн — свой
      var T = 254016000000, p = mc.parts.filter(function (q) { var a = q["in"] / T; return t >= a && t < a + (q.end - q.start) / T; })[0];
      if (!p) return;
      t = p.start / T + t - p["in"] / T;
    }
    core.go(id, t).catch(function (e) { log(e.message); });
  }

  // ---------------------------------------------------------------- собрать из файлов
  var VID = /\.(mp4|mov|mxf|mts|m2ts|avi|mkv|braw|crm|r3d|insv)$/i, AUD = /\.(wav|mp3|m4a|aac|aif|aiff|flac|ogg|wma)$/i;
  var JUNK = /^(\.|adobe premiere|ubur$|proxy|proxies|прокси|pluraleyes|peaks?$|cache|thmbnl|sub$)/i;       // служебное и черновики
  function media(p) { return !/(^|[\\\/])\._/.test(p) && (VID.test(p) || AUD.test(p)); }
  // Что снимало и писало: папка = камера или рекордер
  function devices() {
    var by = {}, order = [];
    ui.files.forEach(function (f) {
      var v = VID.test(f.path), d = f.path.replace(/[\\\/][^\\\/]*$/, ""), k = (v ? "v" : "a") + d;
      if (!by[k]) { by[k] = { video: v, dir: file(d) || d, key: k, files: [] }; order.push(by[k]); }
      by[k].files.push(f);
    });
    return order.sort(function (a, b) { return a.video === b.video ? (a.dir < b.dir ? -1 : 1) : a.video ? -1 : 1; });
  }
  function paintFiles() {
    ui.files = ui.files.filter(function (x) { return media(x.path); });
    var d = devices(), n = ui.files.length, cams = d.filter(function (x) { return x.video; }).length;
    show("#syncHow", !n);
    $("#syncList").innerHTML = (n ? "<div class='hint'>Здесь должны быть все камеры и весь звук одной съёмки. Чего нет — добавьте, лишнее уберите крестиком.</div><div class='files'>" + d.map(function (x, i) {
      return "<div title='" + esc(x.files.map(function (f) { return f.name || file(f.path); }).join(", ")) + "'><span><b>" + (x.video ? "Видео" : "Звук") + "</b> · " + esc(x.dir) + "</span><span>" +
        many(x.files.length, "файл", "файла", "файлов") + " <button class='x' data-i='" + i + "'>✕</button></span></div>"; }).join("") + "</div>" : "") +
      (n === 1 ? "<div class='note'>Нужно хотя бы два файла: сверять не с чем</div>" : n && !cams ? "<div class='note'>Видео не нашлось, только звук</div>" : "") +
      (ui.why ? "<div class='note'>" + esc(ui.why) + "</div>" : "");
    $("#syncList").querySelectorAll("button").forEach(function (b) {
      b.onclick = function () { var gone = d[+b.dataset.i].files; ui.files = ui.files.filter(function (f) { return gone.indexOf(f) < 0; }); paintFiles(); };
    });
    show("#syncGo", n > 1); $("#syncN").textContent = many(n, "файл", "файла", "файлов");
    $("#syncDir").textContent = n ? "Добавить папку…" : "Выбрать папку съёмки…";
    $("#syncPick").textContent = n ? "Добавить файлы…" : "Выбрать файлы…"; show("#syncClear", n > 0);
    $("#syncDir").classList.toggle("y", !n);
  }
  function walk(dir, deep, out) {
    var fs = req("fs"), path = req("path"), list = [];
    try { list = fs.readdirSync(dir, { withFileTypes: true }); } catch (e) { return out; }
    list.sort(function (a, b) { return a.name < b.name ? -1 : 1; }).forEach(function (e) {
      if (JUNK.test(e.name) || out.length > 400) return;
      var p = path.join(dir, e.name);
      if (e.isDirectory()) { if (deep < 5) walk(p, deep + 1, out); } else if (media(p)) out.push({ path: p, name: e.name });
    });
    return out;
  }
  function local(p) { p = String(p).replace(/^file:\/\//, ""); try { p = decodeURI(p); } catch (e) {} return /^\/[A-Za-z]:/.test(p) ? p.slice(1) : p; }
  function add(list, where) {                              // новое добавляем к уже выбранному
    var have = {}, n = 0;
    ui.files.forEach(function (f) { have[f.path.toLowerCase()] = 1; });
    list.filter(function (f) { return media(f.path); }).forEach(function (f) {
      if (!have[f.path.toLowerCase()]) { have[f.path.toLowerCase()] = 1; ui.files.push(f); n++; }
    });
    ui.why = n ? "" : list.length ? "Эти файлы уже в списке" : where ? "В папке «" + where + "» нет ни видео, ни звука" : "";
    log("Синхронизация: добавлено файлов " + n + (where ? " из «" + where + "»" : ""));
    paintFiles();
  }
  // Папку спрашиваем у Premiere, не вышло — у самой панели
  async function askFolder() {
    var title = "Папка со съёмкой: видео с камер и звук с рекордеров";
    try { await hostReady; return (await core.host("folder", { title: title })).path; }
    catch (e) { log("Окно папки от Premiere не открылось: " + e.message); }
    var r = window.cep.fs.showOpenDialogEx(false, true, title, "", []);
    if (r && r.err) throw new Error("Окно выбора папки не открылось (код " + r.err + "). Добавьте файлы кнопкой «Добавить файлы»");
    return r && r.data && r.data.length ? local(r.data[0]) : "";
  }
  function askFiles() {
    var r = window.cep.fs.showOpenDialogEx(true, false, "Видео и звук одной съёмки: можно выделить сразу несколько", "", []);
    if (r && r.err) throw new Error("Окно выбора файлов не открылось (код " + r.err + ")");
    return r && r.data ? [].concat(r.data).map(local) : [];
  }
  async function choose(f) {
    if (mock) return;
    calm(); ui.quiet = true;                               // пока открыто окно, Premiere не тревожим
    try { await f(); } catch (e) { oops(e, "Выбор файлов"); }
    ui.quiet = false;
  }
  $("#syncDir").onclick = function () { choose(async function () { var d = await askFolder(); if (d) add(walk(d, 0, []), file(d) || d); }); };
  $("#syncPick").onclick = function () { choose(async function () { var r = askFiles(); if (r.length) add(r.map(function (p) { return { path: p, name: file(p) }; })); }); };
  $("#syncClear").onclick = function () { ui.files = []; ui.why = ""; paintFiles(); };
  // Выделили в окне проекта — предлагаем взять это
  async function pollFiles() {
    if (!ui.sync || ui.quiet) return;
    try {
      var f = (await core.picked()).filter(function (x) { return media(x.path); });
      show("#syncSel", f.length > 1); $("#syncSel").textContent = "Добавить выделенное в проекте: " + f.length;
      $("#syncSel").onclick = function () { add(f); };
    } catch (e) { log(e.message); }
  }
  $("#syncX").onclick = function () { ui.sync = false; ui.files = []; show("#sync", false); paintHero(); };
  function paintSynced(r) {
    var box = $("#synced"), bad = r.notes || [];
    show("#synced", true);
    box.innerHTML = "<div class='line'><b class='ok'>✓ Файлы синхронизированы</b><button class='x'>✕</button></div><div class='hint' style='margin-top:4px'>Секвенция «" + esc(r.name) + "» открыта на таймлайне: " +
      many(r.cams.length, "камера", "камеры", "камер") + ", " + many(r.mics.length, "рекордер", "рекордера", "рекордеров") + ".</div>" + bad.map(function (n) { return "<div class='note'>" + esc(n) + "</div>"; }).join("");
    box.querySelector("button").onclick = function () { show("#synced", false); };
  }
  $("#syncGo").onclick = async function () {
    calm(); ui.quiet = true; show("#bar", true); show("#sync", false); work(true);
    var ok = false;
    try {
      await hostReady;
      var r = await core.sync(ui.files.map(function (f) { return f.path; }), "Съёмка — синхрон", say);
      (r.notes || []).forEach(function (n) { log("⚠ " + n); });
      log("✓ Собрана «" + r.name + "»: камер " + r.cams.length + ", рекордеров " + r.mics.length);
      ui.active = { id: r.id, name: r.name }; ui.sync = false; ui.files = []; show("#sync", false); st.view = null; ok = true;
      paintSynced(r);
    } catch (e) { show("#sync", true); oops(e, "Синхронизация"); }
    ui.quiet = false; work(false); paintHero();
    if (ok) read();
  };

  // ---------------------------------------------------------------- низ: проверка, журнал, обновления
  $("#logBtn").onclick = function () { $("#logBox").classList.toggle("hide"); $("#log").scrollTop = 1e9; };
  function copy(t) { var a = document.createElement("textarea"); a.value = t; document.body.appendChild(a); a.select(); document.execCommand("copy"); a.remove(); }
  $("#logCopy").onclick = function () {
    copy("uBur " + (st.hello ? st.hello.version + " · Python " + st.hello.python + " · " + st.hello.system : "") + (ui.ppro ? " · Premiere " + ui.ppro : "") + "\n" + lines.join("\n"));
    this.textContent = "Скопировано"; var b = this; setTimeout(function () { b.textContent = "Скопировать"; }, 1500);
  };
  $("#chkBtn").onclick = async function () {
    var box = $("#chk"), b = this;
    b.disabled = true; show("#chk", true); box.className = "hint"; box.style.marginTop = "9px"; box.textContent = "Проверяю…";
    try {
      var link = await core.host("about").then(function (a) { return { name: "Premiere", ok: true, must: true, text: (a.version || "") + " — отвечает" }; },
        function (e) { return { name: "Premiere", ok: false, must: true, text: e.message }; });
      var r = await core.check(function (m) { box.textContent = m + "…"; });
      r.rows.unshift(link);
      box.className = "chk";
      box.innerHTML = r.rows.map(function (x) { return "<span class='" + (x.ok ? "ok" : x.must ? "err" : "warn") + "'>" + (x.ok ? "✓" : x.must ? "✕" : "!") + "</span><span>" + esc(x.name) + "</span><span>" + esc(x.text) + "</span>"; }).join("");
      r.rows.forEach(function (x) { log((x.ok ? "✓ " : "✕ ") + x.name + ": " + x.text); });
    } catch (e) { box.textContent = e.message; box.className = "err"; }
    b.disabled = false;
  };

  function showUpdate(info) {
    show("#updBox", true); $("#updVer").textContent = info.latest; $("#updNotes").textContent = info.manifest.notes || "";
    $("#updGo").onclick = async function () {
      var b = this; b.disabled = true; b.textContent = "Обновляю…"; ui.quiet = true;
      try { if (engine) engine.stop(); await upd.apply(info); b.textContent = "Готово"; setTimeout(function () { window.location.reload(); }, 900); }
      catch (e) { oops(e, "Обновление"); b.disabled = false; b.textContent = "Обновить"; ui.quiet = false; }
    };
  }
  async function checkUpdate(loud) {
    if (!upd) return;
    if (loud) $("#updState").textContent = "· проверяю…";
    try {
      var i = await upd.check();
      store("ubur_upd_last", Date.now());
      $("#updState").textContent = i.available ? "· есть " + i.latest : loud ? "· последняя версия" : "";
      if (i.available) { showUpdate(i); if (loud) window.scrollTo(0, 0); }
    } catch (e) { $("#updState").textContent = loud ? "· нет связи" : ""; if (loud) log("Обновления: " + e.message); }
  }
  if (mock) upd = mock.updater;
  else upd = window.ViroUpdater.makeUpdater({ req: req, toolDir: conf.toolDir, extDir: ext, python: conf.python, log: log });
  $("#ver").textContent = upd.localVersion();
  $("#updCheck").onclick = function () { checkUpdate(true); };
  var auto = load("ubur_upd_auto", load("viro_upd_auto", 1) !== 0);
  $("#updAuto").checked = auto;
  $("#updAuto").onchange = function () { store("ubur_upd_auto", this.checked); };
  if (auto && Date.now() - load("ubur_upd_last", 0) > 6 * 3600e3) setTimeout(checkUpdate, 2500);

  // ---------------------------------------------------------------- какая секвенция открыта
  var asking = false;
  async function poll() {
    if (ui.quiet || document.hidden || asking) return;      // Premiere занят диалогом или рендером — не копим вопросы
    var a;
    asking = true;
    try { a = await core.active(); } catch (e) { $("#seq").textContent = "нет связи"; asking = false; return; }
    asking = false;
    if (ui.quiet) return;
    if (ui.sync) return pollFiles();
    var was = ui.active;
    ui.active = a.id ? a : null;
    if (ui.phase === "boot" || ui.phase === "idle" || !st.view) {
      if (ui.phase === "boot" || !was !== !ui.active || (was && a.id !== was.id) || (was && was.name !== a.name)) { ui.phase = "idle"; paintHero(); }
      return;
    }
    $("#seq").textContent = a.name || "нет секвенции";
    var mine = a.id === st.info.id, res = st.result && a.id === st.result.id, moved = mine && a.end !== st.info.end;
    show("#other", !!a.id && ((!mine && !res) || moved));
    $("#otherTxt").textContent = moved ? "Секвенция изменилась" : "Открыта «" + a.name + "»";
    $("#otherGo").textContent = moved ? "Перечитать" : "Разобрать её";
  }
  async function boot() {
    await hostReady;
    if (!mock) core.host("about").then(function (r) { ui.ppro = r.version; }, function (e) { log(e.message); });
    core.hello().then(function (h) {
      if (h.ffmpeg) oops(new Error(h.ffmpeg));
      $("#ver").textContent = h.version;
    }, function (e) { oops(e, "Движок"); });
    await poll();
    setInterval(poll, 1500);
    if (!mock) core.unfinished().then(function (r) {
      flush();
      if (!r) return;
      ui.phase = "idle"; log("✓ «" + r.name + "» готова. Premiere перезагрузил панель, пока менялся проект"); paintDone();
    }, function (e) { log(e.message); });
    if (mock && mock.play) mock.play({ read: read, cut: cut, ui: ui, $: $ });
  }
  boot();
})();
