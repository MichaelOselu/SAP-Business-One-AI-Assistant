"""Natural voice for MIKE: speech out (Gemini TTS) and speech in (Groq Whisper, or Gemini as a fallback).

The browser keeps working as a fallback: every failure here is reported with a clear reason so the page can switch to
the built-in browser voice instead of going silent.
"""
import base64
import hashlib
import re
import struct
from collections import OrderedDict

import httpx

from app.core.config import settings

GEMINI = "https://generativelanguage.googleapis.com/v1beta"

VOICES = [  # id, label (Google's own descriptors)
    ("Sulafat", "Sulafat · warm"), ("Achird", "Achird · friendly"), ("Aoede", "Aoede · breezy"),
    ("Callirrhoe", "Callirrhoe · easy-going"), ("Vindemiatrix", "Vindemiatrix · gentle"), ("Zephyr", "Zephyr · bright"),
    ("Puck", "Puck · upbeat"), ("Charon", "Charon · informative"), ("Sadaltager", "Sadaltager · knowledgeable"),
    ("Schedar", "Schedar · even"), ("Gacrux", "Gacrux · mature"), ("Kore", "Kore · firm"), ("Orus", "Orus · firm"),
    ("Algieba", "Algieba · smooth"), ("Zubenelgenubi", "Zubenelgenubi · casual"), ("Laomedeia", "Laomedeia · playful"),
]
VOICE_IDS = {v for v, _ in VOICES}
STYLE = "Say in a warm, natural, conversational voice, like a friendly colleague, at a relaxed pace: "
STT_HINT = "SAP Business One, MIKE, sales order, purchase order, A/R invoice, goods receipt, DocNum, business partner, item code."
MAX_TEXT = 1200


class VoiceError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def tts_available() -> bool:
    return bool(settings.VOICE_ENABLED and settings.GEMINI_API_KEY)


def stt_provider() -> str | None:
    if not settings.VOICE_ENABLED:
        return None
    return "groq" if settings.GROQ_API_KEY else ("gemini" if settings.GEMINI_API_KEY else None)


def status() -> dict:
    return {"enabled": settings.VOICE_ENABLED, "tts": tts_available(), "stt": stt_provider() is not None,
            "stt_provider": stt_provider(), "tts_model": settings.VOICE_TTS_MODEL if tts_available() else None,
            "default_voice": settings.VOICE_DEFAULT_VOICE, "voices": [{"id": i, "label": l} for i, l in VOICES],
            "max_audio_mb": settings.VOICE_MAX_AUDIO_MB}


def wav(pcm: bytes, rate: int = 24000) -> bytes:
    """Wrap raw 16-bit mono PCM in a WAV header so any browser can play it."""
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(pcm)) + pcm)


