/* Speech in/out using the browser's built-in Web Speech API (no server, no extra cost).
   Listening needs Chrome, Edge or Safari and a secure origin (https or localhost). */
(function () {
  "use strict";
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const synth = window.speechSynthesis;
  const state = { rec: null, token: 0, speaking: false };

  const supportsSTT = !!SR;
  const supportsTTS = !!(synth && window.SpeechSynthesisUtterance);

  /* ---------- voices ---------- */
  function voices() {
    return new Promise(resolve => {
      if (!supportsTTS) return resolve([]);
      const have = synth.getVoices();
      if (have.length) return resolve(have);
      const done = () => resolve(synth.getVoices());
      synth.addEventListener("voiceschanged", done, { once: true });
      setTimeout(done, 1500);
    });
  }

  function pickVoice(list, uri, lang) {
    return list.find(v => v.voiceURI === uri) ||
      list.find(v => v.lang === lang && v.default) ||
      list.find(v => v.lang === lang) ||
      list.find(v => v.lang && v.lang.slice(0, 2) === lang.slice(0, 2)) || null;
  }

  /* ---------- text for the ear ---------- */
  function cleanForSpeech(md, opts) {
    opts = opts || {};
    const maxChars = opts.maxChars || 500, tableRows = opts.tableRows || 0;
    let text = String(md || "").replace(/```[\s\S]*?```/g, " ");
    const out = [];
    const lines = text.split("\n");
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (/^\s*\|/.test(line)) {                        // markdown table block
        const block = [];
        while (i < lines.length && /^\s*\|/.test(lines[i])) block.push(lines[i++]);
        i--;
        const rows = block.filter(r => !/^\s*\|?[\s:|-]+\|?\s*$/.test(r))
          .map(r => r.trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim()));
        if (tableRows && rows.length > 1) {
          const body = rows.slice(1);
          body.slice(0, tableRows).forEach(r => out.push(r.filter(Boolean).join(", ") + "."));
          if (body.length > tableRows) out.push(`And ${body.length - tableRows} more rows on screen.`);
        }
        continue;
      }
      out.push(line);
    }
    text = out.join("\n")
      .replace(/^\s{0,3}#{1,6}\s*(.+)$/gm, "$1.")
      .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/https?:\/\/\S+/g, "")
      .replace(/(\*\*|__|\*|_|`|~~)/g, "")
      .replace(/^\s*[-*•]\s+(.+?)\s*$/gm, (_, t) => /[.!?:]$/.test(t) ? t : t + ".")
      .replace(/^\s*\d+[.)]\s+(.+?)\s*$/gm, (_, t) => /[.!?:]$/.test(t) ? t : t + ".")
      .replace(/^\s*>\s?/gm, "")
      .replace(/[|]/g, " ")
      .replace(/\s*\n\s*/g, " ")
      .replace(/\s{2,}/g, " ")
      .trim();
    if (text.length > maxChars) {
      const cut = text.slice(0, maxChars);
      const end = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("! "), cut.lastIndexOf("? "));
      text = (end > maxChars * 0.4 ? cut.slice(0, end + 1) : cut.replace(/\s+\S*$/, "") + "…");
      if (opts.moreHint) text += " " + opts.moreHint;
    }
    return text;
  }

  function sentences(text) {
    const parts = text.match(/[^.!?…]+[.!?…]*\s*/g) || [text];
    const chunks = [];
    for (const p of parts) {
      let s = p.trim();
      while (s.length > 220) {                           // keep chunks short: long utterances get cut off
        let at = s.lastIndexOf(",", 200); if (at < 60) at = s.lastIndexOf(" ", 200);
        if (at < 40) at = 200;
        chunks.push(s.slice(0, at + 1).trim()); s = s.slice(at + 1).trim();
      }
      if (s) chunks.push(s);
    }
    return chunks;
  }

  /* ---------- speaking ---------- */
  async function speak(text, o) {
    o = o || {};
    if (!supportsTTS || !text) { o.onend && o.onend(); return; }
    stopSpeaking();
    const my = ++state.token;
    const list = await voices();
    if (my !== state.token) return;
    const voice = pickVoice(list, o.voiceURI, o.lang || "en-US");
    const chunks = sentences(text);
    let i = 0;
    state.speaking = true;
    o.onstart && o.onstart();
    const finish = (err) => {
      if (my !== state.token) return;
      state.speaking = false; o.onend && o.onend(err);
    };
    const next = () => {
      if (my !== state.token) return;
      if (i >= chunks.length) return finish();
      const u = new SpeechSynthesisUtterance(chunks[i++]);
      if (voice) u.voice = voice;
      u.lang = (voice && voice.lang) || o.lang || "en-US";
      u.rate = o.rate || 1; u.pitch = 1;
      u.onend = next;
      u.onerror = e => (e.error === "canceled" || e.error === "interrupted") ? null : finish(e.error);
      synth.speak(u);
    };
    next();
  }

  function stopSpeaking() {
    state.token++;
    if (supportsTTS) synth.cancel();
    state.speaking = false;
  }

  /* ---------- listening ---------- */
  function listen(o) {
    if (!supportsSTT) { o.onError && o.onError("unsupported"); return null; }
    cancelListen();
    const rec = new SR();
    state.rec = rec;
    rec.lang = o.lang || "en-US";
    rec.interimResults = true;
    rec.continuous = false;
    rec.maxAlternatives = 1;
    let finalText = "", failed = null;
    rec.onresult = ev => {
      if (rec._dead) return;
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const r = ev.results[i];
        if (r.isFinal) finalText += r[0].transcript; else interim += r[0].transcript;
      }
      o.onInterim && o.onInterim((finalText + interim).trim());
    };
    rec.onerror = ev => { failed = ev.error; };
    rec.onend = () => {
      if (rec._dead) return;                       // cancelled by us: the caller already updated the UI
      if (state.rec === rec) state.rec = null;
      if (failed && failed !== "aborted") o.onError && o.onError(failed);
      else if (failed === "aborted") o.onCancel && o.onCancel();
      else if (finalText.trim()) o.onFinal && o.onFinal(finalText.trim());
      else o.onError && o.onError("no-speech");
    };
    try { rec.start(); o.onStart && o.onStart(); }
    catch (e) { state.rec = null; o.onError && o.onError("start-failed"); }
    return rec;
  }

  function cancelListen() {
    if (state.rec) { state.rec._dead = true; try { state.rec.abort(); } catch (e) { /* ignore */ } state.rec = null; }
  }

  window.MikeVoice = {
    supportsSTT, supportsTTS, voices, pickVoice, speak, stopSpeaking, listen, cancelListen,
    cleanForSpeech, sentences,
    get listening() { return !!state.rec; }, get speaking() { return state.speaking; },
  };
})();
