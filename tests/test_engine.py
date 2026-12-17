# -*- coding: utf-8 -*-
"""Движок: python -m pytest tests -q"""
import gzip
import json
import os
import re
import subprocess
import sys
import threading

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
os.environ.setdefault("UBUR_CACHE", os.path.join(HERE, ".cache"))

from ubur import media, picture, plan, project, prproj, selftest, speech, sync, timeline, voice   # noqa: E402
from ubur.timeline import TPS, Shot                                                                # noqa: E402
from ubur.voice import RATE                                                                        # noqa: E402

import make_media                                                                                  # noqa: E402


@pytest.fixture(scope="session")
def shoot(tmp_path_factory):
    d = str(tmp_path_factory.mktemp("Съёмка & тест"))
    make_media.main(d)
    return d


@pytest.fixture(scope="session")
def talk():
    mics, who = selftest.talk(60)
    return [voice._bands_of([m[None]], 1)[0] for m in mics], who


@pytest.fixture(scope="session")
def long_talk():
    mics, who = selftest.talk(120, turn=(9, 22), seed=4)
    return [voice._bands_of([m[None]], 1)[0] for m in mics], who


def cams(dur, **kw):
    return [plan.Cam(1, (0,), True, [(0, dur)]), plan.Cam(2, (0, 1), False, [(0, dur)]), plan.Cam(3, (1,), True, [(0, dur)])]


# ------------------------------------------------------------------ секвенция
def test_frame_rates(shoot):
    """Камера 50 к/с в секвенции 25 к/с: скорость 100 %, а не 200."""
    tl = timeline.load(os.path.join(shoot, "seq.xml"))
    c = tl.vtrack(2).clips[0]
    assert c.out - c.inp == 2 * (c.end - c.start)
    assert c.speed == 1.0 and abs(c.src0 - 0.4) < 1e-6 and abs(c.src1 - c.src0 - (c.t1 - c.t0)) < 1e-6
    assert os.path.isfile(c.path) and not tl.warnings


def test_paths():
    for p, u in (("/Volumes/Диск 1/Съёмка & ко/a#1.mp4", None), ("//server/share/x.mov", "file://server/share/x.mov")):
        assert timeline.url_to_path(u or timeline.path_to_url(p)) == p
    assert timeline.url_to_path("file://localhost/C%3a/%D0%92%D0%B8%D0%B4%D0%B5%D0%BE/a.mp4") == "C:/Видео/a.mp4"
    assert timeline.url_to_path("file:///D:/x%20y.mp4") == "D:/x y.mp4"


def test_write_layouts(shoot, tmp_path):
    src = os.path.join(shoot, "seq.xml")
    shots = [Shot(2, 0, 100), Shot(1, 100, 300, zoom=1.15), Shot(3, 300, 700), Shot(1, 700, 1475)]
    for layout in ("layers", "clean", "single"):
        out = str(tmp_path / f"{layout}.xml")
        timeline.write(src, out, shots, [1, 2, 3], layout=layout, markers=[(50, 60, "★ <&>")])
        tl = timeline.load(out)
        assert tl.name == "Подкаст 1 — uBur" and tl.frames == 1475
        live = sorted((c.start, c.end) for t in tl.video for c in t.clips if c.enabled)
        assert live == [(0, 100), (100, 300), (300, 700), (700, 1475)]
        assert len(tl.video) == (1 if layout == "single" else 3)
        for t in tl.video:
            for c in t.clips:
                assert abs(c.src0 - c.t0 - 0.4) < 1e-6 and c.path and os.path.isfile(c.path)      # время и ссылки на файлы целы
        xml = open(out, encoding="utf-8").read()
        assert "115.00" in xml and "★ &lt;&amp;&gt;" in xml and len(re.findall(r"<file id=\"[^\"]+\">", xml)) == 5


def test_remove_pauses(shoot, tmp_path):
    out = str(tmp_path / "cut.xml")
    timeline.write(os.path.join(shoot, "seq.xml"), out, [Shot(1, 0, 600), Shot(3, 600, 1475)], [1, 2, 3], layout="single", remove=[(100, 150), (590, 640)])
    tl = timeline.load(out)
    assert tl.frames == 1375
    for f in range(0, 1375, 7):                                          # картинка и звук сдвинуты одинаково
        at = [c.src0 + f / 25 - c.t0 for t in tl.video + tl.audio for c in t.clips if c.start <= f < c.end]
        assert len(at) == 3 and max(at) - min(at) < 1e-6


