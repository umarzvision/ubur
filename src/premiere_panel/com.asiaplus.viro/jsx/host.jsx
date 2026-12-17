/* uBur — часть, которая работает внутри Premiere Pro (ExtendScript: это ES3, без JSON и без методов массивов).

   Все расширения Premiere делят одну область имён, поэтому у каждой функции приставка ubur_.
   Каждая возвращает строку JSON: {"ok":true,…} или {"ok":false,"error":"…"}.

   Длинную работу панель просит делать порциями: между порциями Premiere успевает дышать, а ход виден на шкале.
   Исходная секвенция никогда не режется — только её копия.

   Мультикам: включить его на клипе умеет QE, а выбрать ракурс скриптом нельзя — ракурсы движок вписывает в закрытый файл
   проекта. Этот приём подсмотрен в открытом проекте Arrow Switch (лицензия MIT). */

var UBUR_TPS = 254016000000;
var ubur_mem = { how: null, sets: {} };          // how — какой из способов резать сработал в этой версии Premiere

function ubur_json(v) {
    if (v === null || v === undefined) return "null";
    var t = typeof v, i, a = [];
    if (t === "number") return isFinite(v) ? String(v) : "null";
    if (t === "boolean") return String(v);
    if (t === "string") {
        return '"' + v.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\r/g, "\\r").replace(/\n/g, "\\n").replace(/\t/g, "\\t")
            .replace(/[\x00-\x1f]/g, " ") + '"';
    }
    if (v instanceof Array) {
        for (i = 0; i < v.length; i++) a.push(ubur_json(v[i]));
        return "[" + a.join(",") + "]";
    }
    for (i in v) if (v.hasOwnProperty(i)) a.push(ubur_json(i) + ":" + ubur_json(v[i]));
    return "{" + a.join(",") + "}";
}

function ubur_fail(text) { return { ok: false, error: text }; }

// Вызов из панели: ubur("имя", "{…}")
function ubur(name, payload) {
    try {
        var p = payload ? eval("(" + payload + ")") : {};
        return ubur_json(ubur_do[name](p));
    } catch (e) {
        return ubur_json(ubur_fail("Premiere: " + String(e) + (e && e.line ? " (строка " + e.line + ")" : "")));
    }
}

// ------------------------------------------------------------------ помощники
function ubur_seq(id) {
    for (var i = 0; i < app.project.sequences.numSequences; i++)
        if (app.project.sequences[i].sequenceID === id) return app.project.sequences[i];
    return null;
}

function ubur_ids() {
    var r = {};
    for (var i = 0; i < app.project.sequences.numSequences; i++) r[app.project.sequences[i].sequenceID] = true;
    return r;
}

// Сделать секвенцию активной: резать Premiere умеет только в активной, а человек мог щёлкнуть по другой вкладке
function ubur_show(id) {
    var s = ubur_seq(id);
    if (!s) throw "секвенции больше нет в проекте";
    var a = app.project.activeSequence;
    if (!a || a.sequenceID !== id) {
        app.project.openSequence(id);
        app.project.activeSequence = s;
    }
    return s;
}

function ubur_name(base, ignoreId) {
    var names = {}, n = 2, name = base;
    for (var i = 0; i < app.project.sequences.numSequences; i++)
        if (app.project.sequences[i].sequenceID !== ignoreId) names["_" + app.project.sequences[i].name] = true;
    while (names["_" + name]) name = base + " " + (n++);
    return name;
}

function ubur_sourceOf(item) {
    if (!item) return null;
    var same = null, count = 0;
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var s = app.project.sequences[i];
        try { if (s.projectItem && s.projectItem.nodeId === item.nodeId) return s; } catch (e) {}
        if (s.name === item.name) { same = s; count++; }
    }
    return count === 1 ? same : null;
}

/* Новая секвенция, где src лежит одним клипом целиком. Если на исходной стоят отметки входа и выхода, Premiere вкладывает только
   кусок между ними, поэтому на это время отметки снимаем, а потом возвращаем. И проверяем, что легло всё. */
