/* Игрушечный Premiere для тестов: ровно то из его скриптового API, чем пользуется jsx/host.jsx.
   Секвенции читает из XML (Final Cut Pro XML), проект сохраняет сжатым XML с тем же устройством, что у настоящего .prproj, —
   поэтому весь путь «копия → разрезать → закрыть → вписать ракурсы → открыть» проходит по-настоящему. */
"use strict";
const fs = require("fs"), path = require("path"), vm = require("vm"), zlib = require("zlib");
const TPS = 254016000000;

// ------------------------------------------------------------------ маленький разбор XML
function parse(text) {
  const root = { tag: "", kids: [], attr: {}, text: "" }, st = [root], re = /<!--[\s\S]*?-->|<\?[\s\S]*?\?>|<!DOCTYPE[^>]*>|<(\/?)([\w.:-]+)((?:\s+[\w.:-]+="[^"]*")*)\s*(\/?)>|([^<]+)/g;
  const un = s => s.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(+n)).replace(/&amp;/g, "&");
  let m;
  while ((m = re.exec(text))) {
    const top = st[st.length - 1];
    if (m[5] !== undefined) { top.text += un(m[5]); continue; }
    if (!m[2]) continue;
    if (m[1]) { st.pop(); continue; }
    const n = { tag: m[2], kids: [], attr: {}, text: "" };
    (m[3] || "").replace(/([\w.:-]+)="([^"]*)"/g, (_, k, v) => (n.attr[k] = un(v)));
    top.kids.push(n);
    if (!m[4]) st.push(n);
  }
  return root;
}
const kid = (n, p) => p.split("/").reduce((x, t) => x && x.kids.find(k => k.tag === t), n);
const kids = (n, t) => (n ? n.kids.filter(k => k.tag === t) : []);
const val = (n, p) => { const x = kid(n, p); return x ? x.text.trim() : ""; };
const num = (n, p) => Number(val(n, p));

// ------------------------------------------------------------------ объекты
let uid = 0;
const list = (get, name) => new Proxy({}, { get: (_, k) => (k === name ? get().length : typeof k === "string" && /^\d+$/.test(k) ? get()[+k] : undefined) });

