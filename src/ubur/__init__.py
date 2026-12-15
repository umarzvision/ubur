# -*- coding: utf-8 -*-
"""uBur — автомонтаж мультикамерных интервью и подкастов для Premiere Pro.

media     ffmpeg: чтение звука и кадров
timeline  секвенция Premiere (Final Cut Pro XML): чтение и запись
voice     кто и когда говорит — по нескольким микрофонам
plan      план склеек
picture   брак картинки и мимика
faces     какая камера кого снимает
speech    распознавание речи и смысл
sync      синхронизация камер и рекордеров по звуку
prproj    ракурсы мультикама в файле проекта
project   всё вместе
server    движок для панели Premiere
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _version() -> str:
    try:
        with open(os.path.join(ROOT, "version.json"), encoding="utf-8") as fh:
            return str(json.load(fh)["version"])
    except Exception:
        return "0.0.0"


VERSION = _version()