function ubur_nest(src, name) {
    var item = src.projectItem, marks = null, s = null, before = ubur_ids(), i, k, c, whole = Number(src.end), clip, was = null;
    for (k = 0; k < 2 && !clip; k++) {
        try {
            if (k === 0) { try { was = [item.getInPoint().ticks, item.getOutPoint().ticks]; } catch (e0) {} item.clearInPoint(); item.clearOutPoint(); }
            else { marks = [src.getInPoint(), src.getOutPoint()]; src.setInPoint(0); src.setOutPoint(whole / UBUR_TPS); }
        } catch (e) {}
        s = app.project.createNewSequenceFromClips(name, [item], app.project.getInsertionBin());
        if (!s || before[s.sequenceID]) {
            s = null;
            for (i = 0; i < app.project.sequences.numSequences; i++)
                if (!before[app.project.sequences[i].sequenceID]) s = app.project.sequences[i];
        }
        if (marks) { try { src.setInPoint(Number(marks[0])); src.setOutPoint(Number(marks[1])); } catch (e2) {} }
        c = s && s.videoTracks.numTracks ? s.videoTracks[0].clips : null;
        if (c && c.numItems && Number(c[0].start.ticks) < UBUR_TPS && Number(c[0].end.ticks) - Number(c[0].start.ticks) > 0.97 * whole) clip = c[0];
        else if (s) { app.project.deleteSequence(s); s = null; }
    }
    if (was && Number(was[1]) - Number(was[0]) < 0.97 * whole) { try { item.setInPoint(was[0], 4); item.setOutPoint(was[1], 4); } catch (e3) {} }
    return s;
}

function ubur_clone(src) {
    var before = ubur_ids();
    src.clone();
    for (var i = 0; i < app.project.sequences.numSequences; i++)
        if (!before[app.project.sequences[i].sequenceID]) return app.project.sequences[i];
    return null;
}

function ubur_at(ticks) { var t = new Time(); t.ticks = String(ticks); return t; }

function ubur_is(clip, item) { try { return !!clip.projectItem && clip.projectItem.nodeId === item.nodeId; } catch (e) { return false; } }

// Перечень звука секвенции: что, на какой дорожке и где лежит
function ubur_sound(s) {
    var r = [], a, c, clips;
    for (a = 0; a < s.audioTracks.numTracks; a++) {
        clips = s.audioTracks[a].clips;
        for (c = 0; c < clips.numItems; c++) r.push([a, clips[c].name, clips[c].start.ticks, clips[c].end.ticks, clips[c].inPoint.ticks].join("|"));
    }
    return r.join("\n");
}

/* Мультикам, под которым остаются все звуковые дорожки. Если просто вложить секвенцию, Premiere сведёт её звук в одну дорожку.
   Поэтому берём копию исходной, убираем из неё картинку и кладём сверху исходную мультикам-клипом, а её сведённый звук удаляем.
   Premiere разных версий кладёт клип по-своему, поэтому после каждого шага сверяем звук с исходным. Вторая попытка осторожнее:
   клип ложится за концом записи, где задеть нечего, и потом сдвигается в начало. */
