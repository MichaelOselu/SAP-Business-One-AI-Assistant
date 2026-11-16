"""Voice endpoints: natural speech out, accurate speech in."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.auth import current_user
from app.core.config import settings
from app.core.ratelimit import RateLimiter
from app.services import voice_service

router = APIRouter(prefix="/api/voice", tags=["Voice"])
_limiter = RateLimiter(settings.VOICE_RATE_LIMIT_PER_MIN, 60)


class SpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    voice: str | None = Field(default=None, max_length=30)


def _guard(user):
    wait = _limiter.check(user["username"])
    if wait:
        raise HTTPException(429, f"Voice is being used too quickly. Try again in {int(wait) + 1}s.")


@router.get("/status")
async def voice_status(user: dict = Depends(current_user)):
    return voice_service.status()


@router.post("/speak")
async def speak(body: SpeakIn, user: dict = Depends(current_user)):
    _guard(user)
    try:
        audio = await voice_service.speak(body.text, body.voice)
    except voice_service.VoiceError as exc:
        raise HTTPException(exc.status, str(exc))
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/transcribe")
async def transcribe(request: Request, lang: str | None = Query(default=None, max_length=10),
                     user: dict = Depends(current_user)):
    _guard(user)
    audio = await request.body()
    try:
        text = await voice_service.transcribe(audio, request.headers.get("content-type", "audio/wav"), lang)
    except voice_service.VoiceError as exc:
        raise HTTPException(exc.status, str(exc))
    return {"text": text}
