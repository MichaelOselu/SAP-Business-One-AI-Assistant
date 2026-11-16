"""Voice: natural speech out, speech in, and the spoken-conversation chat style (providers faked)."""
import asyncio
import base64
import json
from types import SimpleNamespace

import pytest

from app.api import voice as api
from app.core.config import settings
from app.services import voice_service as vs
from tests.helpers import FakeLLM, FakeSAP, say, sample_tables

USER = {"username": "amy", "role": "admin"}
PCM = b"\x01\x00" * 3000


def run(c):
    return asyncio.run(c)


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "g-key")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "q-key")
    monkeypatch.setattr(settings, "VOICE_ENABLED", True)
    monkeypatch.setattr(settings, "VOICE_TTS_MODEL", "gemini-2.5-flash-preview-tts")
    monkeypatch.setattr(settings, "VOICE_TTS_FALLBACK_MODEL", "")
    vs._cache.d.clear()


class Resp:
    def __init__(self, status_code, json=None, text=""):
        self.status_code, self._j, self.text = status_code, json, text or ("" if json is None else str(json))

    def json(self):
        if self._j is None:
            raise ValueError("no json")
        return self._j


class Req:
    def __init__(self, url, json_body, headers, data, files):
        self.url, self.headers, self.data, self.files = url, headers, data, files
        self.content = __import__("json").dumps(json_body).encode() if json_body is not None else b""


class FakeClient:
    def __init__(self, handler):
        self.handler = handler

    async def post(self, url, json=None, headers=None, data=None, files=None):
        return self.handler(Req(url, json, {k.lower(): v for k, v in (headers or {}).items()}, data, files))


def fake_http(monkeypatch, handler):
    monkeypatch.setattr(vs, "_http", FakeClient(handler))


def audio_reply(mime="audio/L16;codec=pcm;rate=24000"):
    return Resp(200, json={"candidates": [{"content": {"parts": [
        {"inlineData": {"mimeType": mime, "data": base64.b64encode(PCM).decode()}}]}}]})