function ubur_over(src, name, why) {
    var item = src.projectItem, whole = Number(src.end), frame = Number(src.timebase), want = ubur_sound(src), was = null;
    var k, s, v, a, c, n, q, at, clips, nest, step, marks = null, good = null;
    if (!want) { why.push("в исходной нет звука"); return null; }
    try { was = [item.getInPoint().ticks, item.getOutPoint().ticks]; } catch (e) {}
    for (k = 0; k < 2 && !good; k++) {
        s = null; step = "копия";
        try {
            s = ubur_clone(src);
            if (!s) throw "нет копии";
            s.name = name;
            ubur_show(s.sequenceID);
            step = "картинка";
            if (k) {
                for (v = 0; v < s.videoTracks.numTracks; v++)
                    for (c = 0; c < s.videoTracks[v].clips.numItems; c++) s.videoTracks[v].clips[c].setSelected(true, false);
                s.unlinkSelection();
            }
            for (v = 0; v < s.videoTracks.numTracks; v++) {
                clips = s.videoTracks[v].clips;
                for (c = clips.numItems - 1; c >= 0; c--) clips[c].remove(false, false);
                if (clips.numItems) throw "не убралась";
            }
            if (ubur_sound(s) !== want) throw "вместе с ней ушёл звук";
            step = "вложение";
            n = s.audioTracks.numTracks;
            app.enableQE();
            try { qe.project.getActiveSequence().addTracks(0, 0, 1, 1, n); } catch (e1) {}
            try { item.clearInPoint(); item.clearOutPoint(); } catch (e2) {}
            at = k ? (Math.ceil(whole / frame) + Math.round(UBUR_TPS / frame)) * frame : 0;
            if (k) { try { marks = [src.getInPoint(), src.getOutPoint()]; src.setInPoint(0); src.setOutPoint(whole / UBUR_TPS); } catch (e8) {} }
            try { s.overwriteClip(item, ubur_at(at), 0, s.audioTracks.numTracks > n ? n : 0); }
            finally { if (marks) { try { src.setInPoint(Number(marks[0])); src.setOutPoint(Number(marks[1])); } catch (e9) {} marks = null; } }
            for (a = 0; a < s.audioTracks.numTracks; a++) {
                clips = s.audioTracks[a].clips;
                for (c = clips.numItems - 1; c >= 0; c--) if (ubur_is(clips[c], item)) clips[c].remove(false, false);
            }
            nest = s.videoTracks[0].clips;
            if (nest.numItems !== 1 || !ubur_is(nest[0], item)) throw "не легло на V1";
            if (k) nest[0].move(ubur_at(-at));
            nest = s.videoTracks[0].clips[0];
            if (Math.abs(Number(nest.start.ticks)) > frame / 2 || Number(nest.end.ticks) < 0.97 * whole) throw "легло не целиком";
            if (ubur_sound(s) !== want) throw "задело звук";
            step = "пустые дорожки";
            q = qe.project.getActiveSequence();
            try { q.removeEmptyVideoTracks(); } catch (e3) {}
            if (s.audioTracks.numTracks > n) { try { q.removeEmptyAudioTracks(); } catch (e4) {} }
            nest = s.videoTracks[0].clips;
            if (nest.numItems !== 1 || !ubur_is(nest[0], item)) throw "пропало вложение";
            good = s;
        } catch (e5) {
            why.push((k + 1) + ": " + step + " — " + String(e5));
            if (s) { try { ubur_show(src.sequenceID); app.project.deleteSequence(s); } catch (e6) {} }
        }
    }
    if (was && Number(was[1]) - Number(was[0]) < 0.97 * whole) { try { item.setInPoint(was[0], 4); item.setOutPoint(was[1], 4); } catch (e7) {} }
    return good;
}

function ubur_nested(clip) {
    var it = clip.projectItem;
    if (!it) return 0;
    try { if (it.isMulticamClip()) return 2; } catch (e) {}
    try { if (it.isSequence()) return 1; } catch (e2) {}
    return 0;
}

/* Монтаж мультикама — это секвенция, где картинка целиком из кусков одной и той же исходной секвенции.
   Тогда камеры и микрофоны лежат внутри исходной, её и надо слушать. */
function ubur_multicam(seq) {
    var best = null, total = Number(seq.end);
    for (var v = 0; v < seq.videoTracks.numTracks; v++) {
        var clips = seq.videoTracks[v].clips, by = {}, k;
        for (var c = 0; c < clips.numItems; c++) {
            var clip = clips[c], kind = ubur_nested(clip);
            if (!kind) continue;
            var key = clip.projectItem.nodeId;
            if (!by[key]) by[key] = { item: clip.projectItem, multicam: false, parts: [], sum: 0, track: v };
            by[key].multicam = by[key].multicam || kind === 2;
            by[key].parts.push({ start: clip.start.ticks, end: clip.end.ticks, "in": clip.inPoint.ticks });
            by[key].sum += Number(clip.end.ticks) - Number(clip.start.ticks);
        }
        for (k in by) if (by.hasOwnProperty(k) && by[k].sum > total * 0.5 && (!best || by[k].sum > best.sum)) best = by[k];
    }
    if (!best) return null;
    var src = ubur_sourceOf(best.item);
    if (!src) return { name: best.item.name, missing: true };
    if (src.sequenceID === seq.sequenceID) return null;
    return { id: src.sequenceID, name: src.name, zero: src.zeroPoint || "0", multicam: best.multicam, track: best.track, parts: best.parts,
             whole: ubur_whole(seq, src, best.item), mixed: ubur_mixed(seq, src, best.item) };
}

