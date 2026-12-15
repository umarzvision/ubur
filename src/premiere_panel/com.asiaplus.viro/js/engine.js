/* uBur — связь панели с движком на Python. Движок живёт, пока открыта панель, и помнит разобранную секвенцию.
   Запросы и ответы — строки JSON через stdin/stdout. Работает в CEP (Node) и в обычном Node для тестов. */
(function () {
  "use strict";

  function makeEngine(deps) {
    // deps: { req, toolDir, python, log(msg) }
    var cp = deps.req("child_process"), log = deps.log || function () {};
    var proc = null, seq = 0, jobs = {}, buf = null, errTail = "", dead = false;

    function start() {
      if (proc) return;
      var env = {}, k, sys = deps.req("process").env;
      for (k in sys) env[k] = sys[k];
      env.PYTHONIOENCODING = "utf-8"; env.PYTHONUTF8 = "1"; env.GLOG_minloglevel = "2"; env.TF_CPP_MIN_LOG_LEVEL = "2";
      delete env.PYTHONHOME; delete env.PYTHONPATH;                 // чужие настройки Python (Maya, Resolve) ломают запуск
      errTail = "";
      var Buf = deps.req("buffer").Buffer;
      buf = Buf.alloc(0);
      var p = proc = cp.spawn(deps.python, ["-u", "-m", "ubur.server"], { cwd: deps.toolDir, env: env, windowsHide: true });
      p.stdout.on("data", function (d) {
        buf = buf.length ? Buf.concat([buf, d]) : d;
        var i;
        while ((i = buf.indexOf(10)) >= 0) {                        // режем по байту перевода строки: буква UTF-8 не разорвётся
          var line = buf.slice(0, i).toString("utf8");
          buf = buf.slice(i + 1);
          if (line.trim()) take(line);
        }
      });
      p.stderr.on("data", function (d) { errTail = (errTail + d.toString("utf8")).slice(-4000); });
      p.on("error", function (e) { fell(p, "Python не запустился (" + deps.python + "): " + e.message + ". Запустите установщик uBur ещё раз."); });
      p.on("close", function (code) {
        var why = errTail.split(/\r?\n/).filter(function (l) { return l.trim() && !/^(W|I)\d{4}|WARNING|INFO:/.test(l); }).slice(-2).join(" ");
        fell(p, /No module named '?numpy/.test(errTail) ? "Не установлены библиотеки Python. Запустите установщик uBur ещё раз." :
          "Движок остановился" + (why ? ": " + why.slice(0, 300) : " (код " + code + ")"));
      });
      p.stdin.on("error", function () {});
    }

    function fell(p, why) {
      if (proc !== p) return;
      proc = null;
      var all = jobs;
      jobs = {};
      var n = 0;
      for (var id in all) { n++; all[id].reject(new Error(why)); }
      if (n || !dead) log("⚠ " + why);
      if (api.onfall) api.onfall();
    }

    function take(line) {
      var d;
      try { d = JSON.parse(line); } catch (e) { return; }
      var j = jobs[d.id];
      if (!j) return;
      if ("p" in d) { if (j.say) j.say(d.m, d.p); return; }
      delete jobs[d.id];
      if (d.ok) return j.resolve(d.r);
      var e = new Error(d.error || "Ошибка движка");
      e.cancelled = !!d.cancelled;
      if (d.trace) log(d.trace);
      j.reject(e);
    }

    // Запрос движку. У обещания есть .stop() — остановить работу.
    function call(cmd, args, say) {
      var id = ++seq;
      var pr = new Promise(function (resolve, reject) {
        try { start(); } catch (e) { return reject(new Error("Python не запустился (" + deps.python + "): " + e.message)); }
        jobs[id] = { resolve: resolve, reject: reject, say: say };
        var q = { id: id, cmd: cmd }, k;
        for (k in args || {}) q[k] = args[k];
        proc.stdin.write(JSON.stringify(q) + "\n");
      });
      pr.stop = function () { if (proc && jobs[id]) proc.stdin.write(JSON.stringify({ cmd: "cancel", job: id }) + "\n"); };
      return pr;
    }

    function stop() {
      dead = true;
      if (!proc) return;
      try { proc.stdin.end(); } catch (e) {}
      var p = proc;
      setTimeout(function () { try { p.kill(); } catch (e) {} }, 1500);
    }

    var api = { call: call, stop: stop, running: function () { return !!proc; }, pid: function () { return proc ? proc.pid : 0; }, busy: function () { return Object.keys(jobs).length; }, onfall: null };
    return api;
  }

  var out = { makeEngine: makeEngine };
  if (typeof window !== "undefined") window.uBurEngine = out;
  if (typeof module !== "undefined" && module.exports) module.exports = out;
})();
