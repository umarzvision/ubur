# -*- coding: utf-8 -*-
"""Речь и смысл: распознавание (ElevenLabs Scribe знает таджикский), реплики по спикерам, смысловая разметка ИИ, субтитры.

Ключи лежат в keys.json рядом с программой (или в переменных ELEVENLABS_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY).
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import ROOT, media
from .plan import Event
from .timeline import Timeline
from .voice import RATE, Voices

KEYS = os.path.join(ROOT, "keys.json")
KEY_NAMES = ("elevenlabs", "claude", "gemini", "ollama_url")
MODELS = {"claude": "claude-sonnet-5-5", "gemini": "gemini-flash-latest", "ollama": "qwen2.5:14b"}
WHO = {"claude": "Claude", "gemini": "Gemini", "ollama": "Ollama"}


class SpeechError(RuntimeError):
    pass


def load_keys() -> dict:
    keys = {}
    try:
        with open(KEYS, encoding="utf-8") as fh:
            keys.update({k: v for k, v in json.load(fh).items() if v})
    except (OSError, ValueError):
        pass
    for env, k in (("ELEVENLABS_API_KEY", "elevenlabs"), ("ANTHROPIC_API_KEY", "claude"), ("GEMINI_API_KEY", "gemini"), ("OLLAMA_URL", "ollama_url")):
        if os.environ.get(env) and not keys.get(k):
            keys[k] = os.environ[env]
    return keys


def save_keys(new: dict) -> dict:
    keys = {}
    try:
        with open(KEYS, encoding="utf-8") as fh:
            keys = json.load(fh)
    except (OSError, ValueError):
        pass
    for k, v in new.items():
        if k in KEY_NAMES and v is not None:
            v = str(v).strip()
            keys.pop(k, None)
            if v:
                keys[k] = v
    tmp = KEYS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(keys, fh, ensure_ascii=False, indent=1)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, KEYS)
    return keys


def _post(url: str, data: bytes, headers: dict, timeout: int, who: str) -> dict:
    for n in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method="POST"), timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if e.code in (408, 429, 500, 502, 503, 504, 529) and n < 3:
                time.sleep(4 * (n + 1) ** 1.5)
                continue
            if e.code in (401, 403):
                raise SpeechError(f"{who}: ключ не подходит. Проверьте его в разделе «Ключи».")
            if e.code in (402, 429) or "quota" in body.lower() or "credit" in body.lower():
                raise SpeechError(f"{who}: закончился лимит или баланс.")
            text = " ".join(body.split())[:220]
            raise SpeechError(f"{who} ответил ошибкой {e.code}: {text}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if n < 2:
                time.sleep(3)
                continue
            raise SpeechError(f"{who}: нет связи ({getattr(e, 'reason', e)}). Проверьте интернет.")
    raise SpeechError(f"{who}: не отвечает")


# ---------------------------------------------------------------------------------- распознавание
def mixdown(tl: Timeline, ids: Sequence[str], out: str, cancel=None) -> None:
    """Выбранные микрофоны — в один файл с временем таймлайна."""
    sr = 16000
    n = int(math.ceil(tl.duration * sr)) + sr
    mix = np.zeros(n, np.float32)
    for t in [t for t in tl.audio if t.id in set(ids)]:
        for c in t.clips:
            if not (c.enabled and c.path and os.path.isfile(c.path)):
                continue
            at = int(c.t0 * sr)
            for x in media.read_audio(c.path, c.src0, c.src1 - c.src0, sr, [c.channel - 1], cancel):
                y = x[0][:max(0, n - at)]
                mix[at:at + len(y)] += y
                at += len(y)
    peak = float(np.percentile(np.abs(mix[::7]), 99.9)) or 1.0
    pcm = (np.tanh(mix / peak * 0.8) * 32000).astype("<i2").tobytes()
    p = subprocess.run([media.FFMPEG, "-nostdin", "-v", "error", "-y", "-f", "s16le", "-ar", str(sr), "-ac", "1", "-i", "-",
                        "-b:a", "64k", out], input=pcm, stderr=subprocess.PIPE, **media._NOWIN)
    if p.returncode:
        raise SpeechError("Не удалось подготовить звук для распознавания: " + p.stderr.decode("utf-8", "replace")[-200:])


def scribe(path: str, key: str, language: str, speakers: int) -> dict:
    with open(path, "rb") as fh:
        audio = fh.read()
    last = None
    for model in ("scribe_v2", "scribe_v1"):
        b = "----uBur" + uuid.uuid4().hex
        f = {"model_id": model, "tag_audio_events": "true", "timestamps_granularity": "word", "diarize": "true"}
        if language:
            f["language_code"] = language
        if speakers:
            f["num_speakers"] = str(speakers)
        body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in f.items())
        body += f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="talk.mp3"\r\nContent-Type: audio/mpeg\r\n\r\n'.encode()
        body += audio + f"\r\n--{b}--\r\n".encode()
        try:
            return _post("https://api.elevenlabs.io/v1/speech-to-text", body,
                         {"xi-api-key": key, "Content-Type": f"multipart/form-data; boundary={b}"}, 3600, "ElevenLabs")
        except SpeechError as e:
            last = e
            if "model" not in str(e).lower():
                raise
    raise last or SpeechError("ElevenLabs не распознал запись")


@dataclass
class Word:
    text: str
    t0: float
    t1: float
    who: int
    event: bool = False


@dataclass
class Line:
    """Реплика: слова одного человека подряд."""
    id: int
    who: int
    t0: float
    t1: float
    text: str
    words: List[int] = field(default_factory=list)
    weight: int = 0
    tags: List[str] = field(default_factory=list)
    to: int = -1
    quote: str = ""
    note: str = ""
    q0: float = -1.0
    q1: float = -1.0


_EVENT = re.compile(r"^\s*[\(\[].+[\)\]]\s*$")
_LAUGH = ("laugh", "смех", "смеёт", "смеет", "ханда", "хандa", "chuckl", "giggl")
_COUGH = ("cough", "кашел", "кашля", "сулфа", "throat", "sneez")


def words_of(resp: dict, v: Voices) -> List[Word]:
    """Чьё слово — решают микрофоны; где они не уверены, помогает различение голосов Scribe."""
    K, T = v.on.shape
    raw = []
    for w in resp.get("words", []):
        kind, txt = w.get("type", "word"), (w.get("text") or "").strip()
        if kind == "spacing" or not txt:
            continue
        t0, t1 = float(w.get("start") or 0), float(w.get("end") or 0)
        raw.append((txt, t0, max(t1, t0 + 0.04), kind == "audio_event" or bool(_EVENT.match(txt)), str(w.get("speaker_id"))))
    votes: Dict[str, np.ndarray] = {}
    guess = []
    for txt, t0, t1, ev, sid in raw:
        i0 = min(T - 1, int(t0 * RATE))
        m = v.p[:, i0:max(i0 + 1, min(T, int(math.ceil(t1 * RATE))))].mean(axis=1)
        k = int(m.argmax())
        sure = K == 1 or (m[k] > 0.4 and m[k] - np.sort(m)[-2] > 0.2)
        guess.append((k, sure))
        if sure and not ev:
            votes.setdefault(sid, np.zeros(K))[k] += t1 - t0
    by_id = {s: int(x.argmax()) for s, x in votes.items()}
    return [Word(txt, t0, t1, k if sure else by_id.get(sid, k), ev) for (txt, t0, t1, ev, sid), (k, sure) in zip(raw, guess)]


def lines_of(words: Sequence[Word], gap: float = 0.9, longest: float = 18.0) -> List[Line]:
    res: List[Line] = []
    cur: Optional[Line] = None
    for i, w in enumerate(words):
        if w.event:
            continue
        if cur is None or w.who != cur.who or w.t0 - cur.t1 > gap or cur.t1 - cur.t0 > longest or \
                (cur.t1 - cur.t0 > 3 and re.search(r"[.!?…]$", cur.text)):
            cur = Line(len(res), w.who, w.t0, w.t1, w.text, [i])
            res.append(cur)
        else:
            cur.text += " " + w.text
            cur.t1 = w.t1
            cur.words.append(i)
    return res


def sounds_of(words: Sequence[Word]) -> List[Tuple[str, float, float]]:
    res = []
    for w in words:
        if w.event:
            low = w.text.lower()
            kind = "laugh" if any(x in low for x in _LAUGH) else "cough" if any(x in low for x in _COUGH) else ""
            if kind:
                res.append((kind, w.t0, max(w.t1, w.t0 + 0.4)))
    return res


# ---------------------------------------------------------------------------------- смысл
_FILL = {"э", "ээ", "эээ", "мм", "ммм", "хм", "аа", "ааа", "эм", "эмм", "ҳм", "ӣ", "уф", "ну"}


def _n(t: str) -> str:
    return re.sub(r"[^\w\-]+", "", t.lower())


def rules(lines: Sequence[Line], words: Sequence[Word]) -> None:
    """Без ИИ: запинки и вопросы."""
    for u in lines:
        tk = [t for t in (_n(words[i].text) for i in u.words) if t]
        fill = sum(t in _FILL for t in tk)
        rep = sum(a == b and len(a) > 1 for a, b in zip(tk, tk[1:]))
        if tk and (fill >= 3 or (len(tk) > 4 and fill / len(tk) > 0.25) or rep >= 2):
            u.tags.append("stumble")
        if u.text.rstrip().endswith("?"):
            u.tags.append("question")


PROMPT = """Ты — опытный монтажёр интервью. Ниже часть расшифровки беседы (таджикский, местами русский). Говорят: {names}.
Отметь только значимые реплики, обычные пропусти. На каждую значимую — одна строка JSON, без пояснений и без общего списка:
{{"id": номер, "w": 1|2|3, "tags": [..], "to": номер говорящего или null, "quote": "..", "note": ".."}}
w: 3 — самая сильная, цитатная фраза, ради которой смотрят (не больше одной на две минуты беседы); 2 — важная мысль; 1 — заметная.
tags: key — ключевая мысль; joke — шутка, после которой стоит показать слушателя; question — вопрос; topic — начало новой темы;
stumble — оговорка или сбился; restart — начал фразу заново; retake — просьба переснять или вырезать; off — служебное, не для эфира; peak — эмоциональный пик.
to — к кому обращён вопрос. quote — для w=3 самый сильный кусок дословно из текста, 3–15 слов. note — по-русски, до 8 слов, о чём реплика.