class Item {
  constructor(name, media, seq) { this.name = name; this.media = media || ""; this.seq = seq || null; this.nodeId = "n" + ++uid; this.type = 1; }
  getMediaPath() { return this.media; }
  isSequence() { return !!this.seq; }
  getInPoint() { return { ticks: String((this.marks || [0])[0] * TPS) }; }
  getOutPoint() { return { ticks: this.marks ? String(this.marks[1] * TPS) : this.seq.end }; }
  setInPoint(t) { this.marks = [Number(t) / TPS, 1e9]; }
  setOutPoint(t) { this.marks[1] = Number(t) / TPS; }
  clearInPoint() { this.marks = null; }
  clearOutPoint() { this.marks = null; }
  isMulticamClip() { return false; }
}
class Clip {
  constructor(o) { Object.assign(this, { name: "", projectItem: null, a: 0, b: 0, i: 0, disabled: false, mc: false, angle: 0, fx: 0, scale: 100, graphic: false }, o); }
  get start() { return { ticks: String(this.a), seconds: this.a / TPS }; }
  get end() { return { ticks: String(this.b), seconds: this.b / TPS }; }
  get inPoint() { return { ticks: String(this.i), seconds: this.i / TPS }; }
  remove() { const t = this.track; t.row = t.row.filter(c => c !== this); }
  move(t) { const d = Number(t.ticks); this.a += d; this.b += d; }
  setSelected(x) { this.sel = x; }
  isMGT() { return this.graphic; }
  isAdjustmentLayer() { return false; }
  get components() {
    const self = this, motion = { matchName: "AE.ADBE Motion", properties: [{}, { isTimeVarying: () => false, getValue: () => self.scale, setValue: v => { self.scale = v; } }] };
    return list(() => [{ matchName: "AE.ADBE Opacity" }, motion].concat(Array(this.fx).fill({ matchName: "AE.ADBE Lumetri" })), "numItems");
  }
}
class Track {
  constructor(name) { this.row = []; this.name = name; this.clips = list(() => { this.row.forEach(c => { c.track = this; }); return this.row.sort((x, y) => x.a - y.a); }, "numItems"); }
}
class Seq {
  constructor(pr, name, frame) {
    this.pr = pr; this.name = name; this.timebase = String(frame); this.sequenceID = "00000000-0000-4000-8000-" + String(++uid).padStart(12, "0");
    this.zeroPoint = "0"; this.v = []; this.a = []; this.marks = []; this.projectItem = new Item(name, "", this); this.xml = "";
    this.videoTracks = list(() => this.v, "numTracks"); this.audioTracks = list(() => this.a, "numTracks"); this.player = 0;
    const self = this;
    this.markers = { createMarker: t => { const m = { start: t }; m.setColorByIndex = c => { m.color = c; }; self.marks.push(m); return m; },
      getFirstMarker: () => self.marks[0] || null, getNextMarker: m => self.marks[self.marks.indexOf(m) + 1] || null };
  }
  getInPoint() { return this.seqMarks ? String(this.seqMarks[0]) : "-400000"; }
  getOutPoint() { return this.seqMarks ? String(this.seqMarks[1]) : "-400000"; }
  setInPoint(t) { this.seqMarks = [t, (this.seqMarks || [0, Number(this.end) / TPS])[1]]; if (t < -1000) this.seqMarks = null; }
  setOutPoint(t) { if (t < -1000) this.seqMarks = null; else if (this.seqMarks) this.seqMarks[1] = t; }
  get end() { return String(Math.max(0, ...this.v.concat(this.a).flatMap(t => t.row.map(c => c.b)))); }
  getSettings() { return { videoFrameRate: { ticks: this.timebase }, videoDisplayFormat: 101 }; }
  setPlayerPosition(t) { this.player = Number(t); }
  unlinkSelection() { return true; }
  // Кладёт картинку и сведённый звук; на месте вставки прежнее затирается
  overwriteClip(item, time, v, a) {
    const o = this.pr.opts || {}, t0 = Number(time.ticks), m = item.marks || item.seq.seqMarks, len = m ? (m[1] - m[0]) * TPS : Number(item.seq.end);
    if (o.over === "none") return false;
    const at = o.over === "wrong" ? 0 : a;                               // Premiere положил звук не на ту дорожку
    [this.v[v], this.a[at]].forEach(t => { t.row = t.row.filter(c => c.b <= t0 || c.a >= t0 + len); t.row.push(new Clip({ name: item.name, projectItem: item, a: t0, b: t0 + len, i: 0 })); });
    return true;
  }
  exportAsFinalCutProXML(p) { if (!this.xml) throw new Error("у тестовой секвенции нет XML"); fs.copyFileSync(this.xml, p); return true; }
  clone() {
    const s = new Seq(this.pr, this.name + " Copy", Number(this.timebase));
    s.v = this.v.map(t => { const n = new Track(t.name); n.row = t.row.map(c => new Clip(c)); return n; });
    s.a = this.a.map(t => { const n = new Track(t.name); n.row = t.row.map(c => new Clip(c)); return n; });
    s.xml = this.xml; s.zeroPoint = this.zeroPoint;
    this.pr.seqs.push(s);
    return true;
  }
}

