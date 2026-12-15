# -*- coding: utf-8 -*-
"""Тестовая съёмка за пару секунд: два синтетических голоса в двух петличках, звук камеры, три маленьких видео (одно — 50 к/с)
и секвенция 25 к/с. python tests/make_media.py ПАПКА"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import numpy as np                                                     # noqa: E402

from ubur import media, selftest                                        # noqa: E402
from ubur.timeline import TPS, path_to_url                              # noqa: E402


def clip(i, name, path, a, b, src0, rate, audio=None, size=(640, 360), enabled=True):
    """Клип, как его пишет Premiere: in/out — в кадрах самого клипа, точное время — в тиках."""
    sec = (b - a) / 25
    f = (f'<file id="file-{i}"><name>{name}</name><pathurl>{path_to_url(path)}</pathurl><rate><timebase>{rate}</timebase><ntsc>FALSE</ntsc></rate></file>')
    tail = f"<sourcetrack><mediatype>audio</mediatype><trackindex>{audio}</trackindex></sourcetrack>" if audio else ""
    return (f'<clipitem id="clipitem-{i}"><name>{name}</name><enabled>{"TRUE" if enabled else "FALSE"}</enabled><duration>99999</duration>'
            f"<rate><timebase>{rate}</timebase><ntsc>FALSE</ntsc></rate><start>{a}</start><end>{b}</end><in>{round(src0 * rate)}</in><out>{round((src0 + sec) * rate)}</out>"
            f"<pproTicksIn>{round(src0 * TPS)}</pproTicksIn><pproTicksOut>{round((src0 + sec) * TPS)}</pproTicksOut>{f}{tail}</clipitem>")


def main(out, seconds=60.0):
    os.makedirs(out, exist_ok=True)
    mics, who = selftest.talk(seconds)
    names = ["Фируз.wav", "REC 2 & гость.wav", "cam.wav"]
    for n, x in zip(names, [mics[0], mics[1], 0.4 * (mics[0] + mics[1]) + 0.004 * np.random.default_rng(1).standard_normal(len(mics[0]))]):
        selftest._wav(os.path.join(out, n), x)
    for n, fps, col in (("C0001.MP4", 25, "0x37506b"), ("GX010002.MP4", 50, "0x505050"), ("A7_0003.MP4", 25, "0x6b4a37")):
        subprocess.run([media.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color={col}:s=640x360:r={fps}:d={seconds}", "-i", os.path.join(out, "cam.wav"),
                        "-c:v", "libx264", "-preset", "ultrafast", "-g", str(fps), "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", os.path.join(out, n)], check=True)
    n = int(seconds * 25) - 25
    v = [clip(1, "C0001.MP4", os.path.join(out, "C0001.MP4"), 0, n, 0.4, 25), clip(2, "GX010002.MP4", os.path.join(out, "GX010002.MP4"), 0, n, 0.4, 50),
         clip(3, "A7_0003.MP4", os.path.join(out, "A7_0003.MP4"), 0, n, 0.4, 25)]
    a = [clip(4, names[0].replace("&", "&amp;"), os.path.join(out, names[0]), 0, n, 0.4, 25, 1), clip(5, names[1].replace("&", "&amp;"), os.path.join(out, names[1]), 0, n, 0.4, 25, 1)]
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4"><sequence id="sequence-1"><uuid>1</uuid>'
           f"<duration>{n}</duration><rate><timebase>25</timebase><ntsc>FALSE</ntsc></rate><name>Подкаст 1</name><media><video>"
           + "".join(f"<track>{x}</track>" for x in v) + "</video><audio>"
           + "".join(f'<track currentExplodedTrackIndex="0" totalExplodedTrackCount="1">{x}</track>' for x in a) + "</audio></media></sequence></xmeml>")
    with open(os.path.join(out, "seq.xml"), "w", encoding="utf-8") as fh:
        fh.write(xml)
    with open(os.path.join(out, "who.json"), "w") as fh:
        json.dump([int(x) for x in who[20:]], fh)                       # с учётом точки входа 0.4 с


if __name__ == "__main__":
    main(sys.argv[1])