def test_stereo_pairs_stay_linked(shoot, tmp_path):
    """Видео пересобрано, а левый и правый каналы по-прежнему одна стереодорожка."""
    s = open(os.path.join(shoot, "seq.xml"), encoding="utf-8").read()
    def link(i, kind, t):
        return f"<link><linkclipref>clipitem-{i}</linkclipref><mediatype>{kind}</mediatype><trackindex>{t}</trackindex><clipindex>1</clipindex></link>"
    group = link(1, "video", 1) + link(4, "audio", 1) + link(5, "audio", 2)
    s = re.sub(r"(<clipitem id=\"clipitem-[145]\">.*?)</clipitem>", lambda m: m.group(1) + group + "<labels/></clipitem>", s, flags=re.S)
    s = s.replace('<track currentExplodedTrackIndex="0" totalExplodedTrackCount="1">', '<track currentExplodedTrackIndex="0" totalExplodedTrackCount="2">', 1)
    s = s.replace('<track currentExplodedTrackIndex="0" totalExplodedTrackCount="1">', '<track currentExplodedTrackIndex="1" totalExplodedTrackCount="2">', 1)
    src, out = str(tmp_path / "in.xml"), str(tmp_path / "out.xml")
    open(src, "w", encoding="utf-8").write(s)
    assert [a.id for a in timeline.load(src).audio] == ["A1·L", "A1·R"]
    for cut, n in (((), 1), (((100, 150), (400, 420)), 3)):
        timeline.write(src, out, [Shot(1, 0, 700), Shot(3, 700, 1475)], [1, 2, 3], remove=cut)
        tl = timeline.load(out)
        ids = {c.elem.get("id"): (k, i, c) for k, t in enumerate(tl.audio, 1) for i, c in enumerate(t.clips, 1)}
        assert len(ids) == 2 * n and not any(c.elem.findall("link") for t in tl.video for c in t.clips)
        for k, i, c in ids.values():
            got = [(x.findtext("linkclipref"), int(x.findtext("trackindex")), int(x.findtext("clipindex"))) for x in c.elem.findall("link")]
            assert len(got) == 2 and all(ids[r][:2] == (a, b) for r, a, b in got)
            assert {ids[r][2].start for r, _, _ in got} == {c.start}


def test_bad_xml(tmp_path):
    p = tmp_path / "x.xml"
    p.write_text("<xmeml><sequence>", encoding="utf-8")
    with pytest.raises(timeline.TimelineError):
        timeline.load(str(p))
    p.write_text("<xmeml></xmeml>", encoding="utf-8")
    for bad in (str(p), str(tmp_path / "нет такого.xml")):
        with pytest.raises(timeline.TimelineError):
            timeline.load(bad)


# ------------------------------------------------------------------ голоса
def test_who_speaks(talk):
    lv, who = talk
    assert [r.role for r in voice.mic_roles(lv)] == ["voice", "voice"]
    v = voice.separate(lv)
    n = min(len(who), v.on.shape[1])
    m = (who[:n] >= 0) & (v.main[:n] >= 0)
    assert (v.main[:n][m] == who[:n][m]).mean() > 0.97
    on = v.on[:, :n]
    assert sum((on[k] & (who[:n] == k)).sum() for k in (0, 1)) / (who[:n] >= 0).sum() > 0.93


def test_mic_roles(talk):
    lv, _ = talk
    room = 10 * np.log10(10 ** (lv[0] / 10) * 0.2 + 10 ** (lv[1] / 10) * 0.28 + 1e-9)
    off = np.full_like(lv[0], -100.0)
    r = voice.mic_roles([lv[0], lv[0] - 6, lv[1], off])
    assert [x.role for x in r].count("voice") == 2 and r[3].role == "silent"
    assert {x.role for x in r[:2]} == {"voice", "same"}
    r = voice.mic_roles([lv[0], lv[1], room])
    assert [x.role for x in r] == ["voice", "voice", "room"]


def test_one_mic(talk):
    lv, who = talk
    v = project._split_one(10 * np.log10(10 ** (lv[0] / 10) + 10 ** (lv[1] / 10)), 2, 0.5)
    n = min(len(who), v.on.shape[1])
    m = (who[:n] >= 0) & v.on[:, :n].any(axis=0)
    a = (v.on[:, :n].argmax(axis=0)[m] == who[:n][m]).mean()
    assert max(a, 1 - a) > 0.93