id | время | кто | текст
{lines}"""


def _ask(provider: str, model: str, prompt: str, keys: dict) -> str:
    model = model or MODELS.get(provider, "")
    if provider == "claude":
        if not keys.get("claude"):
            raise SpeechError("Нет ключа Claude — впишите его в разделе «Ключи».")
        r = _post("https://api.anthropic.com/v1/messages",
                  json.dumps({"model": model, "max_tokens": 8000, "messages": [{"role": "user", "content": prompt}]}).encode(),
                  {"x-api-key": keys["claude"], "anthropic-version": "2023-06-01", "content-type": "application/json"}, 600, "Claude")
        return "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")
    if provider == "gemini":
        if not keys.get("gemini"):
            raise SpeechError("Нет ключа Gemini — впишите его в разделе «Ключи».")
        r = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                  json.dumps({"contents": [{"role": "user", "parts": [{"text": prompt}]}]}).encode(),
                  {"x-goog-api-key": keys["gemini"], "Content-Type": "application/json"}, 600, "Gemini")
        return "".join(p.get("text", "") for c in r.get("candidates", [])[:1] for p in c.get("content", {}).get("parts", []))
    if provider == "ollama":
        url = (keys.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
        r = _post(url + "/api/chat", json.dumps({"model": model, "stream": False, "messages": [{"role": "user", "content": prompt}]}).encode(),
                  {"Content-Type": "application/json"}, 3600, "Ollama")
        return r.get("message", {}).get("content", "")
    return ""


def parse_marks(text: str) -> List[dict]:
    """Ответ по строкам: если модель оборвалась или обернула всё в список, уцелевшее всё равно пригодится."""
    res, depth, at = [], 0, -1
    quote = esc = False
    for i, ch in enumerate(text):
        if quote:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                quote = False
            continue
        if ch == '"':
            quote = depth > 0
        elif ch == "{":
            depth += 1
            at = i
        elif ch == "}" and depth:
            depth -= 1
            if at >= 0:
                try:
                    d = json.loads(text[at:i + 1])
                    if isinstance(d, dict) and "id" in d:
                        res.append(d)
                except ValueError:
                    pass
                at = -1
    return res


def _locate(u: Line, words: Sequence[Word]) -> None:
    q = [t for t in (_n(x) for x in u.quote.split()) if t]
    tk = [(_n(words[i].text), i) for i in u.words]
    best, at = 0, -1
    for s in range(len(tk)):
        hit = sum(s + j < len(tk) and tk[s + j][0] == t for j, t in enumerate(q))
        if hit > best:
            best, at = hit, s
    if q and best >= max(2, len(q) // 2):
        u.q0 = words[tk[at][1]].t0
        u.q1 = words[tk[min(len(tk) - 1, at + len(q) - 1)][1]].t1


def understand(lines: List[Line], words: Sequence[Word], names: Sequence[str], provider: str, model: str,
               progress: Optional[Callable[[str, float], None]] = None, chunk: int = 110, ask=None, cancel=None) -> List[str]:
    """Разметка кусками. Упавший кусок не губит остальные. Возвращает предупреждения."""
    keys, warn, by = load_keys(), [], {u.id: u for u in lines}
    ask = ask or (lambda p: _ask(provider, model, p, keys))
    parts = list(range(0, len(lines), chunk))
    for n, k in enumerate(parts):
        if cancel is not None and cancel.is_set():
            raise media.Cancelled()
        if progress:
            progress(f"{WHO.get(provider, provider)} читает беседу: {n + 1} из {len(parts)}", n / len(parts))
        part = lines[max(0, k - 6):k + chunk]
        txt = "\n".join(f"{u.id} | {int(u.t0 // 60):02d}:{int(u.t0 % 60):02d} | {u.who} | {u.text}" for u in part)
        try:
            marks = parse_marks(ask(PROMPT.format(names=", ".join(f"{i} — {x}" for i, x in enumerate(names)), lines=txt)))
        except SpeechError as e:
            warn.append(str(e))
            if "ключ" in str(e) or "лимит" in str(e) or "нет связи" in str(e):
                break                                              # дальше будет то же самое
            continue
        for d in marks:
            try:
                u = by[int(d["id"])]
                u.weight = max(u.weight, min(3, int(d.get("w") or 0)))
            except (KeyError, TypeError, ValueError):
                continue
            for t in d.get("tags") or []:
                if isinstance(t, str) and t not in u.tags:
                    u.tags.append(t)
            if isinstance(d.get("to"), int) and 0 <= d["to"] < len(names):
                u.to = d["to"]
            u.quote, u.note = str(d.get("quote") or ""), str(d.get("note") or "")
    for u in lines:
        if u.quote:
            _locate(u, words)
    return warn


def transcribe(tl: Timeline, ids: Sequence[str], v: Voices, language: str, progress=None, cancel=None, only_cached: bool = False) -> Optional[Tuple[List[Word], dict]]:
    src = "|".join(f"{media.file_key(c.path)}:{c.start}:{c.src0:.2f}:{c.channel}" for t in tl.audio if t.id in set(ids) for c in t.clips
                   if c.path and os.path.isfile(c.path))
    cp = media.cache_path("talk", src, language) + ".json"
    if os.path.exists(cp):
        with open(cp, encoding="utf-8") as fh:
            resp = json.load(fh)
        os.utime(cp)
    elif only_cached:
        return None
    else:
        key = load_keys().get("elevenlabs")
        if not key:
            raise SpeechError("Нет ключа ElevenLabs — впишите его в разделе «Ключи».")
        if progress:
            progress("Готовлю звук для распознавания", 0.05)
        fd, tmp = tempfile.mkstemp(suffix=".mp3")
        os.close(fd)
        try:
            mixdown(tl, ids, tmp, cancel)
            if cancel is not None and cancel.is_set():
                raise media.Cancelled()
            if progress:
                progress("Распознаю речь — на час записи уходит несколько минут", 0.2)
            resp = scribe(tmp, key, language, v.n)
        finally:
            os.remove(tmp)
        with open(cp + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(resp, fh, ensure_ascii=False)
        os.replace(cp + ".tmp", cp)
    return words_of(resp, v), resp


# ---------------------------------------------------------------------------------- подсказки монтажу
@dataclass
class Talked:
    words: List[Word]
    lines: List[Line]
    sounds: List[Tuple[str, float, float]]
    warnings: List[str] = field(default_factory=list)
    language: str = ""


def events(t: Talked, v: Voices, names: Sequence[str], o: dict) -> Tuple[List[Event], List[Tuple[float, float, str]], List[dict], List[Tuple[float, float]]]:
    """(подсказки плану, маркеры, сильные моменты, места для наезда)"""
    ev: List[Event] = []
    marks: List[Tuple[float, float, str]] = []
    best: List[dict] = []
    punch: List[Tuple[float, float]] = []
    K = v.n
    bad = {"stumble": "оговорка", "restart": "начал заново", "retake": "просьба переснять", "off": "не для эфира"}
    for u in t.lines:
        tags = set(u.tags)
        others = [k for k in range(K) if k != u.who]
        if u.weight >= 2 or tags & {"key", "peak"}:
            ev.append(Event(u.t0, u.t1, "hold", u.who, 0.6 + 0.2 * u.weight))
        if u.weight >= 3:
            q0, q1 = (u.q0, u.q1) if u.q0 >= 0 else (u.t0, min(u.t1, u.t0 + 5))
            best.append({"t0": u.t0, "t1": u.t1, "who": names[u.who] if u.who < len(names) else "", "text": u.text, "quote": u.quote, "note": u.note})
            marks.append((u.t0, u.t1, f"★ {names[u.who]}: {(u.quote or u.text)[:90]}"))
            if not punch or q0 - punch[-1][1] > 18:
                punch.append((max(u.t0, q0 - 0.15), min(u.t1, q1 + 0.4, q0 + 7)))
        if "joke" in tags and others:
            who = u.to if u.to in others else others[0]
            lt = next((s for s in t.sounds if s[0] == "laugh" and u.t1 - 0.5 <= s[1] <= u.t1 + 3), None)
            a = lt[1] if lt else u.t1 - 0.2
            ev.append(Event(a, a + 2.0, "react", who, 1.0))
        if "question" in tags and u.t1 - u.t0 > 4 and others:
            who = u.to if u.to in others else (others[0] if len(others) == 1 else -1)
            if who >= 0:
                ev.append(Event(u.t1 - 1.7, u.t1, "react", who, 0.6))
        if "topic" in tags:
            ev.append(Event(u.t0 - 0.1, u.t0 + 2.6, "wide", u.who, 1.0))
        hit = [b for b in ("retake", "off", "restart", "stumble") if b in tags]
        if hit and o.get("bad", "cover") != "off":
            marks.append((u.t0, u.t1, f"✂ {names[u.who]}: {bad[hit[0]]} — «{u.text[:60]}»"))
            if o.get("bad", "cover") == "cover" and u.t1 - u.t0 <= 6:
                ev.append(Event(u.t0 - 0.2, u.t1 + 0.2, "cover", u.who, 1.0))
    for kind, a, b in t.sounds:
        i0 = min(v.p.shape[1] - 1, int(a * RATE))
        m = v.p[:, i0:max(i0 + 1, int(b * RATE))].mean(axis=1)
        if kind == "laugh" and K > 1:
            ev.append(Event(a - 0.1, max(b, a + 1.5), "react", int(m.argmax()), 0.9))
        elif kind == "cough" and o.get("bad", "cover") != "off":
            marks.append((a, b, "✂ Кашель"))
            if o.get("bad", "cover") == "cover":
                ev.append(Event(a - 0.2, b + 0.3, "cover", int(m.argmax()), 0.8))
    return ev, marks, best, punch


# ---------------------------------------------------------------------------------- субтитры
def srt(words: Sequence[Word], names: Sequence[str], path: str, shift: Callable[[float], Optional[float]] = lambda t: t,
        width: int = 42, longest: float = 5.5) -> int:
    """Обычные субтитры: до двух строк, рвутся по смыслу и паузам, без имён внутри фразы."""
    cues: List[List[Word]] = []
    for w in words:
        if w.event or shift(w.t0) is None:
            continue
        c = cues[-1] if cues else None
        size = sum(len(x.text) + 1 for x in c) if c else 0
        if c is None or c[-1].who != w.who or w.t0 - c[-1].t1 > 0.7 or size + len(w.text) > 2 * width or w.t1 - c[0].t0 > longest or \
                (re.search(r"[.!?…]$", c[-1].text) and size > width * 0.6) or (re.search(r"[,;:—]$", c[-1].text) and size > width * 1.4):
            cues.append([w])
        else:
            c.append(w)

    def tc(t: float) -> str:
        ms = int(round(max(0.0, t) * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    with open(path, "w", encoding="utf-8") as fh:
        for n, c in enumerate(cues, 1):
            txt = " ".join(w.text for w in c)
            if len(txt) > width:                                  # две примерно равные строки
                sp = [m.start() for m in re.finditer(" ", txt)]
                if sp:
                    k = min(sp, key=lambda i: abs(i - len(txt) / 2))
                    txt = txt[:k] + "\n" + txt[k + 1:]
            a, b = shift(c[0].t0), shift(c[-1].t1)
            nxt = shift(cues[n][0].t0) if n < len(cues) else None
            b = max(b if b is not None else a, a + 0.8)
            if nxt is not None:
                b = min(b, max(a + 0.2, nxt - 0.02))
            fh.write(f"{n}\n{tc(a)} --> {tc(b)}\n{txt}\n\n")
    return len(cues)