// На таймлайне только вложение целиком, без резов и эффектов — тогда его можно собрать заново с отдельными дорожками звука
function ubur_whole(seq, src, item) {
    var v, c, a, clips, n = 0, clip = null, sec = UBUR_TPS;
    for (v = 0; v < seq.videoTracks.numTracks; v++) {
        clips = seq.videoTracks[v].clips;
        for (c = 0; c < clips.numItems; c++) { n++; clip = clips[c]; }
    }
    if (n !== 1 || !ubur_is(clip, item) || clip.disabled) return false;
    if (Number(clip.start.ticks) !== 0 || Math.abs(Number(clip.end.ticks) - Number(src.end)) > sec) return false;
    if (Number(clip.inPoint.ticks) !== 0 && Number(clip.inPoint.ticks) !== Number(src.zeroPoint || 0)) return false;
    try { if (clip.components.numItems > 2) return false; } catch (e) {}
    for (a = 0; a < seq.audioTracks.numTracks; a++) {
        clips = seq.audioTracks[a].clips;
        for (c = 0; c < clips.numItems; c++) if (!ubur_is(clips[c], item)) return false;
    }
    return true;
}

// Звук на таймлайне — сведённый звук вложения, а внутри дорожек больше одной
function ubur_mixed(seq, src, item) {
    var a, c, clips, inner = 0, same = false;
    for (a = 0; a < src.audioTracks.numTracks; a++) if (src.audioTracks[a].clips.numItems) inner++;
    for (a = 0; a < seq.audioTracks.numTracks && !same; a++) {
        clips = seq.audioTracks[a].clips;
        for (c = 0; c < clips.numItems && !same; c++) same = ubur_is(clips[c], item);
    }
    return same && inner > 1;
}

// Что потеряется при обмене через XML: эффекты на клипах, титры, корректирующие слои
function ubur_fragile(seq) {
    var fx = 0, titles = 0;
    for (var v = 0; v < seq.videoTracks.numTracks; v++) {
        var clips = seq.videoTracks[v].clips, n = clips.numItems, step = Math.max(1, Math.floor(n / 6));
        for (var c = 0; c < n; c += step) {
            var clip = clips[c], it = clip.projectItem, media = "";
            try { media = it ? it.getMediaPath() : ""; } catch (e) {}
            var title = !it;
            try { title = title || clip.isMGT(); } catch (e2) {}
            try { title = title || clip.isAdjustmentLayer(); } catch (e3) {}
            if (title && !media) { titles++; continue; }
            try { if (clip.components.numItems > 2) fx++; } catch (e4) {}
        }
    }
    return { effects: fx, titles: titles };
}

function ubur_settings(seq) {
    var m = ubur_mem.sets[seq.sequenceID];
    if (!m) {                                            // getSettings — медленный, спрашиваем один раз
        var s = seq.getSettings();
        m = ubur_mem.sets[seq.sequenceID] = { rate: s.videoFrameRate, format: s.videoDisplayFormat, frame: Number(seq.timebase), zero: Number(seq.zeroPoint || 0) };
    }
    return m;
}

function ubur_tc(seq, ticks, how) {
    var m = ubur_settings(seq), t = new Time();
    if (how % 2) ticks += m.zero;
    if (how < 2) {
        t.ticks = String(ticks);
        return t.getFormatted(m.rate, m.format);
    }
    var fps = Math.round(UBUR_TPS / m.frame), f = Math.round(ticks / m.frame), s = Math.floor(f / fps);
    var z = function (n) { return (n < 10 ? "0" : "") + n; };
    return z(Math.floor(s / 3600)) + ":" + z(Math.floor(s / 60) % 60) + ":" + z(s % 60) + ":" + z(f % fps);
}

function ubur_starts(track, frame) {
    var r = {}, clips = track.clips;
    for (var c = 0; c < clips.numItems; c++) r["_" + Math.round(Number(clips[c].start.ticks) / frame)] = true;
    return r;
}

function ubur_files(item, out, depth) {
    if (out.length >= 300 || depth > 8) return;
    var i, path = "";
    if (item.type === ProjectItemType.BIN || item.type === ProjectItemType.ROOT) {
        for (i = 0; i < item.children.numItems; i++) ubur_files(item.children[i], out, depth + 1);
        return;
    }
    try { path = item.getMediaPath(); } catch (e) {}
    if (path) out.push({ path: path, name: item.name });
}