# ------------------------------------------------------------------ план
def test_plan_rules(talk):
    lv, who = talk
    v = voice.separate(lv)
    dur = len(who) / RATE
    for name, d in plan.STYLES.items():
        st = plan.Style.make(d)
        segs, _ = plan.make_plan(v, cams(dur), st)
        assert segs[0].t0 == 0 and abs(segs[-1].t1 - v.on.shape[1] / RATE) < 0.03
        assert all(abs(a.t1 - b.t0) < 1e-9 for a, b in zip(segs, segs[1:]))
        inner = [s.t1 - s.t0 for s in segs[1:-1] if s.kind != "reaction"]
        assert min(inner) >= min(1.3, st.min_shot) - 0.03, name
        shown = np.zeros(v.on.shape[1], int)
        for s in segs:
            shown[int(s.t0 * RATE):int(s.t1 * RATE)] = s.cam
        m = who >= 0
        good = (shown[:len(who)][m] == who[m] * 2 + 1) | (shown[:len(who)][m] == 2)
        assert good.mean() > 0.85, name


def test_plan_avoids_holes_and_defects(long_talk):
    v = voice.separate(long_talk[0])
    dur = v.on.shape[1] / RATE
    c = cams(dur)
    c[0].cover = [(0, 10), (20, dur)]                                     # камера выключалась
    a, b = max(((x / RATE, y / RATE) for x, y in voice.runs(voice.tidy(v.on[1], 50, 50))), key=lambda r: r[1] - r[0])
    a, b = a + 2, min(b - 2, a + 12)
    c[2].bad = np.zeros(v.on.shape[1])
    c[2].bad[int(a * RATE):int(b * RATE)] = 1.0                           # посреди монолога камера не в фокусе
    segs, _ = plan.make_plan(v, c, plan.Style())
    assert not any(s.cam == 1 and s.t0 < 19.95 and s.t1 > 10.05 for s in segs)
    assert b - a > 4 and sum(max(0, min(s.t1, b) - max(s.t0, a)) for s in segs if s.cam == 3) < 1.0


def test_sliders_do_what_they_say(long_talk):
    v = voice.separate(long_talk[0])
    dur = v.on.shape[1] / RATE

    def run(**kw):
        segs, _ = plan.make_plan(v, cams(dur), plan.Style.make(dict(plan.STYLES["normal"], **kw)))
        return len(segs), sum(s.t1 - s.t0 for s in segs if s.cam == 2), sum(s.kind == "reaction" for s in segs)
    w = [run(wide_amount=x)[1] for x in (0, 0.5, 1)]
    r = [run(reaction_amount=x)[2] for x in (0, 1)]
    assert w[0] <= w[1] <= w[2] and w[2] > w[0]
    assert r[0] == 0 and r[1] >= r[0]


def test_events(talk):
    lv, who = talk
    v = voice.separate(lv)
    dur = v.on.shape[1] / RATE
    a = next(i for i in range(RATE * 10, len(who) - 200) if (who[i:i + 150] == 0).all()) / RATE
    segs, _ = plan.make_plan(v, cams(dur), plan.Style(), [plan.Event(a + 0.5, a + 2.5, "cover", 0, 1.0)])
    s = next(s for s in segs if s.t0 <= a + 1.5 < s.t1)
    assert s.cam != 1


# ------------------------------------------------------------------ файл проекта
def fake_project(path, seq="5f-uid", angles=(0, 1, None), multicam=True):
    n, items, body = 10, [], []
    for k, ang in enumerate(angles):
        t, s, c = n, n + 1, n + 2
        n += 3
        items.append(f'<TrackItem Index="{k}" ObjectRef="{t}"/>')
        start = f"<Start>{k * 1000}</Start>" if k else ""
        sel = f"<SelectedTrackIndex>{ang}</SelectedTrackIndex>" if ang is not None else ""
        mc = f"<IsMulticam>true</IsMulticam>{sel}" if multicam else ""
        body += [f'<VideoClipTrackItem ObjectID="{t}" Version="8"><TrackItem>{start}<End>{(k + 1) * 1000}</End></TrackItem><SubClip ObjectRef="{s}"/></VideoClipTrackItem>',
                 f'<SubClip ObjectID="{s}" Version="6"><Clip ObjectRef="{c}"/><Name>кусок {k}</Name></SubClip>', f'<VideoClip ObjectID="{c}" Version="11">{mc}</VideoClip>']
    xml = ('<?xml version="1.0" encoding="UTF-8" ?>\n<PremiereData Version="3">\n'
           f'<Sequence ObjectUID="{seq}" Version="11"><First>a</First><Second ObjectRef="3"/><Second ObjectRef="4"/></Sequence>\n'
           '<AudioTrackGroup ObjectID="3" Version="1"></AudioTrackGroup>\n<VideoTrackGroup ObjectID="4" Version="10"><Track Index="0" ObjectURef="tr"/></VideoTrackGroup>\n'
           f'<VideoClipTrack ObjectUID="tr" Version="1">{"".join(items)}</VideoClipTrack>\n' + "\n".join(body) + "\n</PremiereData>\n")
    with open(path, "wb") as fh:
        fh.write(gzip.compress(xml.encode("utf-8")))
    return xml


