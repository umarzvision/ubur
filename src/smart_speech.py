# -*- coding: utf-8 -*-
"""
uBur v2 — речь и смысл.

1. Транскрипция: ElevenLabs Scribe (таджикский, время каждого слова, теги смеха/кашля).
2. Привязка слов к спикерам — по нашим микрофонам (надёжнее диаризации).
3. Реплики -> смысловая разметка:
     ИИ на выбор: Claude API | Gemini API | Ollama (локально) | только эвристики.
   Метки: важность 0–3, эмоция, шутка, вопрос (кому), смена темы, оговорка/запинка/повтор, цитата для наезда.
4. Эвристики без ИИ: слова-паразиты, повторы, смех/кашель из Scribe, вопросы по «?».

Ключи API: keys.json рядом с программой или переменные окружения
  ELEVENLABS_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field, asdict
from typing import Callable, Dict, List, Optional

import numpy as np

import autocut_core as ac

HERE = os.path.dirname(os.path.abspath(__file__))
KEYS_FILE = os.path.join(HERE, "keys.json")

DEFAULT_MODELS = {"claude": "claude-sonnet-5-5", "gemini": "gemini-flash-latest", "ollama": "qwen2.5:14b"}


def load_keys() -> dict:
    keys = {}
    try:
        keys.update(json.load(open(KEYS_FILE, encoding="utf-8")))
    except Exception:
        pass
    for env, k in (("ELEVENLABS_API_KEY", "elevenlabs"), ("ANTHROPIC_API_KEY", "claude"),
                   ("GEMINI_API_KEY", "gemini"), ("OLLAMA_URL", "ollama_url")):
        if os.environ.get(env) and not keys.get(k):
            keys[k] = os.environ[env]
    return keys


def save_keys(new: dict) -> None:
    keys = {}
    try:
        keys = json.load(open(KEYS_FILE, encoding="utf-8"))
    except Exception:
        pass
    for k, v in new.items():
        if v is None:
            continue
        keys[k] = v
    json.dump(keys, open(KEYS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def _http(url: str, data: bytes, headers: dict, timeout: int = 600) -> dict:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:500]
            if e.code in (429, 500, 502, 503, 529) and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {e.code} от {url.split('/')[2]}: {body}")
        except urllib.error.URLError as e:
            if attempt < 2:
                time.sleep(3)
                continue
            raise RuntimeError(f"Нет связи с {url.split('/')[2]}: {e.reason}")
    raise RuntimeError("Запрос не удался")


# --------------------------------------------------------------------------------------
# Сведение микрофонов в один файл для транскрипции
# --------------------------------------------------------------------------------------
def render_mix(info: "ac.SeqInfo", source_ids: List[str], out_path: str) -> str:
    clips = [(a, c) for a in info.audio if a.sid in source_ids for c in a.clips
             if c.enabled and c.path and os.path.isfile(c.path)]
    if not clips:
        raise RuntimeError("Нет аудиоклипов для транскрипции")
    cmd = [ac.FFMPEG, "-nostdin", "-v", "error", "-y"]
    filt = []
    for k, (a, c) in enumerate(clips):
        start_s = c.inp / (c.clip_fps or info.fps)
        dur_s = (c.end - c.start) / info.fps
        cmd += ["-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}", "-i", c.path]
        streams = ac.probe_audio_streams(c.path)
        ch = max(0, c.trackindex - 1)
        sel = f"[{k}:a:0]"
        acc = 0
        for si, n in enumerate(streams):
            if ch < acc + n:
                sel = f"[{k}:a:{si}]"
                ch = ch - acc
                break
            acc += n
        else:
            ch = 0
        delay = int(round(c.start / info.fps * 1000))
        filt.append(f"{sel}pan=mono|c0=c{ch},aresample=16000,adelay={delay}:all=1[s{k}]")
    filt.append("".join(f"[s{k}]" for k in range(len(clips))) +
                f"amix=inputs={len(clips)}:normalize=0:dropout_transition=0,alimiter=limit=0.95[m]")
    cmd += ["-filter_complex", ";".join(filt), "-map", "[m]", "-ac", "1", "-ar", "16000", "-b:a", "64k", out_path]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **ac._NOWIN)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg (сведение звука): " + r.stderr.decode("utf-8", "replace")[-400:])
    return out_path


# --------------------------------------------------------------------------------------
# ElevenLabs Scribe
# --------------------------------------------------------------------------------------
def scribe_transcribe(audio_path: str, api_key: str, language: str = "tg", num_speakers: Optional[int] = None,
                      model: str = "scribe_v2") -> dict:
    boundary = "----AutoCut" + uuid.uuid4().hex
    fields = {"model_id": model, "tag_audio_events": "true", "timestamps_granularity": "word", "diarize": "true"}
    if language:
        fields["language_code"] = language
    if num_speakers:
        fields["num_speakers"] = str(num_speakers)
    parts = []
    for k, v in fields.items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    fname = os.path.basename(audio_path)
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{fname}\"\r\n"
                 f"Content-Type: audio/mpeg\r\n\r\n".encode("utf-8"))
    with open(audio_path, "rb") as fh:
        parts.append(fh.read())
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)
    return _http("https://api.elevenlabs.io/v1/speech-to-text", body,
                 {"xi-api-key": api_key, "Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=1800)


# --------------------------------------------------------------------------------------
# Слова -> реплики
# --------------------------------------------------------------------------------------
@dataclass
class Word:
    text: str
    t0: float
    t1: float
    kind: str        # word | event
    spk: int         # индекс спикера (0..N-1) или -1


@dataclass
class Utt:
    id: int
    spk: int
    t0: float
    t1: float
    text: str
    words: List[int] = field(default_factory=list)
    # разметка
    importance: int = 0
    emotion: str = ""
    tags: List[str] = field(default_factory=list)
    addressee: int = -1
    quote: str = ""
    note: str = ""
    q0: float = -1.0      # интервал цитаты
    q1: float = -1.0


EVENT_RE = re.compile(r"^\s*[\(\[]\s*(.+?)\s*[\)\]]\s*$")
LAUGH_WORDS = ("laugh", "смех", "хандa", "ханда", "chuckl", "giggl")
COUGH_WORDS = ("cough", "кашел", "сулфа", "throat", "sneez")


def build_words(resp: dict, act: "ac.Activity") -> List[Word]:
    words: List[Word] = []
    raw_ids = []
    for w in resp.get("words", []):
        tp = w.get("type", "word")
        if tp == "spacing":
            continue
        txt = (w.get("text") or "").strip()
        if not txt:
            continue
        t0, t1 = float(w.get("start") or 0), float(w.get("end") or 0)
        kind = "event" if tp == "audio_event" or EVENT_RE.match(txt) else "word"
        words.append(Word(txt, t0, max(t1, t0 + 0.05), kind, -1))
        raw_ids.append(w.get("speaker_id"))
    N, T = act.raw.shape
    # спикер слова — по нашим микрофонам; где неясно — по соответствию id диаризации
    votes: Dict[str, np.ndarray] = {}
    conf = []
    for w, sid in zip(words, raw_ids):
        i0 = max(0, min(T - 1, int(w.t0 * ac.AN_RATE)))
        i1 = max(i0 + 1, min(T, int(math.ceil(w.t1 * ac.AN_RATE))))
        m = act.raw[:, i0:i1].mean(axis=1)
        k = int(np.argmax(m))
        ok = m[k] > 0.4 and (N == 1 or m[k] - np.sort(m)[-2] > 0.15)
        conf.append((k, ok))
        if ok and sid is not None:
            votes.setdefault(str(sid), np.zeros(N))[k] += 1
    dmap = {sid: int(np.argmax(v)) for sid, v in votes.items()}
    for w, sid, (k, ok) in zip(words, raw_ids, conf):
        w.spk = k if ok else dmap.get(str(sid), k)
    return words


def build_utterances(words: List[Word], max_len: float = 20.0, gap: float = 0.8) -> List[Utt]:
    utts: List[Utt] = []
    cur: Optional[Utt] = None
    for i, w in enumerate(words):
        if w.kind == "event":
            continue
        new = (cur is None or w.spk != cur.spk or w.t0 - cur.t1 > gap or
               (cur.t1 - cur.t0 > 3 and re.search(r"[.!?…]$", cur.text)) or cur.t1 - cur.t0 > max_len)
        if new:
            cur = Utt(len(utts), w.spk, w.t0, w.t1, w.text, [i])
            utts.append(cur)
        else:
            cur.text += " " + w.text
            cur.t1 = w.t1
            cur.words.append(i)
    return utts


# --------------------------------------------------------------------------------------
# Эвристики (работают всегда, даже без ИИ)
# --------------------------------------------------------------------------------------
FILLERS = {"ээ", "э", "эээ", "мм", "ммм", "хм", "аа", "ааа", "эм", "эмм", "ну", "уф", "ҳм", "ӣ"}


def _norm(t: str) -> str:
    return re.sub(r"[^\w\-]+", "", t.lower())


def heuristics(utts: List[Utt], words: List[Word]) -> None:
    for u in utts:
        toks = [_norm(words[i].text) for i in u.words]
        toks = [t for t in toks if t]
        fill = sum(1 for t in toks if t in FILLERS)
        rep = sum(1 for a, b in zip(toks, toks[1:]) if a == b and len(a) > 1)
        if toks and (fill >= 3 or fill / len(toks) > 0.25 or rep >= 2):
            u.tags.append("stumble")
        if u.text.rstrip().endswith("?"):
            u.tags.append("question")


def audio_events(words: List[Word]) -> List[dict]:
    ev = []
    for w in words:
        if w.kind != "event":
            continue
        low = w.text.lower()
        kind = "laugh" if any(x in low for x in LAUGH_WORDS) else ("cough" if any(x in low for x in COUGH_WORDS) else "other")
        ev.append({"kind": kind, "t0": w.t0, "t1": w.t1, "text": w.text})
    return ev


# --------------------------------------------------------------------------------------
# ИИ: смысловая разметка
# --------------------------------------------------------------------------------------
PROMPT = """Ты — опытный монтажёр интервью и подкастов. Перед тобой транскрипт беседы (язык — таджикский, иногда русский).
Спикеры: {speakers}.
Размечай ТОЛЬКО значимые реплики (нейтральные пропускай). Для каждой значимой реплики верни объект:
  "id": номер реплики,
  "importance": 1–3 (3 — самая сильная, цитатная фраза, ради которой смотрят; 2 — важная мысль; 1 — заметная),
  "emotion": одно из "радость","смех","удивление","грусть","гнев","волнение","серьёзность" или "",
  "tags": список из: "key" (ключевая мысль), "joke" (шутка/ирония — нужна реакция слушателя), "question" (вопрос),
          "topic_change" (начало новой темы), "stumble" (оговорка, запинка, сбилась мысль), "false_start" (начал заново),
          "retake" (просьба переснять/вырезать, «давай ещё раз»), "offtopic" (не по делу, служебное), "emotional" (эмоциональный пик),
  "addressee": номер спикера, к кому обращён вопрос (или null),
  "quote": самый сильный фрагмент реплики ДОСЛОВНО из текста (3–15 слов) для importance 3, иначе "",
  "note": очень коротко по-русски, что происходит (до 8 слов).