function fromXML(pr, file) {
  const r = parse(fs.readFileSync(file, "utf8")), q = kid(r, "xmeml/sequence"), tb = num(q, "rate/timebase"), ntsc = val(q, "rate/ntsc") === "TRUE";
  const frame = ntsc ? Math.round(TPS * 1001 / (tb * 1000)) : TPS / tb, s = new Seq(pr, val(q, "name"), frame), files = {};
  const walk = n => { if (n.tag === "file" && n.kids.length) files[n.attr.id] = decodeURIComponent(val(n, "pathurl").replace(/^file:\/\/localhost/, "")); n.kids.forEach(walk); };
  walk(r);
  const read = (n, i) => {
    const t = new Track("T" + (i + 1));
    kids(n, "clipitem").forEach(c => {
      const f = kid(c, "file"), p = f ? files[f.attr.id] : "";
      const eff = [];
      const scan = x => { if (x.tag === "parameter" && val(x, "parameterid") === "scale") eff.push(num(x, "value")); x.kids.forEach(scan); };
      scan(c);
      t.row.push(new Clip({ name: val(c, "name"), projectItem: pr.item(p, val(c, "name")), a: num(c, "start") * frame, b: num(c, "end") * frame, i: num(c, "pproTicksIn"),
        disabled: val(c, "enabled") === "FALSE", scale: eff.length ? eff[0] : 100 }));
    });
    return t;
  };
  s.v = kids(kid(q, "media/video"), "track").map(read);
  s.a = kids(kid(q, "media/audio"), "track").map(read);
  kids(q, "marker").forEach(m => { const k = s.markers.createMarker(num(m, "in") * frame / TPS); k.name = val(m, "name"); k.comments = val(m, "comment"); });
  s.xml = file;
  return s;
}

class Project {
  constructor(app, file) { this.app = app; this.path = file; this.seqs = []; this.items = {}; this.activeSequence = null; this.sequences = list(() => this.seqs, "numSequences"); this.saved = 0; }
  item(media, name) { const k = media || name; return this.items[k] || (this.items[k] = new Item(name || path.basename(media), media)); }
  openSequence(id) { this.activeSequence = this.seqs.find(s => s.sequenceID === id) || this.activeSequence; return true; }
  getInsertionBin() { return {}; }
  importFiles(l) { l.forEach(p => { const s = fromXML(this, p); this.seqs.push(s); }); return true; }
  createNewSequenceFromClips(name, items) {
    const src = items[0].seq, s = new Seq(this, name, Number(src.timebase)), t = new Track("V1"), a = new Track("A1");
    const it = src.projectItem, m = it.marks || src.seqMarks;             // с отметками Premiere вкладывает только кусок между ними
    if (m) { t.row.push(new Clip({ name: src.name, projectItem: it, a: m[0] * TPS, b: m[1] * TPS, i: m[0] * TPS })); s.v = [t]; s.a = [a]; this.seqs.push(s); return s; }
    t.row.push(new Clip({ name: src.name, projectItem: src.projectItem, a: 0, b: Number(src.end), i: 0 }));
    a.row.push(new Clip({ name: src.name, projectItem: src.projectItem, a: 0, b: Number(src.end), i: 0 }));
    s.v = [t]; s.a = [a];
    this.seqs.push(s);
    return s;
  }
  deleteSequence(s) { this.seqs = this.seqs.filter(x => x !== s); if (this.activeSequence === s) this.activeSequence = null; return true; }
  // Файл проекта: то же устройство, что у Premiere, — объекты со ссылками друг на друга
  save() {
    let n = 100;
    const out = ['<?xml version="1.0" encoding="UTF-8" ?>', '<PremiereData Version="3">'];
    this.seqs.forEach(s => {
      const g = ++n, rows = [];
      out.push(`<Sequence ObjectUID="${s.sequenceID}" ClassID="6a15d903" Version="11"><TrackGroups Version="1"><TrackGroup Version="1" Index="0"><First>228cda18</First><Second ObjectRef="${g}"/></TrackGroup></TrackGroups><Name>${s.name}</Name></Sequence>`);
      s.v.forEach((t, i) => {
        const u = `t-${s.sequenceID}-${i}`, refs = [];
        rows.push(`<Track Index="${i}" ObjectURef="${u}"/>`);
        t.row.sort((x, y) => x.a - y.a).forEach((c, k) => {
          const it = ++n, sc = ++n, vc = ++n;
          refs.push(`<TrackItem Index="${k}" ObjectRef="${it}"/>`);
          out.push(`<VideoClipTrackItem ObjectID="${it}" ClassID="368b0406" Version="8"><ClipTrackItem Version="8"><TrackItem Version="4">${c.a ? `<Start>${c.a}</Start>` : ""}<End>${c.b}</End></TrackItem><SubClip ObjectRef="${sc}"/></ClipTrackItem></VideoClipTrackItem>`);
          out.push(`<SubClip ObjectID="${sc}" ClassID="e0c58dc9" Version="6"><Clip ObjectRef="${vc}"/><Name>${c.name}</Name></SubClip>`);
          out.push(`<VideoClip ObjectID="${vc}" ClassID="9308dbef" Version="11"><Clip Version="18"><InPoint>${c.i}</InPoint></Clip>${c.mc ? `<IsMulticam>true</IsMulticam>${c.angle ? `<SelectedTrackIndex>${c.angle}</SelectedTrackIndex>` : ""}` : ""}</VideoClip>`);
        });
        out.push(`<VideoClipTrack ObjectUID="${u}" ClassID="f68dcd81" Version="1"><ClipTrack Version="2"><ClipItems Version="3"><TrackItems Version="1">${refs.join("")}</TrackItems></ClipItems></ClipTrack></VideoClipTrack>`);
      });
      out.push(`<VideoTrackGroup ObjectID="${g}" ClassID="9e9abf7a" Version="10"><TrackGroup Version="1"><Tracks Version="1">${rows.join("")}</Tracks></TrackGroup></VideoTrackGroup>`);
    });
    out.push("</PremiereData>\n");
    fs.writeFileSync(this.path, zlib.gzipSync(out.join("\n")));
    this.saved++;
    return true;
  }
  closeDocument() {                                          // закрыли последний проект — Premiere выгружает и панели
    this.app.open = this.app.open.filter(p => p !== this);
    this.app.project = this.app.open[this.app.open.length - 1];
    if (!this.app.open.length) this.app.dead = true;
    return 0;
  }
  copyTo(file) {
    const pr = new Project(this.app, file), twin = new Map();
    this.seqs.forEach(s => { const n = new Seq(pr, s.name, Number(s.timebase)); n.sequenceID = s.sequenceID; n.zeroPoint = s.zeroPoint; n.marks = s.marks.slice(); twin.set(s, n); pr.seqs.push(n); });
    const item = i => (i && i.seq ? (twin.get(i.seq) || i.seq).projectItem : i);
    this.seqs.forEach(s => ["v", "a"].forEach(k => { twin.get(s)[k] = s[k].map(t => { const n = new Track(t.name); n.row = t.row.map(c => { const d = new Clip(c); d.projectItem = item(c.projectItem); return d; }); return n; }); }));
    return pr;
  }
}

