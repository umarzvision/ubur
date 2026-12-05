/* uBur — логика панели (без DOM). Работает в CEP (Node включён) и в Node для тестов. */
(function () {
  "use strict";

  var SOUND_PRESETS = ["Подкаст — спокойный", "Интервью — динамичное", "Ток-шоу / 3+ спикеров", "Минимум склеек", "Рилс / шортс (быстро)"];
  var SMART_PRESET = "★ Умный монтаж (v2)";

  function makeCore(deps) {
    // deps: { evalES(code)->Promise<string>, req, extDir, log(msg), storage, platform? }
    var cp = deps.req("child_process"), fs = deps.req("fs"), path = deps.req("path"), os = deps.req("os");
    var platform = deps.platform || os.platform();
    var cfg = { toolDir: "", python: platform === "win32" ? "python" : "python3" };
    try {
      var c = JSON.parse(fs.readFileSync(path.join(deps.extDir, "config.json"), "utf8"));
      for (var k in c) cfg[k] = c[k];
    } catch (e) { /* нет config.json */ }

    function es(code) {
      return deps.evalES(code).then(function (r) {
        var j;
        try { j = JSON.parse(r); } catch (e) { throw new Error("Ответ Premiere: " + r); }
        if (!j.ok) throw new Error(j.error || "Ошибка Premiere");
        return j;
      });
    }
    function cli() { return path.join(cfg.toolDir, "autocut_cli.py"); }
    function checkTool() {
      if (!cfg.toolDir || !fs.existsSync(cli()))
        throw new Error("Не найдена папка программы uBur. Запустите установщик uBur (uBur_Setup.exe) и перезапустите Premiere.");
    }
    function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

    function runPy(args, onLine) {
      return new Promise(function (resolve, reject) {
        var env = {};
        for (var k in process.env) env[k] = process.env[k];
        env.PYTHONIOENCODING = "utf-8"; env.PYTHONUTF8 = "1";
        var p;
        try { p = cp.spawn(cfg.python, [cli()].concat(args), { cwd: cfg.toolDir, env: env, windowsHide: true }); }
        catch (e) { return reject(new Error("Не удалось запустить Python (" + cfg.python + "): " + e.message)); }
        var out = "", err = "", buf = "";
        p.stdout.on("data", function (d) {
          var s = d.toString("utf8"); out += s; buf += s;
          var lines = buf.split(/\r?\n/); buf = lines.pop();
          lines.forEach(function (l) { if (onLine) onLine(l); });
        });
        p.stderr.on("data", function (d) { err += d.toString("utf8"); });
        p.on("error", function (e) { reject(new Error("Python не запустился (" + cfg.python + "): " + e.message)); });
        p.on("close", function (code) {
          if (buf && onLine) onLine(buf);
          if (code !== 0 && out.indexOf("@@ERROR") < 0)
            return reject(new Error((err.trim().split(/\r?\n/).slice(-3).join("\n")) || ("Python завершился с кодом " + code)));
          resolve(out);
        });
      });
    }

    function stamp() {
      var d = new Date(), z = function (n) { return (n < 10 ? "0" : "") + n; };
      return d.getFullYear() + z(d.getMonth() + 1) + z(d.getDate()) + "_" + z(d.getHours()) + z(d.getMinutes()) + z(d.getSeconds());
    }
    function safe(s) { return String(s).replace(/[\\\/:*?"<>|]+/g, "_").slice(0, 60) || "sequence"; }
    function workDir(info) {
      var dir = info.project ? path.join(path.dirname(info.project), "uBur") : path.join(os.tmpdir(), "uBur");
      try { fs.mkdirSync(dir, { recursive: true }); return dir; } catch (e) {
        dir = path.join(os.tmpdir(), "uBur"); fs.mkdirSync(dir, { recursive: true }); return dir;
      }
    }

    var state = { mode: null, info: null, src: null, desc: null, mc: null, mapKey: null };

    function sameTracks(m, d) {
      var a = Object.keys(m.audio || {}).sort().join(), v = Object.keys(m.video || {}).sort().join();
      return a === d.audio.map(function (x) { return x.id; }).sort().join() && v === d.video.map(function (x) { return x.id; }).sort().join();
    }
    function loadMapping(key) { try { return JSON.parse(deps.storage.getItem("viro_map_" + key) || "null"); } catch (e) { return null; } }
    function saveMapping(key, m) { try { deps.storage.setItem("viro_map_" + key, JSON.stringify(m)); } catch (e) {} }

    // ---------------------------------------------------------- чтение секвенции
    function readSequence(mode) {
      checkTool();
      deps.log(mode === "mc" ? "Ищу мультикам-клип на таймлайне…" : "Читаю активную секвенцию…");
      return es("vi_info()").then(function (info) {
        state.info = info;
        var dir = workDir(info);
        if (mode === "mc") {
          var src = path.join(dir, safe(info.name) + "_" + stamp() + "_mc_src.xml");
          return es("vi_mcInfo(" + JSON.stringify(src) + ")").then(function (mc) {
            state.mc = mc; state.src = mc.path; state.mapKey = "mc_" + mc.source;
            deps.log("Мультикам: «" + mc.source + "», дорожка V" + (mc.track + 1) + ", кусков: " + mc.parts.length +
                     (mc.multicam ? "" : " (⚠ Premiere не отметил клип как мультикам — проверьте Multi-Camera → Enable)"));
            return runPy([mc.path, "--info"]);
          });
        }
        var src2 = path.join(dir, safe(info.name) + "_" + stamp() + "_src.xml");
        return es("vi_export(" + JSON.stringify(src2) + ")").then(function (r) {
          state.mc = null; state.src = r.path; state.mapKey = info.id;
          deps.log("XML: " + path.basename(r.path));
          return runPy([r.path, "--info"]);
        });
      }).then(function (out) {
        state.desc = JSON.parse(out.slice(out.indexOf("{")));
        state.mode = mode;
        var saved = loadMapping(state.mapKey);
        if (saved && sameTracks(saved, state.desc)) state.desc.mapping = saved;
        return state.desc;
      });
    }

    function prepare(mode) {
      return (state.src && state.desc && state.mode === mode) ? Promise.resolve(state.desc) : readSequence(mode);
    }

    function pyArgs(opts, extra) {
      var dir = path.dirname(state.src);
      var base = path.basename(state.src).replace(/_(mc_)?src\.xml$/i, "");
      var mpath = path.join(dir, base + "_mapping.json"), spath = path.join(dir, base + "_settings.json");
      fs.writeFileSync(mpath, JSON.stringify(opts.mapping || state.desc.mapping), "utf8");
      fs.writeFileSync(spath, JSON.stringify(opts.settings || {}), "utf8");
      var args = [state.src, "--machine", "--mapping-json", mpath];
      if (opts.preset) args.push("--preset", opts.preset);
      args.push("--settings-json", spath);
      return { args: args.concat(extra(dir, base)), dir: dir, base: base };
    }

    function runPlan(args) {
      var result = null, error = null;
      return runPy(args, function (line) {
        if (line.indexOf("@@P ") === 0) deps.log(line.slice(4));
        else if (line.indexOf("@@RESULT ") === 0) result = JSON.parse(line.slice(9));
        else if (line.indexOf("@@ERROR ") === 0) error = line.slice(8);
      }).then(function () {
        if (error) throw new Error(error);
        if (!result) throw new Error("Программа не вернула результат");
        return result;
      });
    }

    // ---------------------------------------------------------- режимы «Звук» и «Умный» (XML)
    function autocutXML(opts) {
      return prepare(opts.mode).then(function () {
        saveMapping(state.mapKey, opts.mapping || state.desc.mapping);
        var out;
        var pa = pyArgs(opts, function (dir, base) { out = path.join(dir, base + "_Viro.xml"); return ["-o", out]; });
        deps.log("Монтирую…");
        return runPlan(pa.args);
      }).then(function (result) {
        deps.log("Импортирую в проект…");
        return es("vi_import(" + JSON.stringify(result.out) + ")").then(function (imp) {
          result.opened = imp.opened;
          deps.log(imp.opened ? "Открыта секвенция: " + imp.opened : "Импортировано (секвенция в корзине проекта)");
          state.src = null; state.desc = null;
          return result;
        });
      });
    }

    // ---------------------------------------------------------- режим «Мультикам»
    function mapPlan(plan, parts, frame) {
      var snap = function (t) { return Math.round(t / frame) * frame; };
      var pieces = [];
      parts.forEach(function (p) {
        var w0 = p["in"], w1 = p["in"] + (p.end - p.start);
        plan.shots.forEach(function (sh) {
          var a = Math.max(sh.t0, w0), b = Math.min(sh.t1, w1);
          if (b - a < frame * 0.5) return;
          var e0 = snap(p.start + (a - w0)), e1 = snap(p.start + (b - w0));
          if (e1 <= e0) return;
          var last = pieces[pieces.length - 1], ps = snap(p.start);
          if (last && last.cam === sh.cam && last.partStart === ps && Math.abs(last.t1 - e0) < frame * 0.5) last.t1 = e1;
          else pieces.push({ t0: e0, t1: e1, cam: sh.cam, partStart: ps });
        });
      });
      var cuts = pieces.filter(function (pc) { return Math.abs(pc.t0 - pc.partStart) > frame * 0.5; })
                       .map(function (pc) { return pc.t0; });
      var groups = {};
      pieces.forEach(function (pc) { (groups[pc.cam] = groups[pc.cam] || []).push([pc.t0, pc.t1]); });
      var markers = [];
      (plan.markers || []).forEach(function (m) {
        parts.forEach(function (p) {
          var w0 = p["in"], w1 = p["in"] + (p.end - p.start);
          if (m.t0 >= w0 && m.t0 < w1) markers.push({ t0: p.start + (m.t0 - w0), t1: p.start + (Math.min(m.t1, w1) - w0), name: m.name });
        });
      });
      return { pieces: pieces, cuts: cuts, groups: groups, markers: markers };
    }

    function markerColor(name) {
      if (/^★/.test(name)) return 4;          // жёлтый
      if (/^✂/.test(name)) return 1;          // красный
      if (/^⚠|не покрывает|Нет ни одной/.test(name)) return 3; // оранжевый
      return 7;                                // голубой
    }

    function sendKey(k) {
      if (deps.sendKeys) return deps.sendKeys(k, "");
      return new Promise(function (resolve) {
        var p;
        if (platform === "win32") {
          p = cp.spawn("powershell", ["-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command",
            "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait('" + k + "'); Start-Sleep -Milliseconds 150"], { windowsHide: true });
        } else {
          var line = k.charAt(0) === "+" ? 'keystroke "' + k.slice(1) + '" using shift down' : 'keystroke "' + k + '"';
          p = cp.spawn("osascript", ["-e", 'tell application "System Events"\n  ' + line + '\nend tell']);
        }
        p.on("close", function () { resolve(); });
        p.on("error", function () { resolve(); });
      });
    }

    function sendKeys(cam, focusKey) {
      if (deps.sendKeys) return deps.sendKeys(cam, focusKey);
      return new Promise(function (resolve) {
        var p;
        if (platform === "win32") {
          var cmd = "Add-Type -AssemblyName System.Windows.Forms; " +
            (focusKey ? "[System.Windows.Forms.SendKeys]::SendWait('" + focusKey + "'); Start-Sleep -Milliseconds 250; " : "") +
            "[System.Windows.Forms.SendKeys]::SendWait('" + cam + "'); Start-Sleep -Milliseconds 150";
          p = cp.spawn("powershell", ["-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", cmd], { windowsHide: true });
        } else {
          var sc = 'tell application "System Events"\n' +
            (focusKey ? '  keystroke "3" using shift down\n  delay 0.25\n' : "") +
            '  keystroke "' + cam + '"\nend tell';
          p = cp.spawn("osascript", ["-e", sc]);
        }
        p.on("close", function () { resolve(); });
        p.on("error", function () { resolve(); });
      });
    }

    function selectCam(track, ranges) {
      var csv = ranges.map(function (r) { return r[0].toFixed(4) + ":" + r[1].toFixed(4); }).join(",");
      var sid = state.mc && state.mc.seqId || state.lastSeqId || "";
      return es("vi_selectMid(" + track + "," + JSON.stringify(csv) + "," + JSON.stringify(sid) + ")");
    }
    function seqIdArg() { return JSON.stringify(state.mc && state.mc.seqId || state.lastSeqId || ""); }
    function activate() { return es("vi_activate(" + seqIdArg() + ")"); }

    // Фокус на таймлайн → вернуть нужную вкладку → цифра → снова проверить вкладку
    function pressCam(cam, focusKey) {
      var p = Promise.resolve(), warned = false;
      var back = function () {
        return activate().then(function (r) {
          if (r && r.switched && !warned) { warned = true; deps.log("  (Premiere переключил вкладку таймлайна — вернул нужную секвенцию)"); }
        });
      };
      if (focusKey) p = p.then(function () { return sendKey(focusKey); }).then(function () { return sleep(300); }).then(back);
      return p.then(function () { return sendKey(String(cam)); }).then(function () { return sleep(400); }).then(back);
    }

    // Какой ракурс по плану у момента t
    function camAt(groups, t) {
      for (var c in groups) for (var i = 0; i < groups[c].length; i++)
        if (t >= groups[c][i][0] && t < groups[c][i][1]) return c;
      return null;
    }

    // Один проход: выделить куски каждой камеры и нажать её цифру
    function switchPass(track, groups, opts, label) {
      var cams = Object.keys(groups).sort(function (a, b) { return groups[b].length - groups[a].length; });
      var chain = Promise.resolve();
      cams.forEach(function (cam) {
        chain = chain.then(function () {
          return selectCam(track, groups[cam]);
        }).then(function (sel) {
          deps.log(label + "Камера " + cam + ": выделено кусков " + sel.selected + " → нажимаю «" + cam + "»");
          if (!sel.selected) return null;
          if (deps.beforeKeys) deps.beforeKeys();
          return pressCam(cam, opts.focusKey);
        });
      });
      return chain;
    }

    // Проверка: Premiere пишет в имени куска [MC2] — сравниваем с планом
    function verify(track, groups) {
      return es("vi_names(" + track + "," + seqIdArg() + ")").then(function (r) {
        var wrong = {}, ok = 0, checked = 0;
        (r.items || []).forEach(function (it) {
          var mid = (it.start + it.end) / 2, want = camAt(groups, mid);
          var m = /\[MC(\d+)\]/.exec(it.name);
          if (!want || !m) return;
          checked++;
          if (m[1] === String(want)) ok++;
          else (wrong[want] = wrong[want] || []).push([it.start, it.end]);
        });
        return { ok: ok, checked: checked, wrong: wrong };
      });
    }

    function autocutMC(opts) {
      var result, mapped, mc;
      return prepare("mc").then(function () {
        saveMapping(state.mapKey, opts.mapping || state.desc.mapping);
        mc = state.mc;
        var pa = pyArgs(opts, function (dir, base) { return ["--shots-json", path.join(dir, base + "_plan.json")]; });
        deps.log("Строю план склеек…");
        return runPlan(pa.args);
      }).then(function (res) {
        result = res;
        var plan = JSON.parse(fs.readFileSync(res.plan, "utf8"));
        mapped = mapPlan(plan, mc.parts, mc.frame);
        var big = Object.keys(mapped.groups).filter(function (c) { return +c > 9; });
        if (big.length) throw new Error("Ракурсов больше 9 — цифрами переключить нельзя (камеры: " + big.join(", ") + ")");
        if (opts.backup) { deps.log("Делаю копию секвенции (на всякий случай)…"); return es("vi_backup()"); }
      }).then(function () {
        deps.log("Режу мультикам-клип: " + mapped.cuts.length + " склеек…");
        return es("vi_razor(" + mc.track + "," + JSON.stringify(mapped.cuts.map(function (t) { return t.toFixed(4); }).join(",")) + "," + seqIdArg() + ")");
      }).then(function () {
        if (!opts.markers || !mapped.markers.length) return null;
        var lines = mapped.markers.map(function (m) {
          return m.t0.toFixed(3) + "|" + m.t1.toFixed(3) + "|" + markerColor(m.name) + "|" + m.name.replace(/[\r\n]+/g, " ");
        }).join("\n");
        return es("vi_markers(" + JSON.stringify(lines) + "," + seqIdArg() + ")");
      }).then(function () {
        result.groups = mapped.groups;
        result.track = mc.track;
        state.lastSeqId = mc.seqId;
        result.frame = mc.frame;
        result.cuts = mapped.cuts.length;
        if (!opts.autoSwitch) { deps.log("Разрезано. Переключите ракурсы кнопками ниже."); return result; }
        var chain = switchPass(mc.track, mapped.groups, opts, "")
          .then(function () { return verify(mc.track, mapped.groups); })
          .then(function (v) {
            if (!v.checked) {
              deps.log("Автопроверка недоступна: Premiere не сообщает скрипту номер ракурса. Проверьте глазами — на кусках должны быть метки [MC1]/[MC2]/[MC3] вперемешку.");
              return null;
            }
            deps.log("Проверка: верный ракурс у " + v.ok + " из " + v.checked + " кусков.");
            if (!Object.keys(v.wrong).length) return v;
            deps.log("Исправляю остальные — второй проход…");
            return switchPass(mc.track, v.wrong, opts, "  ").then(function () { return verify(mc.track, mapped.groups); });
          }).then(function (v) {
            if (v) deps.log("Итог: верный ракурс у " + v.ok + " из " + v.checked + " кусков." +
              (v.ok < v.checked ? " Остальные выделите кнопками «Выделить» ниже и нажмите цифру." : ""));
          });
        return chain.then(function () {
          return es("vi_info()");   // вернуть фокус-контекст
        }).then(function () {
          deps.log("Ракурсы переключены. Проверьте в мультикамерном мониторе.");
          state.src = null; state.desc = null;
          return result;
        });
      });
    }

    function selectGroup(track, ranges) { return selectCam(track, ranges); }

    function autocut(opts) { return opts.mode === "mc" ? autocutMC(opts) : autocutXML(opts); }

    // ---------------------------------------------------------- ключи API и полная панель
    function keysPath() { return path.join(cfg.toolDir, "keys.json"); }
    function loadKeys() { try { return JSON.parse(fs.readFileSync(keysPath(), "utf8")); } catch (e) { return {}; } }
    function saveKeys(obj) {
      checkTool();
      var k = loadKeys();
      for (var n in obj) if (obj[n]) k[n] = obj[n];
      fs.writeFileSync(keysPath(), JSON.stringify(k, null, 1), "utf8");
      return k;
    }
    function openFullSettings(openUrl) {
      checkTool();
      var p = cp.spawn(cfg.python, [path.join(cfg.toolDir, "autocut_app.py"), "--no-browser"],
        { cwd: cfg.toolDir, detached: true, stdio: "ignore", windowsHide: true });
      p.unref();
      setTimeout(function () { openUrl("http://127.0.0.1:8765/"); }, 1200);
    }

    return { cfg: cfg, state: state, readSequence: readSequence, autocut: autocut, selectGroup: selectGroup,
             mapPlan: mapPlan, openFullSettings: openFullSettings, loadKeys: loadKeys, saveKeys: saveKeys,
             saveMapping: saveMapping, workDir: workDir };
  }

  var api = { makeCore: makeCore, SOUND_PRESETS: SOUND_PRESETS, SMART_PRESET: SMART_PRESET };
  if (typeof window !== "undefined") window.ViroCore = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
