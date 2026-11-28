// Viro — ExtendScript (выполняется внутри Premiere Pro)
// В ExtendScript Premiere нет JSON, поэтому строки собираем вручную.

function vi_q(s) {
    s = String(s);
    return '"' + s.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\r/g, "\\r").replace(/\n/g, "\\n") + '"';
}
function vi_err(e) { return '{"ok":false,"error":' + vi_q(e.toString ? e.toString() : e) + '}'; }

function vi_info() {
    try {
        var seq = app.project.activeSequence;
        if (!seq) return '{"ok":false,"error":"Нет активной секвенции. Откройте секвенцию на таймлайне."}';
        return '{"ok":true,"name":' + vi_q(seq.name) + ',"id":' + vi_q(seq.sequenceID) +
            ',"v":' + seq.videoTracks.numTracks + ',"a":' + seq.audioTracks.numTracks +
            ',"project":' + vi_q(app.project.path || "") + '}';
    } catch (e) { return vi_err(e); }
}

function vi_exportSeq(seq, path) {
    var parent = new File(path).parent;
    if (parent && !parent.exists) parent.create();
    seq.exportAsFinalCutProXML(path, 1); // 1 = без диалогов
    var f = new File(path);
    if (!f.exists) throw "Premiere не записал XML";
    return f.fsName;
}

function vi_export(path) {
    try {
        var seq = app.project.activeSequence;
        if (!seq) return '{"ok":false,"error":"Нет активной секвенции"}';
        return '{"ok":true,"path":' + vi_q(vi_exportSeq(seq, path)) + '}';
    } catch (e) { return vi_err(e); }
}

function vi_seqIds() {
    var ids = {};
    for (var i = 0; i < app.project.sequences.numSequences; i++) ids[app.project.sequences[i].sequenceID] = true;
    return ids;
}

function vi_import(path) {
    try {
        var before = vi_seqIds();
        var ok = app.project.importFiles([path], true, app.project.getInsertionBin(), false);
        var opened = "";
        for (var i = app.project.sequences.numSequences - 1; i >= 0; i--) {
            var s = app.project.sequences[i];
            if (!before[s.sequenceID]) { app.project.openSequence(s.sequenceID); opened = s.name; break; }
        }
        return '{"ok":true,"imported":' + (ok ? "true" : "false") + ',"opened":' + vi_q(opened) + '}';
    } catch (e) { return vi_err(e); }
}

// ------------------------------------------------------------------ Мультикам
function vi_isMC(ti) {
    try { return ti.projectItem && ti.projectItem.isMulticamClip(); } catch (e) { return false; }
}

// Исходная секвенция для клипа на таймлайне (мультикам или вложение)
function vi_seqFor(pi) {
    if (!pi) return null;
    var byName = null;
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        var s = app.project.sequences[i];
        try { if (s.projectItem && s.projectItem.nodeId === pi.nodeId) return s; } catch (e) {}
        if (!byName && s.name === pi.name) byName = s;
    }
    return byName;
}

// Ищем мультикам-клип: выделенный → мультикам → любое вложение (V1 первым)
function vi_mcFind() {
    var seq = app.project.activeSequence;
    var tests = [
        function (ti) { return ti.isSelected() && (vi_isMC(ti) || vi_seqFor(ti.projectItem)); },
        function (ti) { return vi_isMC(ti); },
        function (ti) { return vi_seqFor(ti.projectItem) !== null; }
    ];
    for (var k = 0; k < tests.length; k++) {
        for (var t = 0; t < seq.videoTracks.numTracks; t++) {
            var clips = seq.videoTracks[t].clips;
            for (var c = 0; c < clips.numItems; c++) {
                var ti = clips[c], ok = false;
                try { ok = tests[k](ti); } catch (e) { ok = false; }
                if (ok) return { item: ti, track: t };
            }
        }
    }
    return null;
}

