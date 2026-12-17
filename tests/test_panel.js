/* Панель, движок и игрушечный Premiere вместе: node tests/test_panel.js  (python можно задать: PYTHON=…) */
"use strict";
const fs = require("fs"), os = require("os"), path = require("path"), assert = require("assert"), cp = require("child_process");
const { make, Item, Clip, Track, Seq, TPS } = require("./fake_premiere.js");
const ROOT = path.join(__dirname, ".."), EXT = path.join(ROOT, "src/premiere_panel/com.asiaplus.viro"), PY = process.env.PYTHON || "python3";
const { makeEngine } = require(path.join(EXT, "js/engine.js")), { makeCore } = require(path.join(EXT, "js/core.js"));

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "ubur-test-")), dir = path.join(tmp, "Съёмка & тест");
process.env.UBUR_CACHE = path.join(tmp, "cache");
const FR = TPS / 25, cams = { V1: "S1", V2: "wide", V3: "S2" };
let logs = [];

function setup(o, xml) {
  const pr = path.join(tmp, "Проект " + Math.random().toString(36).slice(2, 7) + ".prproj");
  const w = make(Object.assign({ file: pr }, o)), seq = w.open(xml || path.join(dir, "seq.xml"));
  w.app.project.save();
  const engine = makeEngine({ req: require, toolDir: path.join(ROOT, "src"), python: PY, log: m => logs.push(m) });
  const core = makeCore({ evalES: w.evalES, engine, req: require, log: m => logs.push(m) });
  return Object.assign(w, { engine, core, seq, pr });
}
// Какая камера видна в каждом кадре: верхняя включённая
function seen(s, n) { const r = []; for (let f = 0; f < n; f++) { const t = (f + 0.5) * FR; let c = -1; s.v.forEach((tr, i) => { if (tr.row.some(x => !x.disabled && x.a <= t && t < x.b)) c = i; }); r.push(c); } return r; }
function planned(view, n) { const r = []; let k = 0; for (let f = 0; f < n; f++) { const t = (f + 0.5) / 25; while (view.shots[k][1] <= t) k++; r.push(view.shots[k][2] - 1); } return r; }
const print = s => JSON.stringify(s.v.concat(s.a).map(t => t.row.map(c => [c.a, c.b, c.i, c.disabled, c.mc, c.angle])));
const find = (w, id) => w.app.project.seqs.find(s => s.sequenceID === id);

