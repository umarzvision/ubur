/* Экран панели целиком: настоящие index.html и app.js в jsdom, настоящий движок, игрушечный Premiere.
   npm i jsdom && node tests/test_screen.js   (библиотеки в другом месте — NODE_MODULES=…) */
"use strict";
const fs = require("fs"), os = require("os"), path = require("path"), assert = require("assert"), cp = require("child_process");
let JSDOM;
try { JSDOM = require(path.join(process.env.NODE_MODULES || "", "jsdom")).JSDOM; } catch (e) { console.log("jsdom не установлен — пропускаю проверку экрана"); process.exit(0); }
const { make, Item, Clip, Track, TPS } = require("./fake_premiere.js");
const ROOT = path.join(__dirname, ".."), EXT = path.join(ROOT, "src/premiere_panel/com.asiaplus.viro"), PY = process.env.PYTHON || "python3";
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "ubur-screen-")), dir = path.join(tmp, "Съёмка");
process.env.UBUR_CACHE = path.join(tmp, "cache");

async function open(o, conf, ms) {
  const ext = path.join(tmp, "ext" + Math.random().toString(36).slice(2)), w = make(Object.assign({ file: path.join(tmp, "Проект.prproj") }, o));
  cp.execSync(`cp -r "${EXT}" "${ext}"`);
  fs.writeFileSync(path.join(ext, "config.json"), "﻿" + JSON.stringify(Object.assign({ toolDir: path.join(ROOT, "src"), python: PY }, conf)));
  let draws = 0;
  const errors = [], dom = new JSDOM(fs.readFileSync(path.join(ext, "index.html"), "utf8"), { url: "file://" + ext + "/index.html", runScripts: "dangerously", resources: "usable", pretendToBeVisual: true,
    beforeParse(win) {
      const g = new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => { if (k === "fill") draws++; }), set: (t, k, v) => { t[k] = v; return true; } });
      win.HTMLCanvasElement.prototype.getContext = () => g;
      win.HTMLElement.prototype.__defineGetter__("clientWidth", function () { return this.closest(".hide") ? 0 : 320; });
      const mem = { ubur_upd_last: String(Date.now()) };            // в сеть за обновлениями тесты не ходят
      Object.defineProperty(win, "localStorage", { value: { getItem: k => (k in mem ? mem[k] : null), setItem: (k, v) => { mem[k] = String(v); } } });
      win.scrollTo = () => {};
      win.__adobe_cep__ = { getSystemPath: () => "file://" + encodeURI(ext), evalScript: (code, cb) => { w.evalES(code).then(r => cb && cb(r)); } };
      win.cep_node = { require };
      win.process = process;
      win.addEventListener("error", e => errors.push(e.message + " " + (e.error && e.error.stack || "").split("\n")[1]));
      win.addEventListener("unhandledrejection", e => errors.push("обещание: " + e.reason));
    } });
  const $ = s => dom.window.document.querySelector(s), text = s => ($(s) ? $(s).textContent.replace(/\s+/g, " ").trim() : "");
  const until = async (f, what, ms) => { const t = Date.now(); while (!f()) { if (Date.now() - t > (ms || 30000)) throw new Error("не дождался: " + what + " | " + text("#err") + " | " + text("#log")); await new Promise(r => setTimeout(r, 25)); } };
  const vis = s => $(s) && !$(s).closest(".hide");
  await until(() => $("#ver").textContent !== "—", "запуск", ms);
  return { w, dom, $, text, until, vis, errors, draws: () => draws, close: () => dom.window.close(), pick: (sel, v) => { const e = typeof sel === "string" ? $(sel) : sel; e.value = v; e.dispatchEvent(new dom.window.Event("change", { bubbles: true })); },
    click: s => (typeof s === "string" ? $(s) : s).click() };
}

