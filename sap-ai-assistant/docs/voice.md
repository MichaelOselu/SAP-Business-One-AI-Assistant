# Voice conversation (v1.1)

## Using it
Click the **wave button** next to the microphone in the chat box. A full-screen conversation opens:

1. MIKE greets you and listens. Just talk.
2. When you pause (default 1 second, adjustable in Settings), MIKE thinks and answers out loud, in short natural sentences.
3. **Interrupt any time by speaking**; he stops and listens. Say "stop" to hush him, or "goodbye" to end the call. You can also tap the orb, press Space, or click Interrupt. Esc ends the conversation.
4. Everything said also appears in the normal chat, with charts and proposals as usual. Spoken answers are shorter than written ones; the details stay on screen.

Settings (gear icon): pick MIKE's voice (16 natural voices, e.g. Sulafat is warm, Achird friendly, Aoede breezy, Charon informative), the pause length, and whether you may interrupt. **Test voice** plays a sample and tells you the exact reason if the natural voice is unavailable.

## What it uses
| Part | Provider | Setting |
|---|---|---|
| MIKE's voice | Gemini text-to-speech | `GEMINI_API_KEY`, `VOICE_TTS_MODEL` (default `gemini-2.5-flash-preview-tts`; `gemini-3*` models use Google's newer Interactions API automatically) |
| Listening | Groq Whisper (`whisper-large-v3-turbo`) | `GROQ_API_KEY`; without it Gemini transcribes |
| Backup | Your browser's own voice and recognition | automatic |

If the natural voice fails (key, quota, network) MIKE speaks with the browser voice for the next two minutes instead of going silent, and tells you why. Without any key, the conversation still works in Chrome/Edge/Safari using the browser's built-in recognition, but you cannot interrupt him.

## Good to know
* **Use headphones** for the best interrupting. On speakers, MIKE can hear himself; the browser's echo cancellation helps, and you can turn interrupting off in Settings.
* **Privacy:** your voice is recorded in the browser only while you are talking, sent over your MIKE server to Groq/Gemini for transcription, and never stored by MIKE. The text of MIKE's answers is sent to Gemini to be spoken. Decide whether that suits your company's data policy; the original typed chat is unchanged and the voice features can be switched off with `VOICE_ENABLED=false`.
* **Limits:** Gemini's text-to-speech models are in preview and free-tier limits are low; for daily use enable billing on the Gemini key. Rate limit per user: `VOICE_RATE_LIMIT_PER_MIN`.
* The microphone needs a secure origin (https, or http://localhost).
* Answers in voice mode use the same SAP tools and the same fact-checking as typed chat; MIKE still cannot post anything without approval in the Proposals panel.