def test_angles(tmp_path):
    p = str(tmp_path / "Проект.prproj")
    was = fake_project(p)
    r = prproj.set_angles(p, "5f-uid", 0, [(0, 1000, 2), (1000, 2000, 1), (2000, 3000, 3)])
    assert (r["set"], r["changed"]) == (3, 2)
    assert [x["angle"] for x in prproj.read_angles(p, "5f-uid", 0)] == [2, 1, 3]
    now = gzip.decompress(open(p, "rb").read()).decode("utf-8")
    assert re.sub(r"<SelectedTrackIndex>\d</SelectedTrackIndex>", "", now) == re.sub(r"<SelectedTrackIndex>\d</SelectedTrackIndex>", "", was)
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".tmp")]
    b = [prproj.backup(p, str(tmp_path / "копии"), 2) for _ in range(1)]
    assert os.path.getsize(b[0]) == os.path.getsize(p)


def test_angles_when_numbers_repeat(tmp_path):
    """В старых проектах один номер носят разные объекты: столбец панели проекта и дорожка. И ссылки бывают в другом порядке."""
    p = str(tmp_path / "a.prproj")
    was = fake_project(p)
    nums = sorted(set(re.findall(r'ObjectID="(\d+)"', was)))
    junk = "".join(f'<TimecodeColumn ObjectID="{n}" ClassID="x" Version="1"><Name>c</Name></TimecodeColumn>' for n in nums)
    i = was.index("<", was.index("<PremiereData") + 5)
    with gzip.open(p, "wb") as fh:
        fh.write((was[:i] + junk + was[i:]).encode("utf-8"))
    r = prproj.set_angles(p, "5f-uid", 0, [(0, 1000, 2), (1000, 2000, 1), (2000, 3000, 3)])
    assert r["set"] == 3 and [x["angle"] for x in prproj.read_angles(p, "5f-uid", 0)] == [2, 1, 3]
    assert isinstance(prproj.anatomy(p, "5f-uid"), str)