const tests = {
  async "скрипт для Premiere — чистый ES3"() {
    const s = fs.readFileSync(path.join(EXT, "jsx/host.jsx"), "utf8");
    let acorn = null;
    try { acorn = require(path.join(process.env.NODE_MODULES || "", "acorn")); } catch (e) {}
    if (acorn) acorn.parse(s, { ecmaVersion: 3 }); else console.log("    (acorn не установлен — только грубая проверка)");
    const code = s.replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*|"(?:\\.|[^"\\])*"/g, "");
    assert(!/\.(forEach|map|filter|reduce|some|every|trim|includes|startsWith)\s*\(|=>|\blet\b|\bconst\b|JSON\./.test(code), "в ExtendScript этого нет");
    assert(!/\bindexOf\(/.test(code));
  },

  async "разбор: люди, камеры, план"() {
    const w = setup(), steps = new Set();
    await w.core.read({ style: "normal" }, (m, p, s) => steps.add(s));
    const st = w.core.st;
    assert.deepStrictEqual(Object.assign({}, st.cfg.mics), { A1: 1, A2: 2 });
    assert.strictEqual(st.view.lanes.length, 2);
    assert.strictEqual(st.cfg.names[0], "Фируз");
    assert.deepStrictEqual(Object.assign({}, st.cfg.cams), cams, "без лиц в кадре — привычный порядок: человек, общий, человек");
    assert(Object.keys(st.thumbs).length === 3 && st.thumbs.V1.startsWith("data:image/jpeg;base64,"));
    assert([1, 2, 3, 4].every(s => steps.has(s)), "шаги разбора");
    const who = JSON.parse(fs.readFileSync(path.join(dir, "who.json"))), p = planned(st.view, 1450);
    let ok = 0, n = 0;
    for (let f = 100; f < 1400; f++) if (who[f * 2] >= 0) { n++; if (p[f] === who[f * 2] * 2 || p[f] === 1) ok++; }
    assert(ok / n > 0.9, "в кадре тот, кто говорит: " + (100 * ok / n).toFixed(1) + " %");
    w.engine.stop();
  },

  async "слоями и одной дорожкой через XML: таймлайн совпал с планом, исходная цела"() {
    const w = setup(), was = print(w.seq);
    await w.core.read({}, null);
    const n = Number(w.seq.end) / FR, want = planned(w.core.st.view, n);
    for (const layout of ["layers", "single"]) {
      const r = await w.core.cut(w.core.st.cfg, layout), s = find(w, r.id);
      assert.strictEqual(r.how, "xml");
      assert(/^Подкаст 1 — uBur( 2)?$/.test(s.name), s.name);
      const got = seen(s, n);
      if (layout === "layers") assert.deepStrictEqual(got, want);
      else assert(got.every(c => c === 0) && s.v.length === 1, "всё на V1");
      // картинка и звук не разошлись: время исходника = время таймлайна + точка входа
      s.v.forEach(t => t.row.forEach(c => assert(Math.abs(c.i - c.a - 0.4 * TPS) <= TPS / 1000, "сдвиг " + (c.i - c.a) / TPS)));
      assert.strictEqual(w.app.project.activeSequence, s);
    }
    assert.strictEqual(print(w.seq), was);
    await w.core.undo();
    assert.strictEqual(w.app.project.seqs.length, 2);
    w.engine.stop();
  },

  async "есть эффекты и титры: режу прямо в Premiere, результат тот же"() {
    const w = setup();
    w.seq.v[0].row[0].fx = 1;
    const t = new Track("Титры"); t.row.push(new Clip({ name: "Имя", graphic: true, a: 100 * FR, b: 200 * FR })); w.seq.v.push(t);
    const was = print(w.seq);
    await w.core.read({}, null);
    const n = Number(w.seq.end) / FR, want = planned(w.core.st.view, n), says = [];
    const r = await w.core.cut(w.core.st.cfg, "layers", (m, p) => says.push(p)), s = find(w, r.id);
    assert.strictEqual(r.how, "native");
    assert.strictEqual(s.v.length, 4);
    assert.strictEqual(s.v[3].row.length, 1, "титр остался целым");
    assert(s.v[0].row.every(c => c.fx === 1), "эффект на каждом куске");
    s.v.pop();
    assert.deepStrictEqual(seen(s, n), want);
    assert.strictEqual(print(w.seq), was);
    assert(says.every((p, i) => !i || p >= says[i - 1] - 1e-9), "шкала не едет назад");
    w.engine.stop();
  },

  async "Premiere молча не режет — собираю через XML; пропускает отдельные резы — повторяю"() {
    let w = setup({ razor: "none" });
    w.seq.v[0].row[0].fx = 1;
    await w.core.read({}, null);
    let r = await w.core.cut(w.core.st.cfg, "layers");
    assert.strictEqual(r.how, "xml");
    assert(r.notes.length === 1 && /эффекты/.test(r.notes[0]));
    assert.strictEqual(w.app.project.seqs.length, 2, "неудачная копия убрана");
    w.engine.stop();
    w = setup({ razor: "picky" });
    w.seq.v[0].row[0].fx = 1;
    await w.core.read({ style: "reels" }, null);
    const n = Number(w.seq.end) / FR, want = planned(w.core.st.view, n);
    r = await w.core.cut(w.core.st.cfg, "layers");
    assert.strictEqual(r.notes.length, 0);
    assert.deepStrictEqual(seen(find(w, r.id), n), want);
    w.engine.stop();
  },

  async "мультикам из слоёв: ракурсы вписаны в файл проекта, копия проекта рядом"() {
    const w = setup(), was = print(w.seq);
    await w.core.read({}, null);
    const n = Number(w.seq.end) / FR, want = planned(w.core.st.view, n), r = await w.core.cut(w.core.st.cfg, "multicam"), s = find(w, r.id);
    assert(!w.app.dead, "проект ни на миг не закрыт совсем: иначе Premiere выгрузит панель");
    assert(w.app.open.length === 1 && w.app.project.path === w.pr, "открыт прежний файл, и только он");
    assert(!fs.readdirSync(tmp).some(f => /временный/.test(f)), "временный файл убран");
    assert(!fs.existsSync(path.join(process.env.UBUR_CACHE, "work/pending.json")));
    assert.strictEqual(w.app.project.activeSequence, s);
    assert(s.v[0].row.every(c => c.mc), "мультикам включён на каждом куске");
    const got = []; let k = 0; const row = s.v[0].row.sort((a, b) => a.a - b.a);
    for (let f = 0; f < n; f++) { while (row[k].b <= (f + 0.5) * FR) k++; got.push(row[k].angle); }
    assert.deepStrictEqual(got, want);
    assert(fs.existsSync(r.backup) && r.backup.startsWith(tmp));
    assert.strictEqual(print(w.seq), was);
    w.engine.stop();
  },

  async "на исходной стоят отметки входа и выхода — в мультикам ложится вся запись, отметки возвращаются"() {
    for (const where of ["клип", "секвенция"]) {
      const w = setup();
      if (where === "клип") w.seq.projectItem.marks = [5, 9]; else w.seq.seqMarks = [5, 9];
      await w.core.read({}, null);
      const r = await w.core.cut(w.core.st.cfg, "multicam"), s = find(w, r.id), row = s.v[0].row;
      assert(Math.max(...row.map(c => c.b)) - Math.min(...row.map(c => c.a)) > 0.97 * Number(w.seq.end), where + ": вложена не вся запись");
      assert.strictEqual(row.length, r.stats.cuts + 1, where);
      assert.deepStrictEqual(where === "секвенция" ? w.seq.seqMarks : w.seq.projectItem.marks, [5, 9], "отметки вернулись");
      w.engine.stop();
    }
  },

  async "под мультикамом остаются все дорожки звука; Premiere кладёт звук не туда — вторая попытка, не даёт вовсе — говорю"() {
    const sound = s => JSON.stringify(s.a.map(t => t.row.map(c => [c.name, c.a, c.b, c.i])));
    for (const over of ["ok", "wrong", "none", "отметки"]) {
      const w = setup({ over });
      if (over === "отметки") w.seq.seqMarks = [5, 9];
      await w.core.read({}, null);
      assert(w.seq.a.length > 1);
      const was = print(w.seq), r = await w.core.cut(w.core.st.cfg, "multicam"), s = find(w, r.id);
      assert.strictEqual(r.how, "multicam", over);
      if (over === "none") { assert(s.a.length === 1 && /сведён в одну/.test(r.notes[0]), JSON.stringify(r.notes)); }
      else { assert.strictEqual(sound(s), sound(w.seq), over); assert(s.v.length === 1 && !r.notes.length, JSON.stringify(r.notes)); assert(s.v[0].row.length === r.stats.cuts + 1 && s.v[0].row[0].a === 0); }
      assert.strictEqual(print(w.seq), was);
      assert.strictEqual(w.app.project.seqs.length, 2, "неудачные попытки убраны");
      if (over === "отметки") assert.deepStrictEqual(w.seq.seqMarks, [5, 9]);
      w.engine.stop();
    }
  },

  async "вложили сами: целое вложение раскладывается с дорожками звука, порезанное — со словами, где их искать"() {
    for (const whole of [true, false]) {
      const w = setup(), pr = w.app.project, src = w.seq, e = new Seq(pr, "Монтаж", FR), v = new Track("V1"), a = new Track("A1"), end = Number(src.end);
      const put = (x, y) => [v, a].forEach(t => t.row.push(new Clip({ name: src.name, projectItem: src.projectItem, a: x, b: y, i: x, mc: t === v })));
      if (whole) put(0, end); else { put(0, 500 * FR); put(500 * FR, end); }
      e.v = [v]; e.a = [a]; pr.seqs.push(e); pr.activeSequence = e; pr.save();
      await w.core.read({}, null);
      const want = planned(w.core.st.view, 1450), r = await w.core.cut(w.core.st.cfg, "multicam"), s = find(w, r.id);
      assert(/^Монтаж — uBur/.test(s.name), s.name);
      assert.strictEqual(s.a.length, whole ? src.a.length : 1);
      if (whole) assert(!r.notes.length, JSON.stringify(r.notes)); else assert(/уже порезан/.test(r.notes[0]), JSON.stringify(r.notes));
      const row = s.v[0].row; let bad = 0;
      for (let f = 0; f < 1450; f++) if (row.find(c => c.a <= (f + 0.5) * FR && (f + 0.5) * FR < c.b).angle !== want[f]) bad++;
      assert(bad <= 15, "ракурсы: " + bad);
      assert(v.row.length === (whole ? 1 : 2) && a.row.length === v.row.length, "исходный монтаж не тронут");
      w.engine.stop();
    }
  },

  async "готовый мультикам с вырезанными местами: ракурсы по времени исходной"() {
    const w = setup(), pr = w.app.project, e = new Seq(pr, "Монтаж", FR), t = new Track("V1"), src = w.seq;
    const part = (a, b, i) => t.row.push(new Clip({ name: src.name, projectItem: src.projectItem, a: a * FR, b: b * FR, i: i * FR, mc: true }));
    part(0, 400, 50); part(400, 700, 600); part(750, 1000, 1000);                    // вырезаны куски и оставлена дыра
    e.v = [t]; e.a = [new Track("A1")]; pr.seqs.push(e); pr.activeSequence = e; pr.save();
    await w.core.read({}, null);
    assert.strictEqual(w.core.st.info.multicam.parts.length, 3);
    const v0 = w.core.st.view;
    assert.deepStrictEqual(v0.used, [[2, 18], [24, 36], [40, 50]].map(x => x.slice()), JSON.stringify(v0.used));
    assert(Math.abs(v0.stats.duration - 38) < 0.1 && v0.stats.cuts < v0.shots.length - 1, "счёт — только по тому, что на таймлайне");
    const want = planned(w.core.st.view, 1475), r = await w.core.cut(w.core.st.cfg, "multicam"), s = find(w, r.id), row = s.v[0].row;
    let bad = 0, all = 0;
    [[0, 400, 50], [400, 700, 600], [750, 1000, 1000]].forEach(([a, b, i]) => { for (let f = a; f < b; f++) { const c = row.find(c => c.a <= (f + 0.5) * FR && (f + 0.5) * FR < c.b); all++; if (!c || c.angle !== want[f - a + i]) bad++; } });
    assert(bad <= 3 * 15, "кроме коротких обрезков по краям, всё по плану: " + bad + " из " + all);
    assert(row.every(c => c.b - c.a >= 0.59 * TPS), "нет обрезков короче 0.6 с");
    assert(t.row.length === 3 && t.row.every(c => c.angle === 0), "исходный монтаж не тронут");
    w.engine.stop();
  },

  async "мультикам не включается — понятная ошибка, проект не закрывался"() {
    const w = setup({ noMulticam: true });
    await w.core.read({}, null);
    const r = await w.core.cut(w.core.st.cfg, "multicam");
    assert(/Multi-Camera/.test(r.notes[0]) && r.layout === "layers" && find(w, r.id), JSON.stringify(r.notes));
    assert(!w.app.reopened && w.app.project.seqs.length === 2, "исходная и монтаж слоями, недоделки нет");
    w.engine.stop();
  },

  async "файл проекта испорчен посреди работы — открытый проект не тронут, лишнего не остаётся"() {
    const w = setup();
    await w.core.read({}, null);
    const real = w.engine.call;
    w.engine.call = (c, a, s) => (c === "patch" ? real("patch", Object.assign({}, a, { seq: "нет такой" }), s) : real(c, a, s));
    const r = await w.core.cut(w.core.st.cfg, "multicam");
    assert(/секвенции/.test(r.notes[0]) && r.layout === "layers" && find(w, r.id), JSON.stringify(r.notes));
    assert(!w.app.reopened && w.app.project.path === w.pr);
    assert.strictEqual(w.app.project.seqs.length, 2);
    w.engine.stop();
  },

  async "мультикам не получился — тот же монтаж собирается слоями"() {
    const w = setup(), call = w.engine.call;
    await w.core.read({}, null);
    w.engine.call = function (c) { return c === "patch" ? Promise.reject(new Error("Незнакомое устройство файла проекта")) : call.apply(w.engine, arguments); };
    const r = await w.core.cut(w.core.st.cfg, "multicam");
    assert(find(w, r.id) && r.stats.cuts > 3 && /слоями.*Незнакомое/.test(r.notes[0]), JSON.stringify(r.notes));
    assert.strictEqual(w.app.project.seqs.length, 2, "недоделка убрана");
    assert(!w.app.dead);
    w.engine.stop();
  },

  async "новый файл не открылся или не записался — проект или готовый монтаж остаётся открытым"() {
    let w = setup({ noOpen: p => /временный/.test(p) });
    await w.core.read({}, null);
    const r = await w.core.cut(w.core.st.cfg, "multicam");
    assert(/не тронут/.test(r.notes[0]) && r.layout === "layers" && find(w, r.id), JSON.stringify(r.notes));
    assert(!w.app.dead && w.app.project.path === w.pr && w.app.project.seqs.length === 2);
    w.engine.stop();
    w = setup({ noCopy: true });
    await w.core.read({}, null);
    await assert.rejects(w.core.cut(w.core.st.cfg, "multicam"), /отдельный проект/);
    assert(!w.app.dead && /временный/.test(w.app.project.path) && w.app.project.seqs.length === 2, "готовый монтаж не выброшен");
    w.engine.stop();
  },

  async "Premiere перезагрузил панель посреди мультикама — новая панель находит готовый монтаж"() {
    const w = setup(), real = w.evalES;
    await w.core.read({}, null);
    let sent; const gone = new Promise(r => (sent = r));
    w.lose = true;
    const core = makeCore({ evalES: c => { const p = real(c); if (/^ubur\("swap"/.test(c)) { p.then(sent); return new Promise(() => {}); } return p; }, engine: w.engine, req: require });
    Object.assign(core.st, w.core.st);
    core.cut(w.core.st.cfg, "multicam");
    await gone;
    w.engine.stop();
    const engine = makeEngine({ req: require, toolDir: path.join(ROOT, "src"), python: PY }), fresh = makeCore({ evalES: real, engine, req: require });
    const r = await fresh.unfinished();
    assert(r && r.restored && find(w, r.id) && r.stats.cuts > 3);
    assert.strictEqual(await fresh.unfinished(), null);
    await fresh.undo();
    assert(!find(w, r.id));
    engine.stop();
  },

  async "остановка посреди разрезания убирает копию"() {
    const w = setup(); w.seq.v[0].row[0].fx = 1;
    await w.core.read({ style: "reels" }, null);
    await assert.rejects(w.core.cut(w.core.st.cfg, "layers", m => { if (/Режу/.test(m)) w.core.stop(); }), e => e.cancelled === true);
    assert.strictEqual(w.app.project.seqs.length, 1);
    assert.strictEqual(w.app.project.activeSequence, w.seq);
    w.engine.stop();
  },

  async "движок упал — поднимается сам и помнит секвенцию"() {
    const w = setup();
    await w.core.read({}, null);
    const cuts = w.core.st.view.stats.cuts;
    const dying = w.engine.call("check");
    process.kill(w.engine.pid(), "SIGKILL");
    await assert.rejects(dying, /остановился/);
    const v = await w.core.plan(w.core.st.cfg);
    assert.strictEqual(v.stats.cuts, cuts);
    w.engine.stop();
  },

  async "настройки секвенции запоминаются"() {
    let w = setup();
    await w.core.read({ style: "normal" }, null);
    const c = w.core.st.cfg; c.names = ["Фируз", "Далер"]; c.cams.V2 = "ignore"; c.style = "lively";
    await w.core.cut(c, "layers");
    const id = w.seq.sequenceID;
    w.engine.stop();
    const v = setup(); v.seq.sequenceID = id; v.app.project.path = w.pr;
    await v.core.read({ style: "calm" }, null);
    assert.strictEqual(v.core.st.recalled, true);
    assert.deepStrictEqual([v.core.st.cfg.style, v.core.st.cfg.cams.V2, v.core.st.cfg.names[1]], ["lively", "ignore", "Далер"]);
    v.engine.stop();
  },

  async "быстрые движки: считается только последнее пожелание"() {
    const w = setup();
    await w.core.read({}, null);
    const real = w.engine.call; let n = 0;
    w.engine.call = (c, a, s) => { if (c === "plan") n++; return real(c, a, s); };
    const cfg = t => Object.assign({}, w.core.st.cfg, { tempo: t }), all = [];
    for (let i = -10; i <= 10; i++) all.push(w.core.plan(cfg(i / 10)));
    await Promise.all(all);
    assert(n <= 3, "запросов: " + n);
    assert.strictEqual(w.core.st.cfg.tempo, 1);
    w.engine.stop();
  },

  async "синхронизация выделенных файлов открывает новую секвенцию"() {
    const w = setup({ picked: ["C0001.MP4", "A7_0003.MP4", "Фируз.wav", "REC 2 & гость.wav"].map(n => new Item(n, path.join(dir, n))) });
    const f = await w.core.picked();
    assert.strictEqual(f.length, 4);
    const r = await w.core.sync(f.map(x => x.path), "Съёмка — синхрон", null), s = find(w, r.id);
    assert.deepStrictEqual([r.cams.length, r.mics.length], [2, 2]);
    assert.strictEqual(s.name, "Съёмка — синхрон");
    s.v.concat(s.a).forEach(t => t.row.forEach(c => assert(Math.abs(c.a - c.i) / TPS < 0.045, "сдвиг " + (c.a - c.i) / TPS)));
    w.engine.stop();
  },

  async "открыт другой проект — не трогаю"() {
    const w = setup();
    await w.core.read({}, null);
    w.app.project.path = "/другой.prproj";
    await assert.rejects(w.core.cut(w.core.st.cfg, "layers"), /другой проект/);
    w.engine.stop();
  }
};

(async () => {
  cp.execFileSync(PY, [path.join(__dirname, "make_media.py"), dir], { stdio: ["ignore", "ignore", "inherit"] });
  let bad = 0;
  const only = process.argv[2];
  for (const name in tests) {
    if (only && name.indexOf(only) < 0) continue;
    const t = Date.now();
    logs = [];
    try { await tests[name](); console.log("✓ " + name + "  " + ((Date.now() - t) / 1000).toFixed(1) + " с"); }
    catch (e) { bad++; console.log("✗ " + name + "\n  " + (e.stack || e).toString().split("\n").slice(0, 6).join("\n  ") + "\n  журнал: " + logs.slice(-6).join(" | ")); }
  }
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(bad ? "\nОшибок: " + bad : "\nВсё хорошо");
  process.exit(bad ? 1 : 0);
})();
