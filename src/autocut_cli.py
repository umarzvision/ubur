# -*- coding: utf-8 -*-
"""
Viro — командная строка (для пакетной обработки и автоматизации).

Примеры:
  python autocut_cli.py "D:\\Интервью.xml"
  python autocut_cli.py in.xml -o out.xml --preset "Интервью — динамичное"
  python autocut_cli.py in.xml --audio "A2=1,A3=2" --video "V1=wide,V2=S1,V3=S2" --set min_shot_s=2.5 --set output_mode=single
  python autocut_cli.py in.xml --info            # только показать дорожки и автоназначение
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autocut_core as ac  # noqa: E402

for _st in (sys.stdout, sys.stderr):
    try:
        _st.reconfigure(encoding="utf-8")
    except Exception:
        pass


def parse_pairs(s):
    out = {}
    for part in (s or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def main():
    ap = argparse.ArgumentParser(description="Автомонтаж мультикам-интервью из Final Cut Pro XML (Premiere Pro)")
    ap.add_argument("xml", help="XML секвенции, экспортированный из Premiere")
    ap.add_argument("-o", "--out", help="куда записать результат (по умолчанию <имя>_AutoCut.xml рядом)")
    ap.add_argument("--preset", help="пресет: " + " | ".join(ac.PRESETS))
    ap.add_argument("--config", help="JSON с настройками (как last_settings.json)")
    ap.add_argument("--set", action="append", default=[], help="параметр=значение (можно несколько раз)")
    ap.add_argument("--audio", help='назначение звука: "A2=1,A3=2" (0 = не использовать; для стерео A2·L / A2·R можно писать A2L / A2R)')
    ap.add_argument("--video", help='назначение камер: "V1=wide,V2=S1,V3=S2,V4=ignore"')
    ap.add_argument("--names", help='имена: "1=Фарход,2=Мадина"')
    ap.add_argument("--media-dir", action="append", default=[], help="папка для поиска переехавших медиафайлов")
    ap.add_argument("--png", action="store_true", help="сохранить картинку таймлайна рядом с результатом")
    ap.add_argument("--report", help="сохранить отчёт JSON")
    ap.add_argument("--info", action="store_true", help="только показать дорожки и автоназначение (JSON)")
    ap.add_argument("--mapping-json", help="файл JSON с назначением {audio:{}, video:{}, names:{}}")
    ap.add_argument("--settings-json", help="файл JSON с настройками (поверх пресета)")
    ap.add_argument("--shots-json", help="режим «Мультикам»: записать план склеек (секунды исходной секвенции) в JSON, без XML")
    ap.add_argument("--machine", action="store_true", help="режим для панели Premiere: @@P прогресс, @@RESULT json")
    a = ap.parse_args()

    err = ac.check_ffmpeg()
    p = ac.AutoCutProject(a.xml, a.media_dir)
    d = p.describe()
    if a.info:
        print(json.dumps({k: d[k] for k in ("name", "fps", "duration", "video", "audio", "mapping", "warnings")},
                         ensure_ascii=False, indent=2))
        return
    if err:
        sys.exit(err)
    for w in d["warnings"]:
        print(("@@P ⚠ " if a.machine else "⚠ ") + w, flush=True)

    s = ac.preset_settings(a.preset) if a.preset else ac.Settings()
    for cfg_path in (a.config, a.settings_json):
        if cfg_path:
            cfg = json.load(open(cfg_path, encoding="utf-8"))
            s = ac.Settings.from_dict({**s.to_dict(), **cfg.get("settings", cfg)})
    s = ac.Settings.from_dict({**s.to_dict(), **parse_pairs(",".join(a.set))})

    mapping = d["mapping"]
    if a.audio:
        ids = {x["id"].replace("·", ""): x["id"] for x in d["audio"]}
        mapping["audio"] = {x["id"]: 0 for x in d["audio"]}
        for k, v in parse_pairs(a.audio).items():
            sid = ids.get(k.replace("·", ""), k)
            mapping["audio"][sid] = int(v)
            # «A2=1» для стерео-группы — назначить оба канала
            for full in ids.values():
                if full.startswith(k + "·"):
                    mapping["audio"][full] = int(v)
    if a.video:
        mapping["video"] = {x["id"]: ac.IGNORE for x in d["video"]}
        mapping["video"].update(parse_pairs(a.video))
    if a.names:
        mapping["names"].update(parse_pairs(a.names))
    if a.mapping_json:
        mj = json.load(open(a.mapping_json, encoding="utf-8"))
        known_a = {x["id"] for x in d["audio"]}
        known_v = {x["id"] for x in d["video"]}
        if mj.get("audio"):
            mapping["audio"] = {k: int(mj["audio"].get(k, 0) or 0) for k in known_a}
        if mj.get("video"):
            mapping["video"] = {k: mj["video"].get(k, ac.IGNORE) for k in known_v}
        if mj.get("names"):
            mapping["names"].update(mj["names"])

    if a.machine and a.shots_json:
        try:
            s.punch_in = False          # в мультикаме наезд масштабом не применяется
            rep = p.run(mapping, s, out_path=None, progress=lambda m: print("@@P " + m, flush=True))
            fps = p.info.fps
            plan = {"fps": fps,
                    "shots": [{"t0": sh.f0 / fps, "t1": sh.f1 / fps, "cam": sh.cam, "kind": sh.kind}
                              for sh in p.last_shots if sh.cam],
                    "markers": [{"t0": a_ / fps, "t1": b_ / fps, "name": t_} for a_, b_, t_ in p.last_markers]}
            json.dump(plan, open(a.shots_json, "w", encoding="utf-8"), ensure_ascii=False)
            rep.pop("edl", None)
            rep["plan"] = a.shots_json
            print("@@RESULT " + json.dumps(rep, ensure_ascii=False), flush=True)
        except Exception as e:
            print("@@ERROR " + str(e), flush=True)
            sys.exit(2)
        return

    if a.machine:
        out = a.out or os.path.splitext(a.xml)[0] + "_Viro.xml"
        try:
            rep = p.run(mapping, s, out_path=out, progress=lambda m: print("@@P " + m, flush=True))
            rep.pop("edl", None)
            rep["out"] = out
            rep["sequence_name"] = d["name"] + s.sequence_suffix
            print("@@RESULT " + json.dumps(rep, ensure_ascii=False), flush=True)
        except Exception as e:
            print("@@ERROR " + str(e), flush=True)
            sys.exit(2)
        return

    print("Звук:", {k: v for k, v in mapping["audio"].items() if v})
    print("Камеры:", mapping["video"])
    out = a.out or os.path.splitext(a.xml)[0] + "_Viro.xml"
    png = os.path.splitext(out)[0] + ".png" if a.png else None
    rep = p.run(mapping, s, out_path=out, progress=print, report_png=png)
    print(f"\nСклеек: {rep['cuts']} · средний план {rep['avg_shot_s']} с · маркеров {rep['markers']}")
    print("Говорят (с):", rep["talk_time_s"])
    print("На экране (с):", rep["camera_time_s"])
    print("Результат:", out)
    if a.report:
        json.dump(rep, open(a.report, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