def speakable(text: str) -> str:
    """Last line of defence: nothing markdown-ish or unreadable reaches the voice."""
    t = re.sub(r"```[\s\S]*?```", " ", text or "")
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[*_`~#>|]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:MAX_TEXT]


class _Cache:
    def __init__(self, size=120):
        self.size, self.d = size, OrderedDict()

    def get(self, k):
        if k in self.d:
            self.d.move_to_end(k)
            return self.d[k]

    def put(self, k, v):
        self.d[k] = v
        self.d.move_to_end(k)
        while len(self.d) > self.size:
            self.d.popitem(last=False)


_cache = _Cache()
_http: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=45)
    return _http


def _explain(resp: httpx.Response, what: str) -> VoiceError:
    try:
        msg = resp.json().get("error", {}).get("message") or resp.text[:200]
    except Exception:
        msg = resp.text[:200]
    if resp.status_code == 429:
        return VoiceError(f"{what}: the provider's rate limit was reached; try again in a moment. ({msg[:120]})", 429)
    if resp.status_code in (401, 403):
        return VoiceError(f"{what}: the API key was refused. ({msg[:120]})", 502)
    return VoiceError(f"{what} failed (HTTP {resp.status_code}): {msg[:200]}", 502)


def _find_audio(obj):
    """Locate base64 audio in either response shape (generateContent or Interactions)."""
    if isinstance(obj, dict):
        d = obj.get("inlineData") or obj.get("inline_data")
        if isinstance(d, dict) and d.get("data"):
            return d["data"], d.get("mimeType") or d.get("mime_type") or ""
        if obj.get("type") == "audio" and isinstance(obj.get("data"), str):
            return obj["data"], obj.get("mime_type") or obj.get("mimeType") or ""
        for v in obj.values():
            r = _find_audio(v)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_audio(v)
            if r:
                return r
    return None


def _rate_from(mime: str) -> int:
    m = re.search(r"rate=(\d+)", mime or "")
    return int(m.group(1)) if m else 24000


async def _tts_once(model: str, text: str, voice: str) -> bytes:
    headers = {"content-type": "application/json", "x-goog-api-key": settings.GEMINI_API_KEY}
    if model.startswith("gemini-3"):               # newer Interactions API
        url = f"{GEMINI}/interactions"
        body = {"model": model, "input": [{"type": "user_input", "content": [
            {"type": "text", "text": text, "annotations": [{"type": "speech_metadata", "style": "warm, natural, conversational"}]}]}],
            "response_format": {"type": "audio", "mime_type": "audio/wav"},
            "generation_config": {"speech_config": [{"voice": voice}]}}
    else:
        url = f"{GEMINI}/models/{model}:generateContent"
        body = {"contents": [{"parts": [{"text": STYLE + text}]}],
                "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
    try:
        resp = await client().post(url, json=body, headers=headers)
    except httpx.TimeoutException:
        raise VoiceError("The voice service took too long to answer.", 504)
    except httpx.RequestError as exc:
        raise VoiceError(f"Could not reach the voice service: {exc.__class__.__name__}.", 502)
    if resp.status_code != 200:
        raise _explain(resp, "Speech")
    found = _find_audio(resp.json())
    if not found:
        raise VoiceError("The voice service returned no audio.", 502)
    raw = base64.b64decode(found[0])
    if raw[:4] == b"RIFF":
        return raw
    return wav(raw, _rate_from(found[1]))


async def speak(text: str, voice: str | None = None) -> bytes:
    text = speakable(text)
    if not text:
        raise VoiceError("Nothing to say.", 400)
    if not tts_available():
        raise VoiceError("Natural voice is not set up (add GEMINI_API_KEY). The browser voice is used instead.", 503)
    voice = voice if voice in VOICE_IDS else settings.VOICE_DEFAULT_VOICE
    key = hashlib.sha256(f"{settings.VOICE_TTS_MODEL}|{voice}|{text}".encode()).hexdigest()
    if (hit := _cache.get(key)):
        return hit
    models = [m for m in (settings.VOICE_TTS_MODEL, settings.VOICE_TTS_FALLBACK_MODEL) if m]
    err = None
    for model in models:
        try:
            audio = await _tts_once(model, text, voice)
            _cache.put(key, audio)
            return audio
        except VoiceError as exc:
            err = exc
            if exc.status not in (502, 503, 504):     # rate limit etc.: another model will not help
                break
    raise err


def _wav_ok(audio: bytes) -> bool:
    return len(audio) > 2000


async def transcribe(audio: bytes, content_type: str, lang: str | None = None) -> str:
    if len(audio) > settings.VOICE_MAX_AUDIO_MB * 1024 * 1024:
        raise VoiceError("That recording is too long.", 413)
    if not _wav_ok(audio):
        return ""
    provider = stt_provider()
    if provider is None:
        raise VoiceError("Speech recognition is not set up (add GROQ_API_KEY or GEMINI_API_KEY). "
                         "The browser's own recognition is used instead.", 503)
    ctype = (content_type or "audio/wav").split(";")[0].strip() or "audio/wav"
    ext = {"audio/wav": "wav", "audio/x-wav": "wav", "audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a"}.get(ctype, "wav")
    lang2 = (lang or "")[:2].lower() if lang and re.match(r"^[a-zA-Z]{2}", lang) else None
    try:
        if provider == "groq":
            data = {"model": settings.VOICE_STT_MODEL, "response_format": "json", "temperature": "0", "prompt": STT_HINT}
            if lang2:
                data["language"] = lang2
            resp = await client().post(settings.GROQ_BASE_URL.rstrip("/") + "/audio/transcriptions",
                                       headers={"Authorization": f"Bearer {settings.GROQ_API_KEY}"},
                                       data=data, files={"file": (f"speech.{ext}", audio, ctype)})
            if resp.status_code != 200:
                raise _explain(resp, "Listening")
            return (resp.json().get("text") or "").strip()
        body = {"contents": [{"parts": [
            {"text": "Transcribe this audio exactly as spoken. Reply with the transcript only. If there is no speech, reply with nothing."},
            {"inlineData": {"mimeType": ctype, "data": base64.b64encode(audio).decode()}}]}]}
        resp = await client().post(f"{GEMINI}/models/{settings.GEMINI_MODEL}:generateContent", json=body,
                                   headers={"x-goog-api-key": settings.GEMINI_API_KEY})
        if resp.status_code != 200:
            raise _explain(resp, "Listening")
        parts = ((resp.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts).strip()
    except httpx.TimeoutException:
        raise VoiceError("Listening took too long.", 504)
    except httpx.RequestError as exc:
        raise VoiceError(f"Could not reach the speech service: {exc.__class__.__name__}.", 502)
