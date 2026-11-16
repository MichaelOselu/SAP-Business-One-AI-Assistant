/* Natural voice + live conversation for MIKE.
   - say(): speaks with the server's natural (neural) voice, falling back to the browser voice if that is unavailable.
   - start(): a phone-call style conversation: MIKE listens, notices when you stop talking, answers out loud, and you can
     interrupt him by simply speaking. Audio is recorded in the browser, sent to the server for transcription, and
     never stored. No build step; plain browser APIs. */
(function () {
  "use strict";
  const V = window.MikeVoice;
  let host = null;                                   // set by init(): { token, ask, settings, toast, h }
  const T = { status: null, audio: null, token: 0, failed: false, failedAt: 0 };

  function init(h) { host = h; }
  async function loadStatus(force) {
    if (T.status && !force) return T.status;
    try { T.status = await host.api("/api/voice/status"); } catch (e) { T.status = { tts: false, stt: false, voices: [] }; }
    return T.status;
  }
  function serverVoiceOn() {
    const st = T.status; if (!st || !st.tts || !host.settings().nvoice) return false;
    return !(T.failed && Date.now() - T.failedAt < 120000);          // after a failure, use the browser voice for a while
  }

  async function authFetch(path, opts) {
    opts = opts || {};
    const res = await fetch(path, Object.assign({}, opts, { headers: Object.assign({ Authorization: "Bearer " + host.token() }, opts.headers || {}) }));
    if (!res.ok) {
      let d = ""; try { d = (await res.json()).detail; } catch (e) { /* not json */ }
      const err = new Error(d || ("Voice request failed (" + res.status + ")")); err.status = res.status; throw err;
    }
    return res;
  }

  /* ---------- speaking (natural voice, sentence by sentence, with look-ahead) ---------- */
  function chunksOf(text) {
    const parts = V.sentences(text), out = []; let cur = "";
    for (const p of parts) {
      if (cur && (cur + " " + p).length > 240) { out.push(cur); cur = p; } else cur = cur ? cur + " " + p : p;
    }
    if (cur) out.push(cur);
    return out;
  }
  function fetchAudio(text, voice) {
    return authFetch("/api/voice/speak", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, voice }) })
      .then(r => r.blob());
  }
  function stopSay() {
    T.token++;
    if (T.audio) { try { T.audio.pause(); } catch (e) { /* ignore */ } T.audio.src = ""; T.audio = null; }
    V.stopSpeaking();
  }
  /* o: { rate, onstart, onend, onfallback(reason) } */
  async function say(text, o) {
    o = o || {};
    stopSay();
    const my = ++T.token, set = host.settings();
    const finish = err => { if (my === T.token) { T.audio = null; o.onend && o.onend(err); } };
    if (!text) return finish();
    await loadStatus();
    if (!serverVoiceOn()) return browserSay(text, o, my, finish);

    const chunks = chunksOf(text);
    let next = fetchAudio(chunks[0], set.nvoice);
    try {
      for (let i = 0; i < chunks.length; i++) {
        const blob = await next;
        if (my !== T.token) return;
        if (i + 1 < chunks.length) next = fetchAudio(chunks[i + 1], set.nvoice);      // prepare the next sentence while this one plays
        await new Promise((resolve, reject) => {
          const a = new Audio(URL.createObjectURL(blob));
          T.audio = a; a.playbackRate = set.rate || 1;
          a.onended = () => { URL.revokeObjectURL(a.src); resolve(); };
          a.onerror = () => reject(new Error("The audio could not be played."));
          a.onpause = () => { if (my !== T.token) resolve(); };
          if (i === 0) o.onstart && o.onstart();
          a.play().catch(reject);
        });
        if (my !== T.token) return;
      }
      finish();
    } catch (e) {
      if (my !== T.token) return;
      if (e.status !== 429) { T.failed = true; T.failedAt = Date.now(); }
      o.onfallback && o.onfallback(e.message);
      browserSay(text, o, my, finish, true);
    }
  }
  function browserSay(text, o, my, finish, started) {
    if (!V.supportsTTS) return finish();
    V.speak(text, { lang: host.settings().lang, voiceURI: host.settings().voiceURI, rate: host.settings().rate,
      onstart: () => { if (!started) o.onstart && o.onstart(); }, onend: err => { if (my === T.token) finish(err); } });
  }
  const speaking = () => !!T.audio || V.speaking;

  /* ---------- audio helpers ---------- */
  function downsample(chunks, inRate, outRate) {
    let n = 0; for (const c of chunks) n += c.length;
    const all = new Float32Array(n); let o = 0; for (const c of chunks) { all.set(c, o); o += c.length; }
    const ratio = inRate / outRate, len = Math.floor(all.length / ratio), out = new Int16Array(len);
    for (let i = 0; i < len; i++) {
      const a = Math.floor(i * ratio), b = Math.min(all.length, Math.floor((i + 1) * ratio));
      let s = 0; for (let k = a; k < b; k++) s += all[k];
      const v = Math.max(-1, Math.min(1, s / Math.max(1, b - a)));
      out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
    }
    return out;
  }
  function wavBlob(pcm, rate) {
    const buf = new ArrayBuffer(44 + pcm.length * 2), dv = new DataView(buf);
    const w = (o, s) => { for (let i = 0; i < s.length; i++) dv.setUint8(o + i, s.charCodeAt(i)); };
    w(0, "RIFF"); dv.setUint32(4, 36 + pcm.length * 2, true); w(8, "WAVEfmt "); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true);
    dv.setUint16(22, 1, true); dv.setUint32(24, rate, true); dv.setUint32(28, rate * 2, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true);
    w(36, "data"); dv.setUint32(40, pcm.length * 2, true);
    new Int16Array(buf, 44).set(pcm);
    return new Blob([buf], { type: "audio/wav" });
  }

  /* ---------- the live conversation ---------- */
  const L = { on: false, state: "idle", ui: null, stream: null, ctx: null, proc: null, src: null, pre: [], rec: null,
    floor: 0.006, speechRun: 0, speechMs: 0, silenceMs: 0, muted: false, turn: 0, busy: false, browserSTT: false };
  const PRE_MS = 700;

  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function buildUI() {
    const root = el("div", "vc"); root.setAttribute("role", "dialog"); root.setAttribute("aria-modal", "true"); root.setAttribute("aria-label", "Voice conversation with MIKE");
    const top = el("div", "vc-top"); top.append(el("span", "vc-title", "MIKE · voice conversation"));
    const close = el("button", "vc-x", "✕"); close.type = "button"; close.setAttribute("aria-label", "End conversation"); close.title = "End (Esc)"; top.appendChild(close);
    const orb = el("button", "orb"); orb.type = "button"; orb.setAttribute("aria-label", "Tap to finish speaking or to interrupt");
    orb.append(el("i"), el("i"), el("i"));
    const status = el("div", "vc-status", "Starting…"); status.setAttribute("aria-live", "polite");
    const you = el("div", "vc-you"), mike = el("div", "vc-mike");
    const acts = el("div", "vc-actions");
    const mute = el("button", "btn", "Mute mic"); mute.type = "button";
    const skip = el("button", "btn", "Interrupt"); skip.type = "button";
    const end = el("button", "btn primary", "End conversation"); end.type = "button";
    acts.append(mute, skip, end);
    const tip = el("div", "vc-tip", "Just talk. Pause when you're done and MIKE answers. Speak while he's talking to interrupt. Headphones give the best results.");
    root.append(top, orb, status, you, mike, acts, tip);
    document.body.appendChild(root);
    const ui = { root, orb, status, you, mike, mute, skip, tip };
    close.onclick = end.onclick = () => stop();
    skip.onclick = () => interrupt();
    mute.onclick = () => setMuted(!L.muted);
    orb.onclick = () => { if (L.state === "listening" && L.rec) finishUtterance(); else if (L.state === "speaking") interrupt(); };
    return ui;
  }
  function setState(s, text) {
    L.state = s; if (!L.ui) return;
    L.ui.root.dataset.state = s;
    L.ui.status.textContent = text || ({ listening: "Listening…", hearing: "I'm listening…", thinking: "Thinking…", speaking: "Speaking · talk to interrupt" }[s] || "");
    L.ui.skip.disabled = !(s === "speaking" || s === "thinking");
  }
  function setMuted(m) {
    L.muted = m; if (L.stream) L.stream.getAudioTracks().forEach(t => { t.enabled = !m; });
    L.ui.mute.textContent = m ? "Unmute mic" : "Mute mic"; L.ui.root.classList.toggle("muted", m);
    if (m) setState("listening", "Mic muted");
  }

  async function start() {
    if (L.on) return;
    await loadStatus(true);
    const st = T.status, nav = navigator.mediaDevices;
    L.browserSTT = !(st.stt && nav && nav.getUserMedia && (window.AudioContext || window.webkitAudioContext));
    if (L.browserSTT && !V.supportsSTT) { host.toast("Voice conversation needs a microphone and Chrome, Edge or Safari.", 7000); return; }
    L.on = true; L.turn = 0; L.busy = false; L.muted = false; L.rec = null; L.pre = []; L.floor = 0.006; L.speechRun = 0;
    L.ui = buildUI(); document.documentElement.classList.add("vc-open");
    document.addEventListener("keydown", onKey, true);
    if (!L.browserSTT) {
      try { await openMic(); } catch (e) {
        const denied = e && (e.name === "NotAllowedError" || e.name === "SecurityError");
        host.toast(denied ? "Microphone access is blocked. Click the lock icon in the address bar and allow the microphone." : "No microphone was found.", 8000);
        return stop();
      }
    }
    setState("listening");
    L.ui.tip.textContent = L.browserSTT ? "Using your browser's speech recognition (no interrupting while MIKE speaks). Add a GROQ_API_KEY on the server for faster, more accurate listening."
      : L.ui.tip.textContent;
    const hello = host.greeting ? host.greeting() : "";
    if (hello) { L.ui.mike.textContent = hello; await speakTurn(hello); } else beginListening();
  }
  function onKey(e) {
    if (!L.on) return;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); stop(); }
    else if (e.key === " " && document.activeElement === document.body) { e.preventDefault(); if (L.state === "speaking") interrupt(); else if (L.rec) finishUtterance(); }
  }

  async function openMic() {
    L.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
    const AC = window.AudioContext || window.webkitAudioContext;
    L.ctx = new AC(); if (L.ctx.state === "suspended") await L.ctx.resume();
    L.src = L.ctx.createMediaStreamSource(L.stream);
    L.proc = L.ctx.createScriptProcessor(2048, 1, 1);
    const sink = L.ctx.createGain(); sink.gain.value = 0;
    L.proc.onaudioprocess = ev => onAudio(new Float32Array(ev.inputBuffer.getChannelData(0)), ev.inputBuffer.sampleRate);
    L.src.connect(L.proc); L.proc.connect(sink); sink.connect(L.ctx.destination);
  }

  function onAudio(buf, rate) {
    if (!L.on) return;
    let sum = 0; for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
    const rms = Math.sqrt(sum / buf.length), dt = buf.length / rate * 1000;
    if (L.ui) L.ui.root.style.setProperty("--lvl", Math.min(1, rms * 9).toFixed(3));
    L.rate = rate;
    if (L.muted || L.state === "thinking") return;

    const speakingNow = L.state === "speaking";
    const thr = Math.max(0.012, L.floor * 3.2) * (speakingNow ? 1.8 : 1);
    const loud = rms > thr;
    if (!loud && !L.rec) L.floor = L.floor * 0.97 + rms * 0.03;                 // learn the room's background noise

    if (L.rec) {
      L.rec.push(buf); L.rec.ms += dt;
      if (loud) { L.speechMs += dt; L.silenceMs = 0; } else L.silenceMs += dt;
      const wait = host.settings().pause || 1000;
      if (L.silenceMs >= wait || L.rec.ms > 30000) finishUtterance();
      return;
    }
    L.pre.push(buf); let ms = 0, keep = 0;
    for (let i = L.pre.length - 1; i >= 0; i--) { ms += L.pre[i].length / rate * 1000; keep++; if (ms >= PRE_MS) break; }
    if (L.pre.length > keep) L.pre.splice(0, L.pre.length - keep);
    L.speechRun = loud ? L.speechRun + dt : Math.max(0, L.speechRun - dt * 2);
    const need = speakingNow ? (host.settings().barge === false ? Infinity : 420) : 140;
    if (L.speechRun >= need && (L.state === "listening" || speakingNow)) {
      if (speakingNow) { stopSay(); }
      L.rec = L.pre.slice(); L.rec.ms = ms; L.pre = []; L.speechMs = L.speechRun; L.silenceMs = 0; L.speechRun = 0;
      setState("hearing");
    }
  }

  async function finishUtterance() {
    const chunks = L.rec; if (!chunks) return;
    const speechMs = L.speechMs; L.rec = null; L.speechRun = 0;
    if (speechMs < 350) { setState("listening"); return; }                      // a cough or a door, not speech
    setState("thinking", "Listening…");
    const pcm = downsample(chunks, L.rate || 48000, 16000), blob = wavBlob(pcm, 16000), my = ++L.turn;
    let text = "";
    try {
      const r = await authFetch("/api/voice/transcribe?lang=" + encodeURIComponent((host.settings().lang || "en-US").slice(0, 2)),
        { method: "POST", headers: { "Content-Type": "audio/wav" }, body: blob });
      text = ((await r.json()).text || "").trim();
    } catch (e) {
      if (!L.on || my !== L.turn) return;
      host.toast("I couldn't hear that clearly: " + e.message, 6000);
      return beginListening();
    }
    if (!L.on || my !== L.turn) return;
    if (!text || (speechMs < 900 && /^(thank you|thanks|you|bye|okay|\.)\W*$/i.test(text))) return beginListening();   // silence / background hallucination
    handleText(text);
  }

  function beginListening() {
    if (!L.on) return;
    L.rec = null; L.pre = []; L.speechRun = 0;
    if (L.browserSTT) {
      setState("listening");
      V.listen({ lang: host.settings().lang, onInterim: t => { L.ui.you.textContent = t; },
        onFinal: t => handleText(t), onCancel: () => {},
        onError: code => { if (!L.on) return; if (code === "no-speech") return setTimeout(beginListening, 300); host.toast("Listening stopped: " + code, 6000); stop(); } });
    } else setState("listening", L.muted ? "Mic muted" : undefined);
  }

  const END = /^(goodbye|good bye|bye( bye)?|end( the)? (call|conversation)|that'?s all|that is all|stop listening|we'?re done|thanks,? that'?s all)\W*$/i;
  const HUSH = /^(stop|cancel|never ?mind|be quiet|quiet|hold on|wait|okay,? stop|ok,? stop)\W*$/i;
  async function handleText(text) {
    if (!L.on) return;
    L.ui.you.textContent = text; L.ui.mike.textContent = "";
    if (END.test(text)) { await speakTurn("Alright. Talk soon."); return stop(); }
    if (HUSH.test(text)) return beginListening();
    setState("thinking");
    L.busy = true;
    let r = null;
    const my = L.turn;
    try { r = await host.ask(text); } catch (e) { r = null; }
    L.busy = false;
    if (!L.on || my !== L.turn) return;
    if (!r || r.isError) { const msg = "Sorry, I couldn't get that. Could you say it again?"; L.ui.mike.textContent = msg; return speakTurn(msg); }
    const spoken = host.spoken(r);
    L.ui.mike.textContent = (r.answer || "").replace(/[*_`#>|]/g, "").slice(0, 400);
    await speakTurn(spoken);
  }

  function speakTurn(text) {
    return new Promise(resolve => {
      if (!L.on) return resolve();
      setState("speaking");
      say(text, { rate: host.settings().rate,
        onfallback: why => host.toast("Natural voice unavailable, using the browser voice. " + why, 7000),
        onend: () => { resolve(); if (L.on && L.state !== "hearing") setTimeout(beginListening, 250); } });
    });
  }
  function interrupt() {
    if (!L.on) return;
    if (L.state === "thinking") { L.turn++; L.busy = false; }
    stopSay(); beginListening();
  }

  function stop() {
    if (!L.on && !L.ui) return;
    L.on = false; L.turn++; stopSay(); V.cancelListen();
    document.removeEventListener("keydown", onKey, true);
    try { if (L.proc) { L.proc.disconnect(); L.proc.onaudioprocess = null; } if (L.src) L.src.disconnect(); } catch (e) { /* ignore */ }
    if (L.stream) L.stream.getTracks().forEach(t => t.stop());
    if (L.ctx) try { L.ctx.close(); } catch (e) { /* ignore */ }
    L.stream = L.ctx = L.proc = L.src = null; L.rec = null; L.pre = [];
    if (L.ui) { L.ui.root.remove(); L.ui = null; }
    document.documentElement.classList.remove("vc-open");
    host.onEnd && host.onEnd();
  }

  window.MikeLive = { init, start, stop, say, stopSay, loadStatus, speaking, serverVoiceOn,
    get active() { return L.on; }, get status() { return T.status; }, resetFailure() { T.failed = false; } };
})();
