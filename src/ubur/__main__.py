# -*- coding: utf-8 -*-
"""uBur без Premiere: python -m ubur секвенция.xml — XML из Premiere (Файл → Экспорт → Final Cut Pro XML) в готовый монтаж."""
import argparse
import json
import sys

from . import VERSION, plan, project, selftest
from .server import KNOWN


def main() -> int:
    ap = argparse.ArgumentParser(prog="ubur", description=f"uBur {VERSION} — автомонтаж мультикамерной съёмки")
    ap.add_argument("xml", nargs="?", help="секвенция в формате Final Cut Pro XML")
    ap.add_argument("-o", "--out", help="куда записать результат")
    ap.add_argument("--style", choices=list(plan.STYLES), default="normal")
    ap.add_argument("--layout", choices=["layers", "clean", "single"], default="layers")
    ap.add_argument("--cfg", help="JSON с настройками (см. ubur/project.py)")
    ap.add_argument("--smart", action="store_true", help="следить за браком картинки")
    ap.add_argument("--check", action="store_true", help="проверить, всё ли установлено")
    a = ap.parse_args()
    say = lambda m, p=0.0: print(f"\r{p * 100:4.0f} %  {m:<70}", end="", file=sys.stderr)     # noqa: E731
    if a.check or not a.xml:
        r = selftest.run()
        text = "\n".join(f"{'✓' if x['ok'] else '✗' if x['must'] else '—'} {x['name']}: {x['text']}" for x in r["rows"])
        print(text)
        if a.out:
            with open(a.out, "w", encoding="utf-8-sig") as fh:
                fh.write(text + "\n")
        return 0 if r["ok"] else 1
    try:
        pr = project.Project(a.xml)
        cfg = {"style": a.style}
        if a.cfg:
            with open(a.cfg, encoding="utf-8") as fh:
                cfg.update(json.load(fh))
        if not cfg.get("mics") or not cfg.get("cams"):
            cfg = project.auto(pr, say, cfg=cfg)["cfg"]
        else:
            pr.listen([k for k, v in cfg["mics"].items() if v], say)
        if a.smart:
            cfg["look"] = {"on": True}
            pr.look(cfg, say)
        res = pr.plan(cfg)
        info = res.write(a.out or a.xml.rsplit(".", 1)[0] + "_uBur.xml", a.layout)
    except KNOWN as e:
        print(f"\nОшибка: {e}", file=sys.stderr)
        return 2
    st = info["stats"]
    print(f"\nГотово: {info['path']}\nСклеек {st['cuts']}, средний план {st['avg']} с, общий план {st['wide'] * 100:.0f} %", file=sys.stderr)
    print(json.dumps({"cfg": cfg, "stats": st, "checks": info["checks"], "warnings": res.warnings + pr.warnings}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
