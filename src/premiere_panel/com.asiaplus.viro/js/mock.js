/* uBur — демонстрация панели в обычном браузере (в Premiere не работает): index.html?state=empty|idle|reading|ready|smart|done|sync|many */
(function () {
  "use strict";
  if (window.__adobe_cep__) return;
  var D = {"dur":480.0,"shots":[[0.0,3.0,2,"open",0,1],[3.0,6.7,1,"speech",0,1],[6.7,18.2,3,"speech",1,1],[18.2,21.7,1,"speech",0,1],[21.7,24.7,3,"speech",1,1],[24.7,32.6,1,"speech",0,1],[32.6,33.8,3,"reaction",1,1],[33.8,41.1,1,"speech",0,1],[41.1,42.3,3,"reaction",1,1],[42.3,49.1,1,"speech",0,1],[49.1,57.6,3,"speech",1,1],[57.6,67.2,1,"speech",0,1],[67.2,69.4,2,"wide",0,1],[69.4,77.0,1,"speech",0,1],[77.0,88.5,3,"speech",1,1],[88.5,91.2,1,"speech",0,1],[91.2,97.5,3,"speech",1,1],[97.5,104.2,1,"speech",0,1],[104.2,105.6,3,"reaction",1,1],[105.6,113.9,1,"speech",0,1],[113.9,116.3,2,"wide",0,1],[116.3,123.5,1,"speech",0,1],[123.5,131.4,3,"speech",1,1],[131.4,137.4,1,"speech",0,1],[137.4,138.7,3,"reaction",1,1],[138.7,145.6,1,"speech",0,1],[145.6,157.0,3,"speech",1,1],[157.0,159.1,2,"wide",1,1],[159.1,166.9,3,"speech",1,1],[166.9,170.9,1,"speech",0,1],[170.9,177.9,3,"speech",1,1],[177.9,185.0,1,"speech",0,1],[185.0,189.2,3,"speech",1,1],[189.2,190.5,1,"reaction",0,1],[190.5,200.6,3,"speech",1,1],[200.6,202.7,2,"wide",1,1],[202.7,214.4,3,"speech",1,1],[214.4,224.5,1,"speech",0,1],[224.5,228.9,3,"speech",1,1],[228.9,236.3,1,"speech",0,1],[236.3,238.6,2,"wide",0,1],[238.6,250.5,1,"speech",0,1],[250.5,253.0,3,"speech",1,1],[253.0,257.9,1,"speech",0,1],[257.9,261.4,3,"speech",1,1],[261.4,268.1,1,"speech",0,1],[268.1,277.1,3,"speech",1,1],[277.1,281.5,1,"speech",0,1],[281.5,284.0,3,"speech",1,1],[284.0,291.6,1,"speech",0,1],[291.6,299.3,3,"speech",1,1],[299.3,302.6,1,"speech",0,1],[302.6,312.8,3,"speech",1,1],[312.8,323.2,1,"speech",0,1],[323.2,324.6,3,"reaction",1,1],[324.6,336.5,1,"speech",0,1],[336.5,339.7,3,"speech",1,1],[339.7,345.1,1,"speech",0,1],[345.1,347.2,3,"speech",1,1],[347.2,356.2,1,"speech",0,1],[356.2,364.0,3,"speech",1,1],[364.0,374.2,1,"speech",0,1],[374.2,376.2,2,"wide",0,1],[376.2,388.0,1,"speech",0,1],[388.0,389.3,3,"reaction",1,1],[389.3,396.7,1,"speech",0,1],[396.7,405.2,3,"speech",1,1],[405.2,408.5,1,"speech",0,1],[408.5,411.1,3,"speech",1,1],[411.1,417.6,1,"speech",0,1],[417.6,420.1,2,"wide",0,1],[420.1,427.3,1,"speech",0,1],[427.3,430.4,3,"speech",1,1],[430.4,438.7,1,"speech",0,1],[438.7,447.9,3,"speech",1,1],[447.9,457.9,1,"speech",0,1],[457.9,462.0,2,"pause",0,1],[462.0,469.9,3,"speech",1,1],[469.9,477.6,1,"speech",0,1],[477.6,480.0,2,"close",0,1]],"lanes":[[[1.9,5.9],[18.4,22.1],[24.9,29.1],[30.0,43.4],[44.2,44.9],[45.8,48.3],[57.8,75.9],[88.7,91.2],[97.7,102.0],[102.7,106.4],[107.5,111.5],[112.1,121.0],[121.8,122.5],[131.6,145.1],[167.0,169.5],[178.0,184.5],[189.7,190.0],[214.6,219.1],[219.7,223.5],[229.1,231.6],[232.1,250.3],[253.1,257.4],[261.6,267.3],[277.2,281.3],[284.2,291.2],[299.4,302.2],[313.0,321.9],[325.5,328.1],[328.6,335.8],[339.9,344.7],[347.4,355.9],[364.1,375.6],[376.3,380.0],[381.0,385.0],[386.0,396.3],[405.4,407.9],[411.2,421.6],[422.3,426.2],[430.6,437.7],[448.1,457.6],[469.6,479.7]],[[6.9,13.1],[14.0,17.4],[21.6,24.2],[49.3,56.7],[77.2,83.3],[84.3,87.7],[91.4,97.3],[120.5,120.8],[123.7,128.2],[128.9,130.5],[145.8,152.0],[152.8,156.2],[157.1,159.6],[160.3,163.3],[163.9,166.1],[171.0,171.5],[172.1,177.1],[182.8,183.1],[185.2,189.7],[190.5,198.6],[199.7,206.9],[208.0,214.2],[224.6,228.0],[250.6,252.7],[258.1,260.1],[268.2,272.1],[272.7,277.0],[281.7,283.5],[291.8,295.2],[295.8,298.6],[302.8,305.9],[306.4,308.6],[309.6,312.3],[323.5,324.0],[336.7,339.4],[345.3,347.0],[356.4,364.0],[396.9,405.4],[408.7,410.7],[427.5,429.8],[438.9,442.7],[443.3,447.6],[462.2,468.4],[469.0,469.9]]],"stats":{"cuts":79,"avg":6.0,"wide":0.052,"reactions":7,"talk":[0.61,0.39],"removed":0}};
  var state = (location.search.match(/state=(\w+)/) || [])[1] || "idle", T = 254016000000;
  function pic(people, hue) {                              // рисованные человечки вместо кадров
    var s = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 90'><defs><linearGradient id='g' x2='0' y2='1'><stop stop-color='hsl(" + hue + ",22%,34%)'/><stop offset='1' stop-color='hsl(" + hue + ",26%,16%)'/></linearGradient></defs><rect width='160' height='90' fill='url(#g)'/>";
    people.forEach(function (p) {
      var x = p[0], k = p[1], c = p[2];
      s += "<g transform='translate(" + x + "," + (90 - 62 * k) + ") scale(" + k + ")'><path d='M-34 66c0-24 14-34 34-34s34 10 34 34z' fill='" + c + "'/><circle cy='14' r='16' fill='#c99a78'/><path d='M-17 12c0-14 8-19 17-19s17 5 17 19c-5-7-9-9-17-9s-12 2-17 9z' fill='#2a211c'/></g>";
    });
    return "data:image/svg+xml," + encodeURIComponent(s + "</svg>").replace(/'/g, "%27");
  }
  var info = { id: "s1", name: "Подкаст_07 — Далер", end: String(Math.round(D.dur * T)), project: "/Проекты/Подкаст.prproj", file: true, multicam: null, effects: 0, titles: 0 };
  var desc = { name: info.name, fps: 25, duration: D.dur, warnings: [], cams: [
    { id: "V1", index: 1, name: "C0031.MP4", kind: "camera" }, { id: "V2", index: 2, name: "GX010044.MP4", kind: "camera" }, { id: "V3", index: 3, name: "A7_0007.MP4", kind: "camera" }, { id: "V4", index: 4, name: "Титр имя", kind: "graphics" }],
    mics: [{ id: "A1", name: "C0031.MP4", kind: "camera", muted: true }, { id: "A2", name: "DJI_01_фируз.wav", kind: "recorder" }, { id: "A3", name: "DJI_02_далер.wav", kind: "recorder" }] };
  var styles = { calm: { min_shot: 3, max_shot: 18, wide_amount: .6, reaction_amount: .35 }, normal: { min_shot: 2, max_shot: 12, wide_amount: .5, reaction_amount: .45 }, lively: { min_shot: 1.5, max_shot: 8, wide_amount: .45, reaction_amount: .55 }, reels: { min_shot: 1, max_shot: 5, wide_amount: .1, reaction_amount: .35 } };
  for (var k in styles) { var s = styles[k]; s.ignore_short = .9; s.lead = .16; s.overlap_wide = true; s.silence_wide = 2.6; s.open_wide = 3; s.close_wide = 2; s.zoom = 1; }
  var checks = [{ t0: 74, t1: 79, level: 1, text: "V1: похоже, не в фокусе" }, { t0: 163.4, t1: 168, level: 0, text: "✂ Фируз: оговорка — «я это, как его, сказал»" }, { t0: 301, t1: 306, level: 2, text: "★ Далер: сильная фраза" }];
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function view(c) { return { shots: D.shots, lanes: D.lanes, stats: D.stats, checks: state === "ready" ? [] : checks, warnings: [], pauses: [] }; }

  window.uBurMock = {
    updater: { localVersion: function () { return "4.0.7"; }, check: function () { return Promise.resolve({ available: false, latest: "4.0.7" }); } },
    core: function () {
      var st = { hello: { version: "4.0.7", python: "3.12", system: "Демо", keys: { elevenlabs: state === "smart", claude: state === "smart" }, styles: styles }, info: null, desc: null, cfg: null, found: {}, who: {}, thumbs: {}, view: null, result: null };
      var api = {
        st: st, host: function () { return Promise.resolve({ ok: true }); }, hello: function () { return Promise.resolve(st.hello); },
        active: function () { return Promise.resolve(state === "empty" || state === "sync" ? { id: "" } : st.result ? { id: "s2", name: "Подкаст_07 — Далер — uBur" } : { id: info.id, name: info.name, end: info.end }); },
        read: async function (base, say) {
          for (var i = 0; i <= 20; i++) { if (state === "reading" && i > 9) await wait(1e6); say(i < 8 ? "Слушаю DJI_01_фируз.wav" : "Смотрю, кто на какой камере", i / 20, i < 2 ? 1 : i < 8 ? 2 : i < 18 ? 3 : 4); await wait(state === "reading" ? 30 : 1); }
          st.info = info; st.desc = desc; st.people = 2;
          st.cfg = { mics: { A1: 0, A2: 1, A3: 2 }, cams: { V1: "S1", V2: "wide", V3: "S2", V4: "ignore" }, names: ["Фируз", "Далер"] };
          st.found = { A2: { role: "voice", seconds: 251 }, A3: { role: "voice", seconds: 214 } };
          st.who = { V1: { role: "S1", sure: 1 }, V2: { role: "wide", sure: .9 }, V3: { role: "S2", sure: state === "many" ? .2 : .9 } };
          st.thumbs = { V1: pic([[78, 1.25, "#37506b"]], 210), V2: pic([[44, .72, "#37506b"], [116, .72, "#6b4a37"]], 30), V3: pic([[84, 1.25, "#6b4a37"]], 24) };
          st.view = view();
        },
        plan: function (c) { st.cfg = c; st.view = view(c); return Promise.resolve(st.view); }, listen: function () { return Promise.resolve({}); },
        who: function () { return Promise.resolve(st.cfg.cams); }, look: function (c, say) { say("Смотрю картинку: C0031.MP4", .6); return wait(state === "smart" ? 100 : 900).then(function () { return { faces: null }; }); },
        talk: function () { return wait(50).then(function () { return { words: 1240, strong: 4, warnings: [] }; }); }, dropLook: function () {}, dropTalk: function () {},
        cut: async function (c, l, say) { for (var i = 0; i <= 10; i++) { say("Собираю монтаж", i / 10); await wait(5); } st.result = { id: "s2", name: "Подкаст_07 — Далер — uBur", stats: D.stats, checks: checks, notes: [] }; return st.result; },
        undo: function () { st.result = null; return Promise.resolve(); }, stop: function () {}, go: function () { return Promise.resolve(); }, keys: function () { return Promise.resolve({ elevenlabs: true, claude: true }); },
        picked: function () { return Promise.resolve(["камера 1/C0031.MP4", "камера 1/C0032.MP4", "камера 2/GX010044.MP4", "камера 3/A7_0007.MP4", "рекордер 1/REC00201.wav", "рекордер 2/REC00377.wav"].map(function (n) { return { path: "/Съёмка/" + n, name: n }; })); },
        srt: function () { return Promise.resolve({ path: "/Проекты/uBur/Подкаст.srt" }); },
        check: function () { return Promise.resolve({ ok: true, rows: [{ name: "Python", ok: true, text: "3.12.4", must: true }, { name: "ffmpeg", ok: true, text: "7.1", must: true }, { name: "Лица", ok: true, text: "MediaPipe работает" }, { name: "Движок", ok: true, text: "кто говорит — 100 % верно", must: true }] }); },
        sync: function () { return Promise.resolve({ id: "s1", name: "Съёмка — синхрон", cams: [1, 2], mics: [1], notes: [] }); }
      };
      return api;
    },
    play: async function (p) {
      if (state === "sync") return p.$("#toSync").click();
      if (state === "idle" || state === "empty") return;
      await p.read();
      if (state === "smart") { p.$("#lookOn").click(); p.$("#talkOn").click(); }
      if (state === "many") { p.$("#micBox").open = true; p.$("#fine").open = true; }
      if (state === "done") p.cut();
    }
  };
})();