def test_speech_out_returns_playable_wav_and_asks_for_a_warm_voice(monkeypatch):
    seen = {}

    def handler(req):
        seen["url"], seen["body"] = str(req.url), json.loads(req.content)
        seen["key"] = req.headers.get("x-goog-api-key")
        return audio_reply()
    fake_http(monkeypatch, handler)
    out = run(vs.speak("**Sales** were up 12% [details](http://x). ```code```", "Kore"))
    assert out[:4] == b"RIFF" and out[8:12] == b"WAVE" and out.endswith(PCM)
    assert "gemini-2.5-flash-preview-tts:generateContent" in seen["url"] and seen["key"] == "g-key"
    text = seen["body"]["contents"][0]["parts"][0]["text"]
    assert text.startswith(vs.STYLE) and "**" not in text and "http" not in text and "code" not in text
    assert seen["body"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"


def test_same_sentence_is_not_synthesised_twice(monkeypatch):
    calls = []
    fake_http(monkeypatch, lambda r: (calls.append(1), audio_reply())[1])
    run(vs.speak("Good morning.")); run(vs.speak("Good morning."))
    assert len(calls) == 1


def test_unknown_voice_falls_back_to_the_default(monkeypatch):
    seen = {}
    fake_http(monkeypatch, lambda r: (seen.update(b=json.loads(r.content)), audio_reply())[1])
    run(vs.speak("Hi", "NotAVoice"))
    assert seen["b"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == settings.VOICE_DEFAULT_VOICE


def test_newer_model_uses_the_interactions_api(monkeypatch):
    monkeypatch.setattr(settings, "VOICE_TTS_MODEL", "gemini-3.8-flash-tts")
    seen = {}

    def handler(req):
        seen["url"], seen["b"] = str(req.url), json.loads(req.content)
        return Resp(200, json={"steps": [{"content": [{"type": "audio", "mime_type": "audio/wav",
                                                                 "data": base64.b64encode(vs.wav(PCM)).decode()}]}]})
    fake_http(monkeypatch, handler)
    out = run(vs.speak("Hello"))
    assert seen["url"].endswith("/interactions") and seen["b"]["generation_config"]["speech_config"][0]["voice"]
    assert out[:4] == b"RIFF"


def test_fallback_model_is_tried_when_the_first_is_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "VOICE_TTS_FALLBACK_MODEL", "gemini-2.5-pro-preview-tts")
    fake_http(monkeypatch, lambda r: audio_reply() if "pro-preview" in str(r.url)
              else Resp(404, json={"error": {"message": "model not found"}}))
    assert run(vs.speak("Hello"))[:4] == b"RIFF"


def test_rate_limit_and_key_errors_are_explained(monkeypatch):
    fake_http(monkeypatch, lambda r: Resp(429, json={"error": {"message": "quota"}}))
    with pytest.raises(vs.VoiceError) as e:
        run(vs.speak("Hello"))
    assert e.value.status == 429 and "rate limit" in str(e.value)
    fake_http(monkeypatch, lambda r: Resp(403, json={"error": {"message": "bad key"}}))
    with pytest.raises(vs.VoiceError) as e:
        run(vs.speak("Hello again"))
    assert "key was refused" in str(e.value)


def test_no_gemini_key_means_browser_voice_fallback():
    settings.GEMINI_API_KEY = ""
    with pytest.raises(vs.VoiceError) as e:
        run(vs.speak("Hello"))
    assert e.value.status == 503 and "browser voice" in str(e.value)


def test_speech_in_uses_groq_whisper_with_language_and_vocabulary(monkeypatch):
    seen = {}

    def handler(req):
        seen["url"], seen["auth"], seen["data"], seen["files"] = str(req.url), req.headers["authorization"], req.data, req.files
        return Resp(200, json={"text": " How many open sales orders do we have? "})
    fake_http(monkeypatch, handler)
    text = run(vs.transcribe(vs.wav(PCM, 16000), "audio/wav", "en-KE"))
    assert text == "How many open sales orders do we have?"
    assert seen["url"].endswith("/audio/transcriptions") and seen["auth"] == "Bearer q-key"
    assert seen["data"]["model"] == "whisper-large-v3-turbo" and seen["data"]["language"] == "en"
    assert "SAP Business One" in seen["data"]["prompt"] and seen["files"]["file"][0] == "speech.wav"


def test_speech_in_falls_back_to_gemini_without_a_groq_key(monkeypatch):
    settings.GROQ_API_KEY = ""
    fake_http(monkeypatch, lambda r: Resp(200, json={"candidates": [{"content": {"parts": [{"text": "Show me stock"}]}}]}))
    assert run(vs.transcribe(vs.wav(PCM, 16000), "audio/wav")) == "Show me stock"
    assert vs.stt_provider() == "gemini"


def test_silence_or_tiny_recordings_return_empty_without_calling_a_provider(monkeypatch):
    fake_http(monkeypatch, lambda r: (_ for _ in ()).throw(AssertionError("provider must not be called")))
    assert run(vs.transcribe(b"RIFF....", "audio/wav")) == ""


def test_oversized_recordings_are_refused():
    with pytest.raises(vs.VoiceError) as e:
        run(vs.transcribe(b"x" * (settings.VOICE_MAX_AUDIO_MB * 1024 * 1024 + 1), "audio/wav"))
    assert e.value.status == 413


def test_endpoints_status_speak_transcribe(monkeypatch):
    fake_http(monkeypatch, lambda r: audio_reply() if "generateContent" in str(r.url) and "tts" in str(r.url)
              else Resp(200, json={"text": "hello mike"}))
    st = run(api.voice_status(USER))
    assert st["tts"] and st["stt"] and st["voices"][0]["id"] == "Sulafat"
    res = run(api.speak(api.SpeakIn(text="Hi there"), USER))
    assert res.media_type == "audio/wav" and res.body[:4] == b"RIFF"

    async def body():
        return vs.wav(PCM, 16000)
    req = SimpleNamespace(body=body, headers={"content-type": "audio/wav"})
    assert run(api.transcribe(req, "en", USER)) == {"text": "hello mike"}


def test_voice_endpoints_turn_provider_failures_into_clean_errors(monkeypatch):
    from fastapi import HTTPException
    fake_http(monkeypatch, lambda r: Resp(500, text="boom"))
    with pytest.raises(HTTPException) as e:
        run(api.speak(api.SpeakIn(text="Hi"), USER))
    assert e.value.status_code == 502


def test_spoken_conversation_style_reaches_the_model_only_in_voice_mode():
    from app.agents.orchestrator import Orchestrator
    from app.core.store import Store
    from app.tools.definitions import build_registry
    from app.tools.registry import ToolContext
    for voice in (False, True):
        llm = FakeLLM([say("Happy to help with that.")])
        orch = Orchestrator(build_registry(), llm, Store(":memory:"))
        run(orch.chat(ToolContext(sap=FakeSAP(sample_tables()), store=orch.store, user=USER), "How many open orders?", voice=voice))
        assert ("LIVE SPOKEN conversation" in llm.calls[0]["system"]) is voice