function vi_diag() {
    var seq = app.project.activeSequence, out = [];
    for (var t = 0; t < seq.videoTracks.numTracks; t++) {
        var clips = seq.videoTracks[t].clips;
        for (var c = 0; c < clips.numItems && c < 3; c++) {
            var ti = clips[c], pi = ti.projectItem, mc = "?", sq = "?";
            try { mc = pi.isMulticamClip(); } catch (e) {}
            try { sq = pi.isSequence(); } catch (e) {}
            out.push("V" + (t + 1) + ": " + ti.name + " [type " + (pi ? pi.type : "-") + ", multicam " + mc + ", sequence " + sq + "]");
        }
    }
    var names = [];
    for (var i = 0; i < app.project.sequences.numSequences && i < 12; i++) names.push(app.project.sequences[i].name);
    return out.join("; ") + " | секвенции: " + names.join(", ");
}

function vi_mcInfo(exportPath) {
    try {
        var seq = app.project.activeSequence;
        if (!seq) return '{"ok":false,"error":"Нет активной секвенции"}';
        var f = vi_mcFind();
        if (!f) return '{"ok":false,"error":' + vi_q("На таймлайне не найден мультикам-клип. Диагностика: " + vi_diag()) + '}';
        var pi = f.item.projectItem, src = vi_seqFor(pi);
        if (!src) return '{"ok":false,"error":' + vi_q("Не найдена исходная мультикам-секвенция. Диагностика: " + vi_diag()) + '}';
        var path = vi_exportSeq(src, exportPath);
        var clips = seq.videoTracks[f.track].clips, parts = [];
        for (var c = 0; c < clips.numItems; c++) {
            var ti = clips[c];
            var same = false;
            try { same = ti.projectItem && ti.projectItem.nodeId === pi.nodeId; } catch (e) {}
            if (same)
                parts.push('{"start":' + ti.start.seconds + ',"end":' + ti.end.seconds + ',"in":' + ti.inPoint.seconds + '}');
        }
        var fr = seq.getSettings().videoFrameRate.seconds;
        return '{"ok":true,"path":' + vi_q(path) + ',"track":' + f.track + ',"source":' + vi_q(src.name) +
            ',"multicam":' + (vi_isMC(f.item) ? "true" : "false") +
            ',"frame":' + fr + ',"seq":' + vi_q(seq.name) + ',"seqId":' + vi_q(seq.sequenceID) +
            ',"parts":[' + parts.join(",") + ']}';
    } catch (e) { return vi_err(e); }
}

function vi_backup() {
    try {
        var seq = app.project.activeSequence;
        var id = seq.sequenceID;
        seq.clone();
        // clone() может сделать копию активной — возвращаем исходную
        for (var i = 0; i < app.project.sequences.numSequences; i++)
            if (app.project.sequences[i].sequenceID === id) { app.project.openSequence(id); break; }
        return '{"ok":true}';
    } catch (e) { return vi_err(e); }
}

// Разрезать видеодорожку в моменты (секунды через запятую)
function vi_razor(trackIdx, timesCsv, seqId) {
    try {
        vi_act(seqId);
        app.enableQE();
        var seq = app.project.activeSequence;
        var st = seq.getSettings();
        var qt = qe.project.getActiveSequence().getVideoTrackAt(trackIdx);
        var times = timesCsv.split(","), n = 0;
        for (var i = 0; i < times.length; i++) {
            if (times[i] === "") continue;
            var t = new Time();
            t.seconds = parseFloat(times[i]);
            qt.razor(t.getFormatted(st.videoFrameRate, st.videoDisplayFormat));
            n++;
        }
        return '{"ok":true,"cuts":' + n + '}';
    } catch (e) { return vi_err(e); }
}

function vi_deselectAll(seq) {
    var kinds = [seq.videoTracks, seq.audioTracks];
    for (var k = 0; k < 2; k++)
        for (var t = 0; t < kinds[k].numTracks; t++) {
            var cl = kinds[k][t].clips;
            for (var c = 0; c < cl.numItems; c++) if (cl[c].isSelected()) cl[c].setSelected(false, false);
        }
}