// ------------------------------------------------------------------ сборка
function make(opts) {
  opts = Object.assign({ razor: "ok", zero: 0 }, opts);
  const app = { version: "26.0.0", build: "72", log: [] };
  app.project = new Project(app, opts.file); app.project.opts = opts;
  app.enableQE = () => {};
  app.open = [app.project];
  app.projects = list(() => app.open, "numProjects");
  app.openDocument = p => {
    if (opts.noOpen && opts.noOpen(p) || app.open.some(x => x.path === p)) return false;
    const pr = app.open[0].copyTo(p);
    const x = zlib.gunzipSync(fs.readFileSync(p)).toString("utf8");                  // ракурсы — из файла, как у настоящего
    const get = (tag, id) => { const i = x.indexOf(`<${tag} ObjectID="${id}"`); return x.slice(i, x.indexOf(`</${tag}>`, i)); };
    pr.seqs.forEach(s => s.v.forEach((t, i) => {
      const u = `<VideoClipTrack ObjectUID="t-${s.sequenceID}-${i}"`, k = x.indexOf(u), body = x.slice(k, x.indexOf("</VideoClipTrack>", k));
      const refs = [...body.matchAll(/ObjectRef="(\d+)"/g)].map(m => m[1]);
      t.row.sort((a, b) => a.a - b.a).forEach((c, j) => {
        const vc = get("VideoClip", get("SubClip", get("VideoClipTrackItem", refs[j]).match(/SubClip ObjectRef="(\d+)"/)[1]).match(/Clip ObjectRef="(\d+)"/)[1]);
        c.mc = /<IsMulticam>true/.test(vc); c.angle = Number((vc.match(/<SelectedTrackIndex>(\d+)/) || [0, 0])[1]);
      });
    }));
    pr.activeSequence = pr.seqs[0]; app.project = pr; app.open.push(pr); app.reopened = (app.reopened || 0) + 1;
    return true;
  };
  app.getCurrentProjectViewSelection = () => opts.picked || [];

  const qe = { project: { getActiveSequence: () => {
    const s = app.project.activeSequence, frame = Number(s.timebase), fps = Math.round(TPS / frame);
    return { name: s.name, addTracks: (nv, iv, na) => { while (na--) s.a.push(new Track("A")); }, removeEmptyVideoTracks: () => { s.v = s.v.filter(t => t.row.length); }, removeEmptyAudioTracks: () => { s.a = s.a.filter(t => t.row.length); }, getVideoTrackAt: i => {
      const t = s.v[i], row = () => t.row.sort((a, b) => a.a - b.a);
      const items = () => { let at = 0; const r = []; row().forEach(c => { if (c.a > at) r.push({ type: "Empty" }); r.push(wrap(c)); at = c.b; }); return r; };
      const wrap = c => ({ type: "Clip", name: c.name, canDoMulticam: () => !!(c.projectItem && c.projectItem.seq), get multicamEnabled() { return c.mc; }, setMulticam: v => { if (opts.noMulticam) return false; c.mc = v; return true; } });
      return { get numItems() { return items().length; }, getItemAt: k => items()[k], razor: tc => {
        app.razors = (app.razors || 0) + 1;
        if (opts.razor === "none") return;                                              // как в Premiere 26.2.2: молча ничего
        if (opts.razor === "picky" && app.razors % 17 === 0) return;                    // изредка пропускает
        const m = tc.split(/[:;]/).map(Number), f = ((m[0] * 60 + m[1]) * 60 + m[2]) * fps + m[3], at = f * frame - (opts.razor === "zero" ? Number(s.zeroPoint) : 0);
        const c = row().find(c => c.a < at && at < c.b);
        if (!c) return;
        const d = new Clip(c); d.i = c.i + at - c.a; d.a = at; c.b = at; t.row.push(d);
      } };
    } };
  } } };
  class Time { getFormatted(rate) { const frame = Number(rate.ticks), fps = Math.round(TPS / frame), f = Math.round(Number(this.ticks) / frame), z = n => String(n).padStart(2, "0"), s = Math.floor(f / fps); return [z(Math.floor(s / 3600)), z(Math.floor(s / 60) % 60), z(s % 60), z(f % fps)].join(":"); } }
  const world = {}, Folder = { selectDialog: () => { const p = world.folder ? world.folder() : ""; return p ? { fsName: p } : null; } };
  class File { constructor(p) { this.p = p; } get exists() { return fs.existsSync(this.p); } get fsName() { return this.p; } get length() { return fs.existsSync(this.p) ? fs.statSync(this.p).size : 0; }
    copy(to) { if (opts.noCopy) return false; fs.copyFileSync(this.p, to); return true; } remove() { fs.unlinkSync(this.p); return true; } }

  // Скрипт исполняем так же, как панель: одной строкой, без не-латинских букв
  const ctx = vm.createContext({ app, qe, Time, File, Folder, ProjectItemType: { BIN: 2, ROOT: 3, CLIP: 1 } });
  const host = fs.readFileSync(path.join(__dirname, "../src/premiere_panel/com.asiaplus.viro/jsx/host.jsx"), "utf8");
  vm.runInContext(host.replace(/[^\x00-\x7f]/g, c => "\\u" + ("000" + c.charCodeAt(0).toString(16)).slice(-4)), ctx);
  Object.assign(world, { app, evalES: code => new Promise((ok, no) => { if (app.dead) return; try { const r = vm.runInContext(code, ctx); if (!app.dead) ok(String(r)); } catch (e) { ok("EvalScript error. " + e.message); } }),
    open: xml => { const s = fromXML(app.project, xml); app.project.seqs.push(s); app.project.activeSequence = s; return s; } });
  return world;
}

module.exports = { make, fromXML, Item, Clip, Track, Seq, TPS };