// ------------------------------------------------------------------ команды панели
var ubur_do = {
    about: function () {
        return { ok: true, version: app.version, build: String(app.build || "") };
    },

    // Лёгкий вопрос раз в пару секунд: какая секвенция открыта
    active: function () {
        var s = app.project ? app.project.activeSequence : null;
        return { ok: true, id: s ? s.sequenceID : "", name: s ? s.name : "", end: s ? String(s.end) : "", project: app.project ? app.project.path || "" : "" };
    },

    info: function () {
        var s = app.project ? app.project.activeSequence : null;
        if (!s) return ubur_fail("Откройте на таймлайне секвенцию с камерами и микрофонами.");
        var mc = ubur_multicam(s), fr = ubur_fragile(s), path = app.project.path || "";
        return { ok: true, id: s.sequenceID, name: s.name, end: String(s.end), frame: String(s.timebase), v: s.videoTracks.numTracks, a: s.audioTracks.numTracks,
                 project: path, file: /\.prproj$/i.test(path), multicam: mc, effects: fr.effects, titles: fr.titles };
    },

    xml: function (p) {
        var s = ubur_seq(p.id);
        if (!s) return ubur_fail("Секвенция не нашлась в проекте.");
        s.exportAsFinalCutProXML(p.path, 1);
        var f = new File(p.path);
        if (!f.exists) return ubur_fail("Premiere не записал XML секвенции.");
        return { ok: true, path: p.path };
    },

    "import": function (p) {
        var before = ubur_ids(), fresh = [], s = null;
        app.project.importFiles([p.path], true, app.project.getInsertionBin(), false);
        for (var i = 0; i < app.project.sequences.numSequences; i++)
            if (!before[app.project.sequences[i].sequenceID]) fresh.push(app.project.sequences[i]);
        for (var k = 0; k < fresh.length; k++) if (fresh[k].name === p.name) s = fresh[k];
        if (!s && fresh.length) s = fresh[fresh.length - 1];
        if (!s) return ubur_fail("Premiere не открыл готовый монтаж. Попробуйте ещё раз или импортируйте файл вручную: " + p.path);
        var name = ubur_name(p.name, s.sequenceID);
        if (s.name !== name) s.name = name;
        ubur_show(s.sequenceID);
        return { ok: true, id: s.sequenceID, name: s.name };
    },

    // Копия секвенции (nest — новая секвенция, где исходная лежит одним мультикам-клипом, а под ним все её дорожки звука)
    copy: function (p) {
        var src = ubur_show(p.id), before = ubur_ids(), s = null, name = ubur_name(p.name), why = [], split = false;
        if (p.save) { try { app.project.save(); } catch (e) {} }
        if (p.nest) {
            s = ubur_over(src, name, why);
            split = !!s;
            if (!s) s = ubur_nest(src, name);
            if (!s) return ubur_fail("Premiere вложил в мультикам не всю запись. Снимите в исходной секвенции отметки входа и выхода (правой кнопкой по линейке → «Очистить вход и выход») и повторите. Исходная не тронута.");
        } else {
            src.clone();
        }
        if (!s || before[s.sequenceID]) {
            s = null;
            for (var i = 0; i < app.project.sequences.numSequences; i++)
                if (!before[app.project.sequences[i].sequenceID]) s = app.project.sequences[i];
        }
        if (!s || s.sequenceID === src.sequenceID) return ubur_fail("Premiere не сделал копию секвенции. Исходная не тронута.");
        if (s.name !== name) s.name = name;
        ubur_show(s.sequenceID);
        app.enableQE();
        var q = qe.project.getActiveSequence();
        if (!q || q.name !== name) return ubur_fail("Не получилось перейти к копии секвенции. Исходная не тронута.");
        return { ok: true, id: s.sequenceID, name: name, split: split, why: why.join("; "), zero: String(src.zeroPoint || "0"), sound: s.audioTracks.numTracks };
    },

    // Включить мультикам на вложенных клипах дорожки (до разрезания — куски унаследуют)
    angleOn: function (p) {
        var s = ubur_show(p.id);
        app.enableQE();
        var qt = qe.project.getActiveSequence().getVideoTrackAt(p.track), on = 0, off = 0, clips = s.videoTracks[p.track].clips, parts = [];
        for (var i = 0; i < qt.numItems; i++) {
            var it = qt.getItemAt(i);
            if (!it || it.type === "Empty") continue;
            try { if (!it.multicamEnabled && it.canDoMulticam()) it.setMulticam(true); } catch (e) {}
            var yes = false;
            try { yes = !!it.multicamEnabled; } catch (e2) {}
            if (yes) on++; else off++;
        }
        for (var c = 0; c < clips.numItems; c++)
            if (ubur_nested(clips[c])) parts.push({ start: clips[c].start.ticks, end: clips[c].end.ticks, "in": clips[c].inPoint.ticks });
        return { ok: true, on: on, off: off, parts: parts, frame: String(s.timebase) };
    },

    /* Разрезать дорожку в моменты at (тики). Премьера разных версий понимает время реза по-своему, а иногда молча не режет,
       поэтому первый рез — пристрелка, и после каждой порции проверяем, что склейки действительно появились. */
    cut: function (p) {
        var s = ubur_show(p.id), m = ubur_settings(s), track = s.videoTracks[p.track], i, h, miss = [];
        app.enableQE();
        var qt = qe.project.getActiveSequence().getVideoTrackAt(p.track), at = p.at, from = 0;
        if (ubur_mem.how === null && at.length) {
            for (h = 0; h < 4 && ubur_mem.how === null; h++) {
                try { qt.razor(ubur_tc(s, Number(at[0]), h)); } catch (e) { continue; }
                if (ubur_starts(track, m.frame)["_" + Math.round(Number(at[0]) / m.frame)]) ubur_mem.how = h;
            }
            if (ubur_mem.how === null) return { ok: true, razor: false, cut: 0, miss: at.length };
            from = 1;
        }
        for (i = from; i < at.length; i++) qt.razor(ubur_tc(s, Number(at[i]), ubur_mem.how));
        var have = ubur_starts(track, m.frame);
        for (i = 0; i < at.length; i++) if (!have["_" + Math.round(Number(at[i]) / m.frame)]) miss.push(at[i]);
        if (miss.length && miss.length < at.length) {          // единичный промах — ещё раз
            for (i = 0; i < miss.length; i++) qt.razor(ubur_tc(s, Number(miss[i]), ubur_mem.how));
            have = ubur_starts(track, m.frame);
            h = 0;
            for (i = 0; i < miss.length; i++) if (!have["_" + Math.round(Number(miss[i]) / m.frame)]) h++;
            return { ok: true, razor: true, cut: at.length - h, miss: h };
        }
        return { ok: true, razor: miss.length === 0, cut: at.length - miss.length, miss: miss.length };
    },

    // Слои: на дорожке остаются включёнными только куски, где эта камера в эфире. segs — [начало, конец] в тиках по порядку.
    // Что человек выключил сам, не включаем.
    layer: function (p) {
        var s = ubur_show(p.id), clips = s.videoTracks[p.track].clips, j = 0, on = 0, off = 0;
        for (var c = 0; c < clips.numItems; c++) {
            var mid = (Number(clips[c].start.ticks) + Number(clips[c].end.ticks)) / 2;
            while (j < p.segs.length && Number(p.segs[j][1]) <= mid) j++;
            var live = j < p.segs.length && Number(p.segs[j][0]) <= mid;
            if (!live && !clips[c].disabled) clips[c].disabled = true;
            if (live) on++; else off++;
        }
        return { ok: true, on: on, off: off };
    },

    // Лёгкий наезд: масштаб × k на кусках, в которые попадают моменты at ([тики, k])
    zoom: function (p) {
        var s = ubur_show(p.id), clips = s.videoTracks[p.track].clips, j = 0, n = 0;
        for (var c = 0; c < clips.numItems && j < p.at.length; c++) {
            var a = Number(clips[c].start.ticks), b = Number(clips[c].end.ticks);
            while (j < p.at.length && Number(p.at[j][0]) < a) j++;
            if (j >= p.at.length || Number(p.at[j][0]) >= b) continue;
            var cs = clips[c].components;
            for (var i = 0; i < cs.numItems; i++)
                if (cs[i].matchName === "AE.ADBE Motion") {
                    var prop = cs[i].properties[1];
                    if (!prop.isTimeVarying()) { prop.setValue(prop.getValue() * p.at[j][1], true); n++; }
                }
        }
        return { ok: true, done: n };
    },

    /* Подменить открытый проект файлом fresh, где уже вписаны ракурсы.
       Закрывать последний открытый проект нельзя: Premiere вместе с ним выгружает панели, и открыть проект обратно уже некому.
       Поэтому сначала открываем новый файл рядом с прежним проектом, проверяем, и только потом закрываем прежний.
       Всё — одним вызовом: он дойдёт до конца, даже если Premiere перезагрузит панель посередине. */
    swap: function (p) {
        var main = null, i, fresh, freshPath, ok = false, file = new File(p.path), src = new File(p.fresh);
        ubur_mem.sets = {};
        for (i = 0; i < app.projects.numProjects; i++) if (app.projects[i].path === p.path) main = app.projects[i];
        if (!main) return ubur_fail("Проект уже закрыт или переименован.");
        app.openDocument(p.fresh, true, true, true, true);
        fresh = app.project;
        if (!fresh || fresh.path === p.path) return ubur_fail("Premiere не открыл проект с новыми ракурсами. Ваш проект не тронут.");
        freshPath = fresh.path;
        if (!ubur_seq(p.id)) {
            fresh.closeDocument(0, 0);
            return ubur_fail("В проекте с новыми ракурсами не нашлась секвенция. Ваш проект не тронут.");
        }
        main.closeDocument(0, 0);
        ok = src.copy(p.path);
        file = new File(p.path);
        if (!ok || !file.exists || file.length !== src.length) {
            if (p.backup) new File(p.backup).copy(p.path);
            return { ok: false, keep: true, error: "Не получилось записать файл проекта. Готовый монтаж открыт как отдельный проект: " + freshPath };
        }
        app.openDocument(p.path, true, true, true, true);
        if (!app.project || app.project.path === freshPath)
            return { ok: false, keep: true, error: "Premiere не открыл проект обратно. Готовый монтаж открыт как отдельный проект: " + freshPath };
        for (i = app.projects.numProjects - 1; i >= 0; i--) if (app.projects[i].path === freshPath) { app.projects[i].closeDocument(0, 0); break; }
        try { src.remove(); } catch (e) {}
        var s = ubur_seq(p.id);
        if (s) { app.project.openSequence(s.sequenceID); app.project.activeSequence = s; }
        return { ok: true, found: !!s, name: s ? s.name : "", path: app.project.path };
    },

    // Есть ли в открытом проекте такая секвенция
    has: function (p) {
        var s = app.project ? ubur_seq(p.id) : null;
        return { ok: true, found: !!s, project: app.project ? app.project.path || "" : "" };
    },

    marks: function (p) {
        var s = ubur_seq(p.id), n = 0;
        if (!s) return ubur_fail("Секвенция не нашлась.");
        for (var i = 0; i < p.list.length; i++) {
            var d = p.list[i], m = s.markers.createMarker(d[0]);
            m.name = d[2];
            m.comments = "uBur";
            if (d[1] > d[0]) m.end = d[1];
            try { m.setColorByIndex(d[3]); } catch (e) {}
            n++;
        }
        return { ok: true, done: n };
    },

    // Раскрасить маркеры, пришедшие из XML
    paint: function (p) {
        var s = ubur_seq(p.id), n = 0, m = s ? s.markers.getFirstMarker() : null;
        while (m && n < 2000) {
            if (String(m.comments) === "uBur") {
                var c = String(m.name).charAt(0);
                try { m.setColorByIndex(c === "★" ? 4 : c === "✂" ? 1 : 3); } catch (e) {}
            }
            n++;
            m = s.markers.getNextMarker(m);
        }
        return { ok: true, done: n };
    },

    go: function (p) {
        var s = ubur_show(p.id);
        s.setPlayerPosition(String(Math.round(p.t * UBUR_TPS)));
        return { ok: true };
    },

    show: function (p) { ubur_show(p.id); return { ok: true }; },

    // Отмена: удаляем только то, что создал uBur, — номер секвенции приходит от него же
    remove: function (p) {
        var s = ubur_seq(p.id), back = p.back ? ubur_seq(p.back) : null;
        if (back) ubur_show(p.back);
        if (!s) return { ok: true, gone: true };
        if (!app.project.deleteSequence(s)) return ubur_fail("Premiere не удалил секвенцию. Удалите её в окне проекта.");
        return { ok: true };
    },

    save: function () { app.project.save(); return { ok: true, path: app.project.path }; },

    // Окно выбора папки от самого Premiere
    folder: function (p) {
        var f = Folder.selectDialog(p.title || "");
        return { ok: true, path: f ? f.fsName : "" };
    },

    // Что выделено в окне проекта: файлы для синхронизации
    picked: function () {
        var sel = null, out = [];
        try { sel = app.getCurrentProjectViewSelection(); } catch (e) {}
        if (sel) for (var i = 0; i < sel.length; i++) ubur_files(sel[i], out, 0);
        return { ok: true, files: out };
    }
};
