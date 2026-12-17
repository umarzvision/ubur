/* uBur — что и в каком порядке делает панель: Premiere (jsx/host.jsx) ↔ движок (js/engine.js). Без DOM: работает и в тестах. */
(function () {
  "use strict";

  var READY = " — uBur";

  function makeCore(deps) {
    // deps: { evalES(code)->Promise<string>, engine, req, log(msg) }
    var fs = deps.req("fs"), path = deps.req("path"), engine = deps.engine, log = deps.log || function () {};
    var st = { hello: null, info: null, desc: null, xml: "", key: "", cfg: null, found: {}, who: {}, thumbs: {}, view: null, result: null, media: [] };
    var stopped = false, current = null, planning = null, next = null, fallen = false;

    engine.onfall = function () { fallen = true; };

    function host(name, payload) {
      var arg = JSON.stringify(JSON.stringify(payload || {})).replace(/\u2028/g, "\\u2028").replace(/\u2029/g, "\\u2029");
      return deps.evalES('ubur("' + name + '",' + arg + ")").then(function (r) {
        var j;
        try { j = JSON.parse(r); } catch (e) { throw new Error("Premiere не ответил на «" + name + "»: " + String(r).slice(0, 200)); }
        if (!j.ok) { var e2 = new Error(j.error || "Ошибка Premiere"); e2.keep = !!j.keep; throw e2; }
        return j;
      });
    }

    function ask(cmd, args, say) {
      var p = engine.call(cmd, args, say);
      current = p;
      return p;
    }
    function check() { if (stopped) { var e = new Error("Остановлено"); e.cancelled = true; throw e; } }
    function stop() { stopped = true; if (current) current.stop(); }
    function stamp() { var d = new Date(); return d.toISOString().replace(/[-:T]/g, "").slice(0, 14) + "_" + Math.floor(Math.random() * 1000); }

    async function hello() {
      if (!st.hello) st.hello = await engine.call("hello");
      return st.hello;
    }

    function ids(d) { return d.cams.concat(d.mics).map(function (x) { return x.id + ":" + x.name; }).join("|"); }

    // ------------------------------------------------------------ разобрать секвенцию
    async function read(base, say) {
      stopped = false;
      say = say || function () {};
      say("Читаю секвенцию", 0.02, 1);
      await hello();
      var info = await host("info"), target = info.multicam ? info.multicam.id : info.id;
      if (info.multicam && info.multicam.missing)
        throw new Error("На таймлайне вложенная секвенция «" + info.multicam.name + "», но Premiere не даёт заглянуть внутрь. Откройте её: правой кнопкой по клипу → Open in Timeline — и разберите оттуда.");
      if (st.info && st.info.id !== info.id) { st.view = null; st.thumbs = {}; }
      var xml = path.join(st.hello.work, "seq_" + stamp() + ".xml"), was = st.info && st.info.id === info.id && st.cfg ? { cfg: st.cfg, desc: st.desc } : null;
      await host("xml", { id: target, path: xml });
      check();
      var key = (info.project || "") + "|" + target;
      var desc = await ask("open", { xml: xml, key: key, media_dirs: st.media, parts: info.multicam ? info.multicam.parts : null, zero: info.multicam ? info.multicam.zero : "0" });
      if (was && ids(was.desc) === ids(desc)) desc.saved = was.cfg;             // перечитываем ту же секвенцию — правки человека остаются
      st.info = info; st.xml = xml; st.key = key; st.desc = desc; st.result = null; st.view = null; fallen = false;
      if (info.multicam) log("Мультикам: «" + info.multicam.name + "», кусков на таймлайне: " + info.multicam.parts.length);
      check();
      say("Слушаю микрофоны", 0.06, 2);
      var pics = engine.call("thumbs").then(function (t) { st.thumbs = t; }, function () { st.thumbs = {}; });
      var r = await ask("prepare", { cfg: desc.saved && desc.saved.mics ? desc.saved : null, base: base || {} }, function (m, p) {
        var cams = /камер/.test(m);
        say(m, cams ? 0.5 + 0.45 * p : 0.06 + 0.44 * p, cams ? 3 : 2);
      });
      check();
      st.cfg = r.cfg; st.found = r.mics || {}; st.who = r.who || {}; st.recalled = !!r.recalled; st.people = r.people;
      if (info.multicam) st.cfg.layout = "multicam";
      say("Строю план", 0.96, 4);
      await pics;
      check();
      st.view = await ask("plan", { cfg: st.cfg });
      return st;
    }

    // Движок упал или его обновили — молча открываем то же самое заново
    async function revive() {
      if (!fallen || !st.xml) return;
      fallen = false;
      await engine.call("open", { xml: st.xml, key: st.key, media_dirs: st.media, parts: st.info.multicam ? st.info.multicam.parts : null, zero: st.info.multicam ? st.info.multicam.zero : "0" });
      await engine.call("prepare", { cfg: st.cfg });
      log("Движок перезапущен");
    }

    // ------------------------------------------------------------ план: считаем только последнее из пожеланий
    function plan(cfg) {
      st.cfg = cfg;
      if (planning) { next = cfg; return planning; }
      planning = (async function () {
        try {
          do {
            next = null;
            await revive();
            var v = await engine.call("plan", { cfg: st.cfg });
            if (!next) st.view = v;
          } while (next);
          return st.view;
        } finally { planning = null; }
      })();
      return planning;
    }

    async function listen(ids, say) { await revive(); var r = await engine.call("listen", { ids: ids }, say); for (var k in r) st.found[k] = r[k]; return r; }
    async function who(cfg, say) { await revive(); var r = await engine.call("who", { cfg: cfg }, say); st.who = r.who; return r.cams; }
    async function look(cfg, say) { await revive(); var p = engine.call("look", { cfg: cfg }, say); look.job = p; return p; }
    async function talk(cfg, say) { await revive(); var p = engine.call("talk", { cfg: cfg }, say); talk.job = p; return p; }
    function drop(f) { if (f.job) f.job.stop(); }

    // ------------------------------------------------------------ смонтировать
    function name() { return String(st.info.name).replace(/ — uBur( \d+)?$/, "") + READY; }

    async function cut(cfg, layout, say) {
      stopped = false;
      say = say || function () {};
      await revive();
      st.cfg = cfg;
      var now = await host("active"), r;
      if (now.project !== st.info.project) throw new Error("Открыт другой проект. Вернитесь в прежний или разберите секвенцию заново.");
      if (layout === "multicam") {
        try { r = await cutMulticam(cfg, say); }
        catch (e) {
          if (stopped || e.keep || st.info.multicam) throw e;      // иначе не оставляем человека с пустыми руками
          log("Мультикам не получился: " + e.message);
          say("Мультикам не получился. Собираю слоями", 0.3);
          layout = "layers";
          r = st.info.effects || st.info.titles ? (cfg.cut_pauses ? await cutXML(cfg, layout, say) : await cutNative(cfg, say)) : await cutXML(cfg, layout, say);
          r.notes.unshift("Мультикам не получился, поэтому собрал тот же монтаж слоями. Причина: " + e.message);
        }
      }
      else if (layout === "layers" && (st.info.effects || st.info.titles) && !cfg.cut_pauses) r = await cutNative(cfg, say);
      else r = await cutXML(cfg, layout, say);
      r.back = st.info.id; r.layout = layout;
      if ((st.info.effects || st.info.titles) && r.how === "xml")
        r.notes.push("В секвенции есть эффекты или титры, а обмен через XML переносит не всё. Чтобы сохранить их, выберите «Мультикам» или «Слоями» без вырезания пауз.");
      st.result = r;
      return r;
    }

    async function cutXML(cfg, layout, say) {
      say("Собираю монтаж", 0.2);
      var r = await ask("write", { cfg: cfg, layout: layout, suffix: READY });
      check();
      say("Открываю в Premiere", 0.6);
      var imp = await host("import", { path: r.path, name: name() });
      try { await host("paint", { id: imp.id }); } catch (e) {}
      return { id: imp.id, name: imp.name, stats: r.stats, checks: r.checks, notes: [], how: "xml" };
    }

    function chunks(a, n) { var r = []; for (var i = 0; i < a.length; i += n) r.push(a.slice(i, i + n)); return r; }

    // Режем порциями. Возвращает, сколько склеек не получилось; -1 — Premiere не режет вовсе
    async function razor(id, track, cuts, step) {
      var miss = 0, parts = chunks(cuts, 20);
      for (var i = 0; i < parts.length; i++) {
        check();
        var r = await host("cut", { id: id, track: track, at: parts[i] });
        if (!r.razor && i === 0 && r.cut === 0) return -1;
        miss += r.miss;
        step(parts[i].length);
      }
      return miss;
    }

    function color(text) { return /^★/.test(text) ? 4 : /^✂/.test(text) ? 1 : 3; }
    async function marks(id, list) {
      if (list && list.length) await host("marks", { id: id, list: list.map(function (m) { return [m[0], m[1], m[2], color(m[2])]; }) });
    }

    async function cutNative(cfg, say) {
      say("Делаю копию секвенции", 0.03);
      var copy = await host("copy", { id: st.info.id, name: name() });
      try {
        var L = await ask("layers", { cfg: cfg });
        var total = L.tracks.reduce(function (n, t) { return n + t.cuts.length; }, 0) || 1, done = 0, miss = 0;
        for (var i = 0; i < L.tracks.length; i++) {
          var t = L.tracks[i], m = await razor(copy.id, t.track, t.cuts, function (n) {
            done += n;
            say("Режу дорожку V" + (t.track + 1) + ": " + done + " из " + total, 0.05 + 0.75 * done / total);
          });
          if (m < 0) {                                              // такое бывает в отдельных версиях Premiere
            await host("remove", { id: copy.id, back: st.info.id });
            log("⚠ Эта версия Premiere не режет дорожки по команде — собираю через XML");
            return cutXML(cfg, "layers", say);
          }
          miss += m;
        }
        for (var k = 0; k < L.tracks.length; k++) {
          check();
          say("Выключаю лишние куски", 0.82 + 0.15 * k / L.tracks.length);
          await host("layer", { id: copy.id, track: L.tracks[k].track, segs: L.tracks[k].segs });
          if (L.tracks[k].zoom.length) await host("zoom", { id: copy.id, track: L.tracks[k].track, at: L.tracks[k].zoom });
        }
        await marks(copy.id, L.markers);
        return { id: copy.id, name: copy.name, stats: L.stats, checks: L.checks, how: "native",
                 notes: miss ? ["Premiere пропустил " + miss + " склеек из " + total + " — посмотрите их в списке дорожек."] : [] };
      } catch (e) {
        try { await host("remove", { id: copy.id, back: st.info.id }); } catch (e2) {}
        throw e;
      }
    }

    async function cutMulticam(cfg, say) {
      var mc = st.info.multicam, nest = !mc || mc.whole, track = nest ? 0 : mc.track;
      if (!st.info.file) throw new Error("Для мультикама проект должен быть обычным файлом .prproj. Сохраните проект или выберите «Слоями».");
      say("Делаю копию секвенции", 0.03);
      var copy = await host("copy", { id: mc && nest ? mc.id : st.info.id, name: name(), nest: nest, save: true });
      if (nest) log(copy.split ? "Звук под мультикамом — отдельными дорожками" + (copy.why ? " (со второй попытки: " + copy.why + ")" : "") : "⚠ Звук остался сведённым: " + copy.why);
      try {
        var on = await host("angleOn", { id: copy.id, track: track });
        if (!on.on) throw new Error("Premiere не включил мультикам на клипе. Включите его сами: правой кнопкой по клипу → Multi-Camera → Enable.");
        var A = await ask("angles", { cfg: cfg, parts: on.parts, frame: on.frame, zero: nest ? copy.zero : mc.zero });
        if (!A.pieces.length) throw new Error("План не совпал с мультикамом на таймлайне. Разберите секвенцию заново.");
        var done = 0, total = A.cuts.length || 1;
        var miss = await razor(copy.id, track, A.cuts, function (n) { done += n; say("Режу мультикам: " + done + " из " + total, 0.05 + 0.6 * done / total); });
        if (miss < 0) throw new Error("Эта версия Premiere не режет дорожки по команде. Обновите Premiere или выберите «Слоями».");
        var zoom = A.pieces.filter(function (p) { return p[3] > 1.001; }).map(function (p) { return [String(Math.round((Number(p[0]) + Number(p[1])) / 2)), p[3]]; });
        if (zoom.length) await host("zoom", { id: copy.id, track: track, at: zoom });
        check();
        say("Сохраняю проект", 0.7);
        var file = (await host("save")).path;
        var set = await ask("patch", { project: file, seq: copy.id, track: track, pieces: A.pieces.map(function (p) { return p.slice(0, 3); }) },
          function (m, p) { say(m, 0.72 + 0.1 * p); });
        check();
        var notes = [];
        if (nest && !copy.split && copy.sound) notes.push("Premiere не дал оставить звук отдельными дорожками — он сведён в одну. Нужны все — выберите «Слоями».");
        if (!nest && mc.mixed) notes.push("Мультикам на таймлайне уже порезан, поэтому звук остался как был — сведённым. Все дорожки лежат внутри «" + mc.name + "»: откройте её и смонтируйте оттуда.");
        if (miss) notes.push("Premiere пропустил " + miss + " склеек из " + total + ": там остался соседний ракурс.");
        if (set.not_multicam) notes.push(set.not_multicam + " кусков без включённого мультикама — их ракурс не изменён.");
        var done2 = { id: copy.id, name: copy.name, stats: A.stats, checks: A.checks, notes: notes, how: "multicam", backup: set.backup };
        note({ project: file, back: st.info.id, result: done2 });        // если Premiere перезагрузит панель, она продолжит отсюда
        say("Открываю проект с новыми ракурсами", 0.85);
        var back;
        try { back = await host("swap", { path: file, fresh: set.fresh, backup: set.backup, id: copy.id }); } finally { note(null); }
        if (!back.found) throw new Error("Проект открылся, но новая секвенция в нём не нашлась.");
        log("Ракурсы вписаны: " + set.set + " кусков. Копия проекта до правки: " + set.backup);
        await marks(copy.id, A.markers);
        return done2;
      } catch (e) {
        if (!e.keep) try { await host("remove", { id: copy.id, back: st.info.id }); } catch (e2) {}
        throw e;
      }
    }

    // Записка самому себе на случай, если Premiere перезагрузит панель, пока меняется проект
    function noteFile() { return path.join(st.hello.work, "pending.json"); }
    function note(d) {
      try { if (d) { d.at = Date.now(); fs.writeFileSync(noteFile(), JSON.stringify(d)); } else fs.unlinkSync(noteFile()); } catch (e) {}
    }
    async function unfinished() {
      await hello();
      var d;
      try { d = JSON.parse(fs.readFileSync(noteFile(), "utf8")); } catch (e) { return null; }
      if (Date.now() - d.at > 3600e3) { note(null); return null; }
      var h = await host("has", { id: d.result.id });
      if (!h.project) return null;                                   // проект ещё не открыт — подождём
      note(null);
      if (!h.found || h.project !== d.project) return null;
      st.info = { id: d.back, name: d.result.name, project: d.project };
      st.result = Object.assign(d.result, { back: d.back, layout: "multicam", restored: true });
      return st.result;
    }

    async function undo() {
      var r = st.result;
      if (!r) return;
      await host("remove", { id: r.id, back: r.back });
      st.result = null;
    }

    // ------------------------------------------------------------ собрать из файлов
    async function sync(files, title, say) {
      stopped = false;
      await hello();
      var r = await ask("sync", { files: files, name: title || "Съёмка — синхрон" }, say);
      check();
      (say || function () {})("Открываю в Premiere", 0.97);
      var imp = await host("import", { path: r.xml, name: r.name });
      r.id = imp.id; r.name = imp.name;
      return r;
    }

    // ------------------------------------------------------------ прочее
    function outDir() {
      var p = st.info && st.info.project;
      var d = p ? path.join(path.dirname(p), "uBur") : st.hello.work;
      try { fs.mkdirSync(d, { recursive: true }); return d; } catch (e) { return st.hello.work; }
    }
    function safe(s) { return String(s).replace(/[\\\/:*?"<>|]+/g, "_").slice(0, 80); }

    async function srt(cfg) {
      await revive();
      var out = path.join(outDir(), safe(st.info.name) + ".srt");
      var r = await engine.call("srt", { cfg: cfg, out: out });
      return { path: r.path, lines: r.lines };
    }

    return { st: st, host: host, hello: hello, read: read, plan: plan, listen: listen, who: who, look: look, talk: talk, cut: cut, undo: undo, unfinished: unfinished, sync: sync, srt: srt,
             stop: stop, dropLook: function () { drop(look); }, dropTalk: function () { drop(talk); },
             active: function () { return host("active"); }, picked: function () { return host("picked").then(function (r) { return r.files; }); },
             go: function (id, t) { return host("go", { id: id, t: t }); },
             keys: function (set) { return engine.call("keys", { set: set || null }); }, check: function (say) { return engine.call("check", {}, say); } };
  }

  var out = { makeCore: makeCore, READY: READY };
  if (typeof window !== "undefined") window.uBurCore = out;
  if (typeof module !== "undefined" && module.exports) module.exports = out;
})();