Отвечай строго JSON без пояснений: {{"items":[...]}}

Транскрипт (id | время | спикер | текст):
{lines}"""


def _parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


def llm_call(provider: str, model: str, prompt: str, keys: dict) -> dict:
    model = model or DEFAULT_MODELS.get(provider, "")
    if provider == "claude":
        key = keys.get("claude")
        if not key:
            raise RuntimeError("Нет ключа Claude API (ANTHROPIC_API_KEY)")
        body = json.dumps({"model": model, "max_tokens": 8000,
                           "messages": [{"role": "user", "content": prompt}]}).encode("utf-8")
        r = _http("https://api.anthropic.com/v1/messages", body,
                  {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        text = "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")
    elif provider == "gemini":
        key = keys.get("gemini")
        if not key:
            raise RuntimeError("Нет ключа Gemini API (GEMINI_API_KEY)")
        body = json.dumps({"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                           "generationConfig": {"responseMimeType": "application/json"}}).encode("utf-8")
        r = _http(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", body,
                  {"x-goog-api-key": key, "Content-Type": "application/json"})
        text = "".join(p.get("text", "") for c in r.get("candidates", [])[:1]
                       for p in c.get("content", {}).get("parts", []))
    elif provider == "ollama":
        url = (keys.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
        body = json.dumps({"model": model, "stream": False, "format": "json",
                           "messages": [{"role": "user", "content": prompt}]}).encode("utf-8")
        r = _http(url + "/api/chat", body, {"Content-Type": "application/json"}, timeout=1800)
        text = r.get("message", {}).get("content", "")
    else:
        return {"items": []}
    return _parse_json(text)


def annotate(utts: List[Utt], words: List[Word], names: List[str], provider: str, model: str, keys: dict,
             progress=None, chunk: int = 220) -> None:
    if provider in ("", "none") or not utts:
        return
    log = progress or (lambda m: None)
    spk_txt = ", ".join(f"{i} = {n}" for i, n in enumerate(names))
    by_id = {u.id: u for u in utts}
    for k in range(0, len(utts), chunk):
        part = utts[max(0, k - 8):k + chunk]   # немного контекста из предыдущего куска
        lines = "\n".join(f"{u.id} | {int(u.t0 // 60):02d}:{u.t0 % 60:04.1f} | {u.spk} | {u.text}" for u in part)
        log(f"Смысловой разбор ({provider}): реплики {k + 1}–{min(len(utts), k + chunk)} из {len(utts)}")
        data = llm_call(provider, model, PROMPT.format(speakers=spk_txt, lines=lines), keys)
        for it in data.get("items", []):
            try:
                u = by_id[int(it.get("id"))]
            except (TypeError, ValueError, KeyError):
                continue
            u.importance = max(u.importance, int(it.get("importance") or 0))
            u.emotion = it.get("emotion") or u.emotion
            for t in it.get("tags") or []:
                if t not in u.tags:
                    u.tags.append(str(t))
            ad = it.get("addressee")
            if isinstance(ad, int) and 0 <= ad < len(names):
                u.addressee = ad
            u.quote = it.get("quote") or ""
            u.note = it.get("note") or ""
    # точное время цитат
    for u in utts:
        if u.quote:
            locate_quote(u, words)


def locate_quote(u: Utt, words: List[Word]) -> None:
    q = [_norm(t) for t in u.quote.split()]
    q = [t for t in q if t]
    toks = [(_norm(words[i].text), i) for i in u.words]
    if not q or not toks:
        return
    best, best_i = 0, -1
    for s in range(len(toks)):
        hit = sum(1 for j, t in enumerate(q) if s + j < len(toks) and toks[s + j][0] == t)
        if hit > best:
            best, best_i = hit, s
    if best >= max(2, len(q) // 2):
        a = toks[best_i][1]
        b = toks[min(len(toks) - 1, best_i + len(q) - 1)][1]
        u.q0, u.q1 = words[a].t0, words[b].t1


# --------------------------------------------------------------------------------------
# Высокоуровнево
# --------------------------------------------------------------------------------------
def analyze_speech(info, source_ids: List[str], act, names: List[str], s, cache_dir: str, progress=None) -> dict:
    log = progress or (lambda m: None)
    keys = load_keys()
    os.makedirs(cache_dir, exist_ok=True)
    src_key = "|".join(sorted(source_ids)) + "|" + "|".join(
        f"{c.path}:{os.path.getmtime(c.path) if c.path and os.path.exists(c.path) else 0}:{c.start}:{c.inp}"
        for a in info.audio if a.sid in source_ids for c in a.clips) + f"|{s.language}"
    from smart_video import ac_hash
    h = ac_hash(src_key)
    tpath = os.path.join(cache_dir, f"transcript_{h}.json")
    resp = None
    if os.path.exists(tpath):
        resp = json.load(open(tpath, encoding="utf-8"))
        log("Транскрипт из кэша")
    elif s.stt_provider == "elevenlabs":
        key = keys.get("elevenlabs")
        if not key:
            raise RuntimeError("Нет ключа ElevenLabs — впишите его в настройках (раздел «Ключи API»).")
        mix = os.path.join(cache_dir, f"mix_{h}.mp3")
        log("Свожу микрофоны для распознавания…")
        render_mix(info, source_ids, mix)
        log(f"Распознаю речь (ElevenLabs Scribe, язык: {s.language or 'авто'})… это пара минут на час записи")
        resp = scribe_transcribe(mix, key, s.language, num_speakers=len(names) or None)
        json.dump(resp, open(tpath, "w", encoding="utf-8"), ensure_ascii=False)
        try:
            os.remove(mix)
        except Exception:
            pass
    if resp is None:
        return {"utts": [], "words": [], "events": []}
    words = build_words(resp, act)
    utts = build_utterances(words)
    heuristics(utts, words)
    events = audio_events(words)
    # смысловой слой — тоже кэшируем (по транскрипту + модели)
    prov = s.llm_provider
    apath = os.path.join(cache_dir, f"semantic_{h}_{prov}_{ac_hash(s.llm_model or DEFAULT_MODELS.get(prov, ''))}.json")
    if prov not in ("", "none"):
        if os.path.exists(apath):
            saved = json.load(open(apath, encoding="utf-8"))
            starts = np.array([d["t0"] for d in saved]) if saved else np.zeros(0)
            for u in utts:   # сопоставляем по времени начала реплики (разбиение могло чуть измениться)
                if not len(starts):
                    break
                j = int(np.argmin(np.abs(starts - u.t0)))
                if abs(starts[j] - u.t0) > 0.6:
                    continue
                d = saved[j]
                for k in ("importance", "emotion", "addressee", "quote", "note", "q0", "q1"):
                    setattr(u, k, d.get(k, getattr(u, k)))
                for t in d.get("tags", []):
                    if t not in u.tags:
                        u.tags.append(t)
            log("Смысловая разметка из кэша")
        else:
            try:
                annotate(utts, words, names, prov, s.llm_model, keys, log)
                json.dump([asdict(u) for u in utts], open(apath, "w", encoding="utf-8"), ensure_ascii=False)
            except Exception as e:
                log(f"⚠ ИИ-разбор не удался ({e}). Продолжаю на эвристиках.")
    return {"utts": utts, "words": words, "events": events, "language": resp.get("language_code")}
