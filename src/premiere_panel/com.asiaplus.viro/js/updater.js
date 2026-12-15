/* uBur — обновления из облака (GitHub). Работает в CEP (Node) и в Node для тестов.
   Источник: файл update.json в папке программы → {"manifest": "https://.../latest.json"}
   latest.json: {"version":"3.1.1","url":"https://.../Viro_update_3.1.1.zip","sha256":"…","notes":"…"}
   Архив обновления: app/… (папка программы) и panel/com.asiaplus.viro/… (панель Premiere). */
(function () {
  "use strict";

  // Что никогда не перезаписываем при обновлении
  var KEEP_APP = ["keys.json", "models", ".viro_cache", "update_local.json", "output", "last_settings.json"];
  var KEEP_PANEL = ["config.json"];

  function cmpVer(a, b) {
    var x = String(a).split("."), y = String(b).split(".");
    for (var i = 0; i < Math.max(x.length, y.length); i++) {
      var d = (parseInt(x[i], 10) || 0) - (parseInt(y[i], 10) || 0);
      if (d) return d > 0 ? 1 : -1;
    }
    return 0;
  }

  function makeUpdater(deps) {
    // deps: { req, toolDir, extDir, python, log, platform?, fetch?(url)->Promise<Buffer> }
    var fs = deps.req("fs"), path = deps.req("path"), os = deps.req("os"), cp = deps.req("child_process"), crypto = deps.req("crypto");
    var platform = deps.platform || os.platform();
    var log = deps.log || function () {};

    function readJSON(p) { try { return JSON.parse(fs.readFileSync(p, "utf8").replace(/^﻿/, "")); } catch (e) { return null; } }

    function localVersion() {
      var v = readJSON(path.join(deps.toolDir, "version.json"));
      return v && v.version ? v.version : "0.0.0";
    }

    function manifestUrl() {
      var loc = readJSON(path.join(deps.toolDir, "update_local.json"));
      if (loc && loc.manifest) return loc.manifest;
      var u = readJSON(path.join(deps.toolDir, "update.json"));
      return u && u.manifest && u.manifest.indexOf("OWNER") < 0 ? u.manifest : "";
    }

    function get(url, depth) {
      if (deps.fetch) return deps.fetch(url);
      depth = depth || 0;
      return new Promise(function (resolve, reject) {
        if (depth > 6) return reject(new Error("Слишком много перенаправлений"));
        var mod = deps.req(url.indexOf("https:") === 0 ? "https" : "http");
        var sep = url.indexOf("?") < 0 ? "?" : "&";
        // ?t= — обойти кэш, но не ломаем подписанные ссылки
        var u = /githubusercontent|\/latest\.json/.test(url) ? url + sep + "t=" + Date.now() : url;
        var rq = mod.get(u, { headers: { "User-Agent": "uBur-Updater", "Cache-Control": "no-cache" } }, function (res) {
          if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
            res.resume();
            var next = res.headers.location.indexOf("http") === 0 ? res.headers.location : new URL(res.headers.location, url).href;
            return resolve(get(next, depth + 1));
          }
          if (res.statusCode !== 200) { res.resume(); return reject(new Error("Сервер ответил " + res.statusCode + " (" + url + ")")); }
          var chunks = [];
          res.on("data", function (c) { chunks.push(c); });
          res.on("end", function () { resolve(deps.req("buffer").Buffer.concat(chunks)); });
          res.on("error", reject);
        });
        rq.setTimeout(60000, function () { rq.destroy(new Error("Нет ответа от сервера обновлений")); });
        rq.on("error", function (e) { reject(new Error("Нет связи с сервером обновлений: " + e.message)); });
      });
    }

    function check() {
      var url = manifestUrl();
      if (!url) return Promise.reject(new Error("Источник обновлений не настроен (update.json)"));
      return get(url).then(function (buf) {
        var m;
        try { m = JSON.parse(buf.toString("utf8").replace(/^﻿/, "")); } catch (e) { throw new Error("Файл версий повреждён"); }
        var cur = localVersion();
        return { current: cur, latest: m.version, available: cmpVer(m.version, cur) > 0, manifest: m };
      });
    }

    function run(cmd, args, opts) {
      return new Promise(function (resolve, reject) {
        var p = cp.spawn(cmd, args, Object.assign({ windowsHide: true }, opts || {})), err = "";
        if (p.stderr) p.stderr.on("data", function (d) { err += d.toString(); });
        if (p.stdout) p.stdout.on("data", function () {});
        p.on("error", reject);
        p.on("close", function (code) { code === 0 ? resolve() : reject(new Error(cmd + ": " + (err.trim().split(/\r?\n/).pop() || ("код " + code)))); });
      });
    }

    function unzip(zip, dest) {
      if (deps.unzip) return deps.unzip(zip, dest);
      if (platform === "win32")
        return run("powershell", ["-NoProfile", "-NonInteractive", "-Command",
          "Expand-Archive -LiteralPath '" + zip.replace(/'/g, "''") + "' -DestinationPath '" + dest.replace(/'/g, "''") + "' -Force"]);
      return run("ditto", ["-x", "-k", zip, dest]).catch(function () { return run("unzip", ["-oq", zip, "-d", dest]); });
    }

    function rmrf(p) { try { fs.rmSync(p, { recursive: true, force: true }); } catch (e) {} }

    // Скопировать дерево src → dst, не трогая имена из keep (на верхнем уровне)
    function copyTree(src, dst, keep, top) {
      fs.mkdirSync(dst, { recursive: true });
      fs.readdirSync(src).forEach(function (name) {
        if (top && keep.indexOf(name) >= 0) return;
        var s = path.join(src, name), d = path.join(dst, name);
        if (fs.statSync(s).isDirectory()) copyTree(s, d, keep, false);
        else fs.copyFileSync(s, d);
      });
    }

    function fileHash(p) {
      try { return crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex"); } catch (e) { return ""; }
    }

    function pipInstall() {
      var reqs = ["requirements.txt", "requirements_smart.txt"].map(function (n) { return path.join(deps.toolDir, n); })
        .filter(function (p) { return fs.existsSync(p); });
      var chain = Promise.resolve();
      reqs.forEach(function (r) {
        chain = chain.then(function () {
          log("Обновляю библиотеки Python: " + path.basename(r));
          return run(deps.python, ["-m", "pip", "install", "-q", "-r", r]).catch(function () {
            if (platform === "win32") throw new Error("pip не смог установить " + path.basename(r));
            return run(deps.python, ["-m", "pip", "install", "-q", "--break-system-packages", "-r", r]);
          });
        }).catch(function (e) { log("⚠ " + e.message + " — программа обновлена, но эту часть поставьте вручную"); });
      });
      return chain;
    }

    // Скачать, проверить, установить. Возвращает новую версию.
    function apply(info) {
      var m = info.manifest;
      if (!m.url) return Promise.reject(new Error("В файле версий нет ссылки на архив"));
      var tmp = path.join(os.tmpdir(), "viro_update_" + Date.now());
      fs.mkdirSync(tmp, { recursive: true });
      var zip = path.join(tmp, "update.zip"), out = path.join(tmp, "x");
      var reqBefore = fileHash(path.join(deps.toolDir, "requirements.txt")) + fileHash(path.join(deps.toolDir, "requirements_smart.txt"));
      log("Скачиваю uBur " + m.version + "…");
      return get(m.url).then(function (buf) {
        if (m.sha256) {
          var h = crypto.createHash("sha256").update(buf).digest("hex");
          if (h.toLowerCase() !== String(m.sha256).toLowerCase()) throw new Error("Архив повреждён при загрузке (контрольная сумма не совпала). Попробуйте ещё раз.");
        }
        fs.writeFileSync(zip, buf);
        log("Распаковываю…");
        return unzip(zip, out);
      }).then(function () {
        var app = path.join(out, "app"), panel = path.join(out, "panel", "com.asiaplus.viro");
        if (!fs.existsSync(path.join(app, "autocut_core.py")) || !fs.existsSync(path.join(panel, "index.html")))
          throw new Error("Архив обновления неполный");
        log("Устанавливаю программу…");
        copyTree(app, deps.toolDir, KEEP_APP, true);
        log("Обновляю панель Premiere…");
        copyTree(panel, deps.extDir, KEEP_PANEL, true);
        var reqAfter = fileHash(path.join(deps.toolDir, "requirements.txt")) + fileHash(path.join(deps.toolDir, "requirements_smart.txt"));
        if (reqAfter !== reqBefore && deps.python) return pipInstall();
      }).then(function () {
        rmrf(tmp);
        log("✓ Установлена версия " + m.version + ".");
        return m.version;
      }, function (e) { rmrf(tmp); throw e; });
    }

    return { check: check, apply: apply, localVersion: localVersion, manifestUrl: manifestUrl, cmpVer: cmpVer };
  }

  var api = { makeUpdater: makeUpdater, cmpVer: cmpVer };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.ViroUpdater = api;
})();