const tests = {
  async "полный путь: разобрать, поправить, смонтировать, отменить"() {
    const p = await open(), seq = p.w.open(path.join(dir, "seq.xml"));
    await p.until(() => /Подкаст 1/.test(p.text("#hero")), "имя секвенции");
    assert(p.vis("#go") && /Разобрать/.test(p.text("#goTxt")) && !p.vis("#work"));
    p.click("#go");
    await p.until(() => p.vis("#prog") || p.vis("#work"), "ход работы");
    await p.until(() => p.vis("#work") && p.vis("#go"), "разбор");
    assert(p.draws() > 5, "лента нарисована сразу, а не после первого ползунка");
    assert.match(p.text("#planNote"), /^\d+ склее?к[аи]? · план \d/);
    assert.deepStrictEqual([...p.$("#cams").querySelectorAll("select")].map(s => s.value), ["S1", "wide", "S2"]);
    assert.strictEqual(p.$("#people input").value, "Фируз");
    assert(/проверьте/.test(p.text("#whoNote")) || /лица не/.test(p.text("#whoNote")), p.text("#whoNote"));
    const before = p.text("#planNote");
    p.click('#style [data-v="reels"]');
    await p.until(() => p.text("#planNote") !== before, "рилс — другой план");
    p.pick(p.$("#cams").querySelectorAll("select")[1], "ignore");
    await p.until(() => !/общий/.test(p.text("#legend")), "общий план убран");
    p.click("#go");
    await p.until(() => p.vis("#done"), "монтаж");
    assert.match(p.text("#done"), /Подкаст 1 — uBur/);
    assert.strictEqual(p.w.app.project.seqs.length, 2);
    const li = p.$("#done .spots li");
    if (li) { p.click(li); await p.until(() => p.w.app.project.activeSequence.player > 0, "переход к месту"); }
    p.click("#dUndo");
    await p.until(() => !p.vis("#done"), "отмена");
    assert.deepStrictEqual(p.w.app.project.seqs, [seq]);
    p.click("#chkBtn");
    await p.until(() => /Движок/.test(p.text("#chk")), "проверка системы");
    assert.match(p.text("#chk"), /Premiere26\.0\.0 — отвечает/);
    assert.deepStrictEqual(p.errors, []);
    p.close();
  },

  async "настройки переживают перезапуск, мультикам подписан честно"() {
    const p = await open();
    p.w.open(path.join(dir, "seq.xml"));
    await p.until(() => /Подкаст 1/.test(p.text("#hero")), "имя");
    p.click("#go"); await p.until(() => p.vis("#work") && p.vis("#go"), "разбор");
    p.click('#layout [data-v="multicam"]');
    assert(/закроет его и откроет снова/.test(p.text("#layoutHint")));
    p.click("#go");
    await p.until(() => p.vis("#done") || p.vis("#err"), "мультикам");
    assert(!p.vis("#err"), p.text("#err"));
    assert(!p.w.app.dead && p.w.app.open.length === 1);
    assert(JSON.parse(p.dom.window.localStorage.getItem("ubur_base")).layout === "multicam");
    assert.deepStrictEqual(p.errors, []);
    p.close();
  },

  async "микрофоны: лишний человек, один микрофон на двоих, номера без дыр"() {
    const p = await open();
    p.w.open(path.join(dir, "seq.xml"));
    await p.until(() => /Подкаст 1/.test(p.text("#hero")), "имя");
    p.click("#go"); await p.until(() => p.vis("#work") && p.vis("#go"), "разбор");
    const sel = () => [...p.$("#mics").querySelectorAll("select")];
    p.pick(sel()[0], "0");
    await p.until(() => p.$("#people").children.length === 1, "остался один человек");
    assert.strictEqual(sel()[1].value, "1", "номера без дыр");
    p.pick(sel()[2], "2");
    await p.until(() => p.$("#people").children.length === 2, "двое на одном микрофоне");
    assert.deepStrictEqual(p.errors, []);
    p.close();
  },

  async "секвенцию изменили: перечитать и не потерять правки"() {
    const p = await open(), seq = p.w.open(path.join(dir, "seq.xml"));
    await p.until(() => /Подкаст 1/.test(p.text("#hero")), "имя");
    p.click("#go"); await p.until(() => p.vis("#work") && p.vis("#go"), "разбор");
    const inp = p.$("#people").querySelectorAll("input")[1]; p.pick(inp, "Далер");
    await p.until(() => /Далер/.test(p.text("#legend")), "имя в подписи");
    p.pick(p.$("#cams").querySelectorAll("select")[0], "ignore");
    p.pick(p.$("#cams").querySelectorAll("select")[1], "ignore");
    await p.until(() => p.vis("#warns .note"), "предупреждение: нет камеры");
    assert.match(p.text("#warns"), /Фируз: нет ни одной камеры/);
    seq.v.forEach(t => t.row.forEach(c => { c.b -= TPS; })); seq.a.forEach(t => t.row.forEach(c => { c.b -= TPS; }));
    await p.until(() => p.vis("#other") && /изменилась/.test(p.text("#otherTxt")), "заметил изменение");
    p.click("#otherGo");
    await p.until(() => p.vis("#work") && p.vis("#go") && !p.vis("#other"), "перечитал");
    assert.strictEqual(p.$("#people").querySelectorAll("input")[1].value, "Далер");
    assert.strictEqual(p.$("#cams").querySelectorAll("select")[0].value, "ignore");
    assert.deepStrictEqual(p.errors, []);
    p.close();
  },

  async "нет секвенции → сборка из выделенных файлов → сразу разбор"() {
    const files = ["C0001.MP4", "A7_0003.MP4", "Фируз.wav", "REC 2 & гость.wav"].map(n => new Item(n, path.join(dir, n)));
    const p = await open({ picked: files });
    await p.until(() => /С чего начнём/.test(p.text("#hero")), "пустой проект");
    assert(!p.vis("#bar"));
    p.click("#toSync");
    assert(p.vis("#syncHow") && !p.vis("#syncGo"), "сначала — что делать, а не мёртвая кнопка");
    await p.until(() => p.vis("#syncSel") && /4/.test(p.text("#syncSel")), "выделенное в проекте");
    p.click("#syncSel");
    assert(p.vis("#syncGo") && !p.vis("#syncHow") && /Видео.*2 файла.*Звук.*2 файла/s.test(p.text("#syncList")), p.text("#syncList"));
    // папка целиком: вложенные — да, служебное и черновики — нет
    const d = path.join(tmp, "съёмка"), put = f => { fs.mkdirSync(path.dirname(path.join(d, f)), { recursive: true }); fs.writeFileSync(path.join(d, f), ""); };
    ["кам01/C1.MP4", "кам01/C2.MP4", "кам01/._C1.MP4", "кам01/C1M01.XML", "звук/01/R1.WAV", "звук/01/pluraleyes_drift_corrected/R1-1.wav", "Adobe Premiere Pro Audio Previews/x.wav", "Proxy/C1.MP4"].forEach(put);
    p.click("#syncClear");
    assert(p.vis("#syncHow"));
    p.w.folder = () => d;
    p.click("#syncDir");
    await p.until(() => /3 файла/.test(p.text("#syncN")), "папка через Premiere");
    assert(/кам01.*2 файла.*01.*1 файл/s.test(p.text("#syncList")), p.text("#syncList"));
    // Premiere окно не открыл — открывает панель; папка без съёмки — говорим словами, выбранное не теряем
    p.w.folder = () => { throw new Error("нет окна"); };
    const empty = path.join(tmp, "пусто"); fs.mkdirSync(empty);
    let many = [];
    p.dom.window.cep = { fs: { showOpenDialogEx: (m, dir) => ({ err: 0, data: dir ? ["file://" + encodeURI(empty)] : many }) } };
    p.click("#syncDir");
    await p.until(() => /нет ни видео, ни звука/.test(p.text("#syncList")), "пустая папка");
    assert.match(p.text("#syncN"), /3 файла/);
    // файлы частями: второе видео, потом звук — всё складывается, повторы не двоятся
    p.click("#syncClear");
    for (const [f, n] of [["кам01/C1.MP4", 1], ["кам01/C2.MP4", 2], ["звук/01/R1.WAV", 3], ["звук/01/R1.WAV", 3]]) {
      many = [path.join(d, f)]; p.click("#syncPick");
      await p.until(() => new RegExp(n + " файл").test(p.text("#syncN")), f);
    }
    assert(/Видео.*2 файла.*Звук.*1 файл/s.test(p.text("#syncList")));
    p.$("#syncList button").click();
    assert(!p.vis("#syncGo") && /хотя бы два/.test(p.text("#syncList")));
    p.click("#syncClear");
    await p.until(() => p.vis("#syncSel"), "выделенное"); p.click("#syncSel");
    p.click("#syncGo");
    await p.until(() => p.vis("#work") && p.vis("#go"), "синхронизация и разбор", 60000);
    assert.match(p.text("#seq"), /синхрон/);
    assert.match(p.text("#synced"), /синхронизированы.*2 камеры, 2 рекордера/s);
    assert.deepStrictEqual(p.errors, []);
    p.close();
  },

  async "программа не найдена и секвенция без звука — по-человечески"() {
    let p = await open({}, { toolDir: "/нет такой папки" }, 1200).catch(e => e);
    assert(/не дождался/.test(p.message), "без программы панель не запускается");
    p = await open();
    const s = p.w.open(path.join(dir, "seq.xml")); s.xml = path.join(dir, "mute.xml");
    fs.writeFileSync(s.xml, fs.readFileSync(path.join(dir, "seq.xml"), "utf8").replace(/<audio>[\s\S]*<\/audio>/, "<audio></audio>"));
    await p.until(() => /Подкаст 1/.test(p.text("#hero")), "имя");
    p.click("#go"); await p.until(() => p.vis("#err"), "ошибка");
    assert.match(p.text("#err"), /нет доступного звука/);
    assert(p.vis("#go") && /Разобрать/.test(p.text("#goTxt")), "можно попробовать снова");
    p.close();
  }
};

(async () => {
  cp.execFileSync(PY, [path.join(__dirname, "make_media.py"), dir], { stdio: ["ignore", "ignore", "inherit"] });
  let bad = 0;
  for (const n in tests) {
    if (process.argv[2] && n.indexOf(process.argv[2]) < 0) continue;
    const t = Date.now();
    try { await tests[n](); console.log("✓ " + n + "  " + ((Date.now() - t) / 1000).toFixed(1) + " с"); }
    catch (e) { bad++; console.log("✗ " + n + "\n  " + (e.stack || e).toString().split("\n").slice(0, 8).join("\n  ")); }
  }
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(bad ? "\nОшибок: " + bad : "\nВсё хорошо");
  process.exit(bad ? 1 : 0);
})();