def test_one_mic_taught_by_lips():
    """Микрофон один на троих, а по губам кое-где видно, кто говорит."""
    rng = np.random.default_rng(2)
    T, B = 120 * 50, 11
    who = np.repeat(rng.integers(0, 3, T // 200), 200)
    tone = rng.normal(0, 5, (3, B))
    lv = -35 + tone[who] + rng.normal(0, 3, (T, B))
    lv[::200] = -70
    lv[np.arange(T) % 200 < 25] = -72 + rng.normal(0, 1, (int((np.arange(T) % 200 < 25).sum()), B))
    ex = [(t + 0.6, t + 3.6, int(who[int(t * 50) + 60])) for t in range(0, 60, 4)]
    lab = voice.split_by_examples(lv.astype(np.float32), ex, 3)
    say = np.arange(T) % 200 >= 40
    assert (lab[say] == who[say]).mean() > 0.95
    v = project._split_one(lv.astype(np.float32), 3, 0.5, ex)
    assert v.n == 3


def test_angles_refuse_to_spoil(tmp_path):
    p = str(tmp_path / "a.prproj")
    fake_project(p)
    good = open(p, "rb").read()
    for args in (("нет", 0, [(0, 9000, 1)]), ("5f-uid", 4, [(0, 9000, 1)]), ("5f-uid", 0, [(90000, 99000, 1)])):
        with pytest.raises(prproj.ProjectFileError):
            prproj.set_angles(p, *args)
        assert open(p, "rb").read() == good
    fake_project(p, multicam=False)
    with pytest.raises(prproj.ProjectFileError, match="мультикам"):
        prproj.set_angles(p, "5f-uid", 0, [(0, 9000, 1)])
    open(p, "wb").write(good[:len(good) // 2])
    with pytest.raises(prproj.ProjectFileError):
        prproj.set_angles(p, "5f-uid", 0, [(0, 9000, 1)])
    open(p, "wb").write(b"PK\x03\x04")
    with pytest.raises(prproj.ProjectFileError):
        prproj.set_angles(p, "5f-uid", 0, [(0, 9000, 1)])


# ------------------------------------------------------------------ синхронизация
def test_sync(tmp_path):
    mics, _ = selftest.talk(90, seed=5)
    rng = np.random.default_rng(0)
    d = {"кам 1.wav": (0.5 * mics[0] + 0.4 * mics[1], 3.21), "петличка.wav": (mics[0], 0.0), "телефон.wav": (0.3 * mics.sum(0) + 0.01 * rng.standard_normal(mics.shape[1]), 20.05),
         "чужой.wav": (selftest.talk(60, seed=77)[0][0][::-1], None)}
    files = []
    for n, (x, at) in d.items():
        p = str(tmp_path / n)
        selftest._wav(p, x[int(round((at or 0) * 16000)):])
        files.append(p)
    items, notes = sync.synchronize(files)
    at = {i.name: i.at for i in items}
    assert set(at) == {"кам 1.wav", "петличка.wav", "телефон.wav"}
    assert all(abs(at[n] - d[n][1]) < 0.005 for n in at), at
    assert any("чужой" in n for n in notes)
    r = sync.build_xml(items, str(tmp_path / "s.xml"), "Синхрон")
    assert len(r["mics"]) == 3 and timeline.load(str(tmp_path / "s.xml")).fps == 25
    with pytest.raises(sync.SyncError):
        sync.synchronize(files[:1])


# ------------------------------------------------------------------ картинка
def test_picture_measures():
    rng = np.random.default_rng(1)
    g = np.repeat(np.repeat(rng.uniform(40, 200, (30, 54)), 12, 0), 12, 1).astype(np.float32)
    soft = voice.smooth(voice.smooth(g, 13).T, 13).T
    a, b = picture._sharp(g), picture._sharp(soft)
    assert all(x - y > 1.0 for x, y in zip(a, b))
    assert picture._shift(g[:300, :600], g[:300, 24:624]) == pytest.approx(0.04, abs=0.01)
    assert picture._shift(g[:300, :600], g[:300, :600]) == 0


def test_key_frames_have_true_times(shoot):
    p = os.path.join(shoot, "GX010002.MP4")
    assert media.key_gap(p) == pytest.approx(1.0, abs=0.05)
    t = [t for t, _ in media.read_keys(p, 10, 20, 320)]
    r = subprocess.run([media.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", p], capture_output=True, text=True).stdout
    keys = [float(x.split(",")[0]) for x in r.split() if ",K" in x]
    assert len(t) >= 19 and all(min(abs(x - k) for k in keys) < 0.002 for x in t)


# ------------------------------------------------------------------ речь
def fake_words(who, step=0.4):
    res, k = [], 0
    for i in range(0, len(who), int(step * RATE)):
        if who[i] >= 0 and (who[i:i + 15] == who[i]).all():
            k += 1
            res.append({"type": "word", "text": f"сухан{k}" + ("." if k % 9 == 0 else ""), "start": i / RATE, "end": i / RATE + 0.3, "speaker_id": f"speaker_{who[i]}"})
            res.append({"type": "spacing", "text": " ", "start": i / RATE + 0.3, "end": i / RATE + 0.4})
    return res


def test_speech(talk, tmp_path, monkeypatch):
    lv, who = talk
    v = voice.separate(lv)
    resp = {"words": fake_words(who) + [{"type": "audio_event", "text": "(ханда)", "start": 20.0, "end": 20.8, "speaker_id": "speaker_0"}]}
    words = speech.words_of(resp, v)
    right = [w.who == who[int((w.t0 + 0.1) * RATE)] for w in words if not w.event]
    assert np.mean(right) > 0.97
    lines = speech.lines_of(words)
    assert all(u.t1 > u.t0 and u.text for u in lines) and sum(len(u.words) for u in lines) == len(right)
    assert speech.sounds_of(words) == [("laugh", 20.0, 20.8)]

    def ask(prompt):                                                       # модель оборвалась на полуслове
        ids = [int(x) for x in re.findall(r"^(\d+) \| ", prompt, re.M)]
        return "Вот:\n" + json.dumps({"id": ids[1], "w": 3, "tags": ["key"], "quote": " ".join(lines[ids[1]].text.split()[1:4]), "note": "мысль"}, ensure_ascii=False) + \
            '\n{"id": %d, "w": 1, "tags": ["stumble", "joke"], "to": null}\n{"id": 5, "w": ' % ids[2]
    assert speech.understand(lines, words, ["А", "Б"], "claude", "", ask=ask) == []
    strong = [u for u in lines if u.weight == 3]
    assert len(strong) == 1 and strong[0].q0 > strong[0].t0
    ev, marks, best, punch = speech.events(speech.Talked(words, lines, speech.sounds_of(words)), v, ["А", "Б"], {})
    assert {"hold", "react", "cover"} <= {e.kind for e in ev} and len(best) == 1 and any(m[2].startswith("✂") for m in marks)
    p = str(tmp_path / "s.srt")
    n = speech.srt(words, ["А", "Б"], p)
    blocks = open(p, encoding="utf-8").read().strip().split("\n\n")
    assert n == len(blocks)
    end = -1.0
    for b in blocks:
        m = re.match(r"\d+\n(\d+):(\d+):(\d+),(\d+) --> (\d+):(\d+):(\d+),(\d+)\n", b)
        t = [int(x) for x in m.groups()]
        a, z = t[0] * 3600 + t[1] * 60 + t[2] + t[3] / 1000, t[4] * 3600 + t[5] * 60 + t[6] + t[7] / 1000
        assert end <= a < z
        end = z
        assert all(len(x) <= 50 for x in b.split("\n")[2:]) and b.count("\n") <= 3


def test_bad_ai_answers_do_not_break(talk):
    words = speech.words_of({"words": fake_words(talk[1])}, voice.separate(talk[0]))
    for text in ("", "не знаю", "[]", '[{"id": "x"}, {"id": 99999, "w": 3}, {"id": 1, "w": "много", "tags": "key"}]', "{{{{", '{"id": 0, "to": 77, "tags": [null, 5]}'):
        lines = speech.lines_of(words)
        speech.understand(lines, words, ["А", "Б"], "claude", "", ask=lambda p: text)
        assert all(u.weight <= 3 and u.to in (-1, 0, 1) for u in lines)

    def down(p):
        raise speech.SpeechError("Claude: закончился лимит или баланс.")
    assert speech.understand(speech.lines_of(words), words, ["А", "Б"], "claude", "", ask=down) == ["Claude: закончился лимит или баланс."]


def test_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(speech, "KEYS", str(tmp_path / "keys.json"))
    speech.save_keys({"elevenlabs": " abc ", "чужое": "x"})
    speech.save_keys({"claude": "def"})
    assert speech.load_keys() == {"elevenlabs": "abc", "claude": "def"}
    if os.name != "nt":
        assert os.stat(speech.KEYS).st_mode & 0o077 == 0
    speech.save_keys({"claude": ""})
    assert "claude" not in speech.load_keys()


# ------------------------------------------------------------------ всё вместе
def test_project(shoot, tmp_path):
    pr = project.Project(os.path.join(shoot, "seq.xml"), "ключ")
    d = pr.describe()
    assert [c["kind"] for c in d["cams"]] == ["camera"] * 3 and d["listen"] == ["A1", "A2"]
    cfg = project.auto(pr)["cfg"]
    cfg["cams"] = {"V1": "S1", "V2": "wide", "V3": "S2"}
    n = [pr.plan({**cfg, "tempo": t}).stats()["cuts"] for t in (-1, 0, 1)]
    assert n[0] <= n[1] <= n[2]
    r = pr.plan({**cfg, "cut_pauses": 0.3})
    s = r.stats()
    assert s["removed"] > 1 and abs(s["duration"] - s["removed"] - s["result"]) < 0.11
    info = r.write(str(tmp_path / "o.xml"), "single")
    assert abs(timeline.load(info["path"]).duration - s["result"]) < 0.05
    with pytest.raises(project.ProjectError):
        pr.plan({**cfg, "mics": {}})
    with pytest.raises(project.ProjectError):
        pr.plan({**cfg, "cams": {}})
    w = pr.plan({**cfg, "cams": {"V1": "S1"}}).warnings
    assert any("Гость" in x for x in w)


def test_names():
    for f, n in (("REC_01.wav", ""), ("Фируз петличка 2.wav", "Фируз"), ("ZOOM0001_Tr1.WAV", ""), ("TX01_MIC003.wav", ""), ("голос Мехроба ч2.wav", "Мехроба")):
        assert project.person_name(f) == n


def test_server(shoot):
    p = subprocess.Popen([sys.executable, "-m", "ubur.server"], cwd=os.path.join(HERE, "..", "src"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    got = []

    def ask(i, cmd, **k):
        p.stdin.write((json.dumps({"id": i, "cmd": cmd, **k}, ensure_ascii=False) + "\n").encode("utf-8"))
        p.stdin.flush()
        while True:
            d = json.loads(p.stdout.readline())
            got.append(d)
            if d["id"] == i and "ok" in d:
                return d
    try:
        assert ask(1, "hello")["r"]["ffmpeg"] is None
        assert ask(2, "plan", cfg={})["error"].startswith("Сначала")
        assert not ask(3, "__init__")["ok"] and not ask(4, "open", xml="/нет.xml")["ok"]
        assert ask(5, "open", xml=os.path.join(shoot, "seq.xml"))["r"]["duration"] > 50
        r = ask(6, "prepare")["r"]
        assert ask(7, "plan", cfg=r["cfg"])["r"]["stats"]["cuts"] > 0
        p.stdin.write(b"not json\n\n")
        p.stdin.write(json.dumps({"id": 8, "cmd": "sync", "files": [os.path.join(shoot, f) for f in ("C0001.MP4", "cam.wav", "A7_0003.MP4")]}).encode() + b"\n" +
                      b'{"cmd": "cancel", "job": 8}\n')
        p.stdin.flush()
        assert ask(9, "keys")["ok"]
    finally:
        p.stdin.close()
        assert p.wait(10) == 0


def test_selftest():
    r = selftest.run()
    assert r["ok"], r


def test_follow_camera(shoot):
    """Оператор ведёт того, кто говорит: камера одна, а в кадре всегда нужный человек."""
    from ubur.faces import CamView, assign
    r, _ = assign({1: CamView(1, 0.4, 1.0, [20.0, 17.0]), 2: CamView(2, 0.2, 1.0, [9, 8], [(0.3, [20, 5]), (0.7, [4, 18])]), 3: CamView(1, 0.4, 1.0, [3.0, 25.0])}, 2)
    assert r == {1: "all", 2: "wide", 3: "S2"}
    pr = project.Project(os.path.join(shoot, "seq.xml"))
    cfg = project.auto(pr)["cfg"]
    cfg["cams"] = {"V1": "all", "V2": "wide"}
    res = pr.plan(cfg)
    assert res.cams[0].close and not [c for c in res.checks() if "нет" in c["text"]]
    assert res.stats()["cams"]["V1"] > 0.45                                     # на переводе камеры — общий план


def test_camera_map(shoot, monkeypatch):
    """Камеру водят с гостя на гостя: по картинке — когда, по губам — на кого."""
    from ubur import scenes
    pr = project.Project(os.path.join(shoot, "seq.xml"))
    T = int(pr.tl.duration * 50)
    who = [0, 1, 0, 1]                                                         # кто в кадре по четвертям записи
    quarter = lambda t: min(3, int(t / pr.tl.duration * 4))
    on = np.zeros((2, T), bool)
    for i in range(T):
        on[(i // 300) % 2, i] = True                                           # говорят по очереди по 6 с, кто бы ни был в кадре
    cover = [(a / pr.tl.fps, b / pr.tl.fps) for a, b in pr.tl.vtrack(1).coverage()]
    rng = np.random.default_rng(1)

    def sample(tl, cam, times, cancel=None, progress=None):
        return {t: np.full(720, 0.3 + 0.4 * who[quarter(t)]) + rng.normal(0, 0.01, 720) for t in times if any(a <= t < b for a, b in cover)}

    def lips(tl, cam, t, length=4.0, cancel=None):
        return 0.011 if (int(t * 50) + 100) // 300 % 2 == who[quarter(t + 2)] else 0.0008
    monkeypatch.setattr(scenes, "sample", sample)
    monkeypatch.setattr(scenes, "lips", lips)
    spans = scenes.track(pr.tl, 1, on)
    f = scenes.focus(spans, T)
    good = np.mean([f[i] == who[quarter(i / 50)] for i in range(T) if any(a <= i / 50 < b for a, b in cover)])
    assert good > 0.8 and not any(f[i] >= 0 and f[i] != who[quarter(i / 50)] and 1.5 < i / 50 % (pr.tl.duration / 4) < pr.tl.duration / 4 - 1.5 for i in range(T)), spans
    d = {"role": "S1", "sure": 0.5}
    project._by_spans(d, spans, 3)
    assert d["role"] == "S1/S2"
    assert scenes.verdict({0: 0.012, 1: 0.005}) == 0 and scenes.verdict({1: 0.0007}) == -1 and scenes.verdict({0: 0.009, 1: 0.008}) == -1


def test_plan_follows_the_map():
    """Говорит второй, а камера весь его монолог смотрит на третьего — не показывать."""
    T = 60 * 50
    on = np.zeros((3, T), bool)
    on[1] = True
    v = voice.Voices([], on * 1.0, on, np.zeros((3, T)), np.ones(T) * 0.5, np.ones(T, bool), np.zeros((3, 3)), [])
    f = np.full(T, 2, np.int16)
    f[1500:] = 1
    cams = [plan.Cam(2, (0, 1, 2), False, [(0, 60)]), plan.Cam(3, (1, 2), True, [(0, 60)], focus=f, roam=True)]
    segs, _ = plan.make_plan(v, cams, plan.Style.make(dict(plan.STYLES["normal"], open_wide=0, close_wide=0, reaction_amount=0)), [])
    share = lambda a, b: sum(max(0, min(b, s.t1) - max(a, s.t0)) for s in segs if s.cam == 3) / (b - a)
    assert share(0, 29) < 0.05 and share(31, 60) > 0.6, [(s.t0, s.t1, s.cam) for s in segs]


def test_roaming_camera_gets_time_to_turn():
    """Слово перешло от гостя к гостю: пока камеру переводят, показываем другую."""
    T = 60 * 50
    on = np.zeros((3, T), bool)
    on[1, 0:1000], on[2, 1010:2000], on[0, 2010:T] = True, True, True
    v = voice.Voices([], on * 1.0, on, np.zeros((3, T)), np.ones(T) * 0.5, np.ones(T, bool), np.zeros((3, 3)), [])
    cams = [plan.Cam(1, (0,), True, [(0, 60)]), plan.Cam(2, (0, 1, 2), False, [(0, 60)]), plan.Cam(3, (1, 2), True, [(0, 60)], roam=True)]
    st = plan.Style.make(dict(plan.STYLES["normal"], open_wide=0, close_wide=0, max_shot=60))
    segs, _ = plan.make_plan(v, cams, st, [])
    at = lambda t: next(s.cam for s in segs if s.t0 <= t < s.t1)
    assert at(15) == 3 and at(20.8) == 2 and at(30) == 3 and at(50) == 1, [(s.t0, s.t1, s.cam) for s in segs]


def test_smart_mode_end_to_end(shoot, tmp_path, monkeypatch):
    """Умный режим целиком, только вместо ElevenLabs и Claude — подставные ответы."""
    who = np.array(json.load(open(os.path.join(shoot, "who.json"))))
    calls = []
    monkeypatch.setattr(speech, "KEYS", str(tmp_path / "keys.json"))
    speech.save_keys({"elevenlabs": "k", "claude": "c"})

    def scribe(path, key, lang, n):
        calls.append((key, lang, n))
        assert abs(media.probe(path)["duration"] - 60) < 1.5                  # звук всей секвенции, а не куска
        return {"language_code": "tgk", "words": fake_words(who)}

    def ask(provider, model, prompt, keys):
        assert provider == "claude" and "Фируз" in prompt
        ids = [int(x) for x in re.findall(r"^(\d+) \| ", prompt, re.M)]
        return "\n".join(json.dumps({"id": i, "w": 3 if i == 2 else 1, "tags": ["key"] if i == 2 else ["stumble"] if i == 4 else []}) for i in ids)
    monkeypatch.setattr(speech, "scribe", scribe)
    monkeypatch.setattr(speech, "_ask", ask)
    pr = project.Project(os.path.join(shoot, "seq.xml"))
    cfg = project.auto(pr)["cfg"]
    cfg.update(cams={"V1": "S1", "V2": "wide", "V3": "S2"}, look={"on": True}, talk={"on": True, "language": "tgk", "ai": "claude", "bad": "cover", "cached": True})
    if not pr.talk(cfg).get("missing"):                                       # прошлый прогон тестов оставил распознанное
        media.clean_cache(0, 0)
        pr = project.Project(os.path.join(shoot, "seq.xml"))
        project.auto(pr)
        assert pr.talk(cfg)["missing"]
    assert not calls, "без разрешения в сеть не ходим"
    cfg["talk"]["cached"] = False
    r = pr.talk(cfg)
    assert r["words"] > 50 and r["strong"] == 1 and not r["warnings"] and calls == [("k", "tgk", 2)]
    pr.look(cfg)
    res = pr.plan(cfg)
    v = res.view()
    assert len(v["best"]) == 1 and any(c["text"].startswith("★") for c in v["checks"])
    assert any(t.startswith("✂") for _, _, t in res.markers())
    cfg["cut_pauses"] = 0.3
    res = pr.plan(cfg)
    p = str(tmp_path / "s.srt")
    assert res.srt(p) > 5
    last = re.findall(r"--> (\d+):(\d+):(\d+),(\d+)", open(p, encoding="utf-8").read())[-1]
    assert int(last[1]) * 60 + int(last[2]) <= res.stats()["result"] + 0.5        # субтитры сдвинуты вместе с монтажом
    pr.talk({**cfg, "talk": {**cfg["talk"], "cached": True}})
    assert len(calls) == 1, "второй раз — из кэша"