// Выделить куски дорожки, начинающиеся в указанные моменты (секунды через запятую)
function vi_select(trackIdx, startsCsv, tol) {
    try {
        var seq = app.project.activeSequence;
        vi_deselectAll(seq);
        try {
            for (var v = 0; v < seq.videoTracks.numTracks; v++) seq.videoTracks[v].setTargeted(v === trackIdx, true);
        } catch (e1) {}
        var starts = startsCsv.split(","), clips = seq.videoTracks[trackIdx].clips, n = 0, last = null;
        for (var c = 0; c < clips.numItems; c++) {
            var s0 = clips[c].start.seconds;
            for (var i = 0; i < starts.length; i++) {
                if (starts[i] !== "" && Math.abs(s0 - parseFloat(starts[i])) <= tol) {
                    clips[c].setSelected(true, false); n++; last = clips[c]; break;
                }
            }
        }
        if (last) last.setSelected(true, true);  // обновить интерфейс
        return '{"ok":true,"selected":' + n + '}';
    } catch (e) { return vi_err(e); }
}

// Вернуть активной нужную секвенцию (Shift+3 в Premiere листает вкладки таймлайна!)
function vi_act(id) {
    if (!id) return false;
    var a = app.project.activeSequence;
    if (a && a.sequenceID === id) return false;
    app.project.openSequence(id);
    return true;
}
function vi_activate(id) {
    try { var sw = vi_act(id); return '{"ok":true,"switched":' + (sw ? "true" : "false") + '}'; }
    catch (e) { return vi_err(e); }
}

// Выделить куски, СЕРЕДИНА которых попадает в один из диапазонов "a:b,a:b" (секунды).
// Не зависит от точного совпадения кадра склейки.
function vi_selectMid(trackIdx, rangesCsv, seqId) {
    try {
        vi_act(seqId);
        var seq = app.project.activeSequence;
        vi_deselectAll(seq);
        try {
            for (var v = 0; v < seq.videoTracks.numTracks; v++) seq.videoTracks[v].setTargeted(v === trackIdx, true);
        } catch (e1) {}
        var rr = rangesCsv.split(","), R = [];
        for (var i = 0; i < rr.length; i++) {
            var ab = rr[i].split(":");
            if (ab.length === 2) R.push([parseFloat(ab[0]), parseFloat(ab[1])]);
        }
        var clips = seq.videoTracks[trackIdx].clips, n = 0, last = null;
        for (var c = 0; c < clips.numItems; c++) {
            var mid = (clips[c].start.seconds + clips[c].end.seconds) / 2;
            for (var j = 0; j < R.length; j++) {
                if (mid >= R[j][0] && mid < R[j][1]) { clips[c].setSelected(true, false); n++; last = clips[c]; break; }
            }
        }
        if (last) last.setSelected(true, true);
        return '{"ok":true,"selected":' + n + ',"total":' + clips.numItems + '}';
    } catch (e) { return vi_err(e); }
}

// Имена кусков (Premiere пишет [MC2] и т.п.) — для проверки ракурсов
function vi_names(trackIdx, seqId) {
    try {
        vi_act(seqId);
        var clips = app.project.activeSequence.videoTracks[trackIdx].clips, out = [];
        for (var c = 0; c < clips.numItems; c++)
            out.push('{"start":' + clips[c].start.seconds + ',"end":' + clips[c].end.seconds + ',"name":' + vi_q(clips[c].name) + '}');
        return '{"ok":true,"items":[' + out.join(",") + ']}';
    } catch (e) { return vi_err(e); }
}

// Маркеры: строки "t0|t1|color|name" через \n
function vi_markers(lines, seqId) {
    try {
        vi_act(seqId);
        var seq = app.project.activeSequence, n = 0, arr = lines.split("\n");
        for (var i = 0; i < arr.length; i++) {
            var p = arr[i].split("|");
            if (p.length < 4) continue;
            var m = seq.markers.createMarker(parseFloat(p[0]));
            m.name = p.slice(3).join("|");
            m.comments = "Viro";
            if (parseFloat(p[1]) > parseFloat(p[0])) m.end = parseFloat(p[1]);
            try { m.setColorByIndex(parseInt(p[2], 10)); } catch (e2) {}
            n++;
        }
        return '{"ok":true,"markers":' + n + '}';
    } catch (e) { return vi_err(e); }
}
