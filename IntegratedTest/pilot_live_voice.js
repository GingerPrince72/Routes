const HANDOFF_MS = 25000;
const PREVIEW_GRACE_MS = 2000;
const RATE = 16000;
const FRAME = 1024;
const MAX_FRAMES = Math.floor(RATE * 14 / FRAME);

const workletSource = [
  "class RouteMic extends AudioWorkletProcessor {",
  " constructor() { super(); this.frame = new Float32Array(1024); this.used = 0; this.clock = 0; this.sum = 0; this.count = 0; }",
  " process(inputs) {",
  "   const samples = inputs[0]?.[0];",
  "   if (samples) for (const sample of samples) {",
  "     this.sum += sample; this.count++; this.clock += 16000;",
  "     if (this.clock < sampleRate) continue;",
  "     this.clock -= sampleRate;",
  "     this.frame[this.used++] = this.sum / this.count;",
  "     this.sum = 0; this.count = 0;",
  "     if (this.used === this.frame.length) {",
  "       this.port.postMessage(this.frame, [this.frame.buffer]);",
  "       this.frame = new Float32Array(1024); this.used = 0;",
  "     }",
  "   }",
  "   return true;",
  " }",
  "}",
  "registerProcessor('route-mic', RouteMic);"
].join("\n");

export function wav64(frames) {
  const size = frames.reduce((n, f) => n + f.length, 0) * 2;
  const buffer = new ArrayBuffer(44 + size);
  const bytes = new Uint8Array(buffer);
  const header = new DataView(buffer);
  for (const [offset, tag] of [[0, "RIFF"], [8, "WAVEfmt "], [36, "data"]]) {
    for (let i = 0; i < tag.length; i++) bytes[offset + i] = tag.charCodeAt(i);
  }
  for (const [offset, val] of [[4, 36 + size], [16, 16], [24, RATE], [28, RATE * 2], [40, size]]) {
    header.setUint32(offset, val, true);
  }
  for (const [offset, val] of [[20, 1], [22, 1], [32, 2], [34, 16]]) {
    header.setUint16(offset, val, true);
  }
  let offset = 44;
  for (const frame of frames) for (const sample of frame) {
    header.setInt16(offset, Math.max(-1, Math.min(1, sample)) * (sample < 0 ? 32768 : 32767), true);
    offset += 2;
  }
  let binary = "";
  for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(binary);
}

let shared;
const TRANSCRIPT_LIMIT = 2400;

// getRandomValues is available on plain HTTP too: typed requests still work.
function eventId() {
  const values = crypto.getRandomValues(new Uint32Array(4));
  return [...values].map(word => word.toString(16).padStart(8, "0")).join("");
}

function isVisible(button) {
  if (document.hidden || !button?.isConnected || !(button.checkVisibility?.() ?? button.getClientRects().length)) return false;
  for (let item = button; item; item = item.parentElement || item.getRootNode()?.host) {
    if (item.tagName === "DETAILS" && !item.open) return false;
  }
  return true;
}

class Chat {
  constructor() {
    this.phase = "off";
    this.status = "Chat is off.";
    this.serial = 0;
    this.queue = [];
    this.supported = Boolean(window.isSecureContext && (window.AudioContext || window.webkitAudioContext)
      && window.AudioWorkletNode && navigator.mediaDevices?.getUserMedia);
    this.hidden = () => { if (document.hidden) this.stop("Chat is off."); };
    document.addEventListener("visibilitychange", this.hidden);
  }
  render(message = this.status) {
    this.status = message;
    if (!this.view) return;
    this.view.button.setAttribute("aria-pressed", String(this.phase !== "off"));
    this.view.button.disabled = !this.supported;
    this.view.button.textContent = this.phase === "off" ? "Chat" : "Cancel chat";
    const expanded = this.phase !== "off" || Boolean(this.view.data.heard?.trim());
    this.view.details.hidden = !expanded;
    this.view.button.setAttribute("aria-expanded", String(expanded));
    this.view.draft.readOnly = ["starting","processing"].includes(this.phase);
    this.view.status.textContent = this.supported ? this.status : (window.isSecureContext ? "Microphone capture is not supported in this browser. You can type instead."
      : "Microphone access requires HTTPS or localhost. You can still type here.");
  }
  bind(view) {
    clearTimeout(this.detachTimer);
    this.view = view;
    if (this.draftAck && this.draftAck === view.data.reply_id) {
      this.draftAck = null;
      this.edited = false;
    }
    this.render();
    view.draft.value = this.edited ? this.editText : (typeof view.data.heard === "string" ? view.data.heard : "");
    view.button.onclick = () => this.phase === "off" ? this.start() : this.stop("Chat is off.");
    view.draft.oninput = () => {
      if (this.phase === "off") {
        this.draftAck = null;
        this.edited = true;
        this.editText = view.draft.value;
        return;
      }
      if (this.phase !== "listening" && this.phase !== "editing") return;
      this.phase = "editing";
      this.gate(false);
      this.clearFrames();
      this.edited = true;
      this.editText = view.draft.value;
      this.render("Editing what Routes heard. Press Enter to send.");
    };
    view.draft.onkeydown = event => {
      if (event.key !== "Enter" || event.shiftKey || (!view.draft.value.trim() && !this.edited)) return;
      event.preventDefault();
      const text = view.draft.value.trim().slice(0, TRANSCRIPT_LIMIT);
      if (this.phase === "off") {
        this.draftAck = eventId();
        view.send("turn", { id: this.draftAck, text, edit: true });
      } else if (this.phase === "listening" || this.phase === "editing") {
        this.finalTurn({ text, edit: true });
      }
    };
    this.syncData(view.data);
    if (this.phase === "listening" && this.talking && !this.edited && this.previewText) {
      view.draft.value = this.displayPreview(this.previewText);
    }
  }
  displayPreview(words) {
    return [this.view?.data.heard, words].filter(Boolean).join("\n").slice(0, TRANSCRIPT_LIMIT);
  }
  syncData(data) {
    if (this.preview && data.preview_id === this.preview.id) {
      const current = this.preview.segment === this.segment && this.phase === "listening";
      this.preview = null;
      clearTimeout(this.previewTimer);
      if (current && data.preview_text) {
        this.previewText = data.preview_text;
        if (this.view && !this.edited) this.view.draft.value = this.displayPreview(data.preview_text);
      }
      this.flushQueue();
    }
    const id = data.reply_id;
    if (!id || id === this.lastReply) return;
    this.lastReply = id;
    if (this.pending?.id === id && this.phase !== "off") {
      const wasPaused = this.pending.start || this.pending.edit;
      this.pending = null;
      clearTimeout(this.replyTimer);
      if (data.finished) { this.stop("Chat is off."); return; }
      if (wasPaused) this.enable(data.displayed);
      else {
        this.phase = "listening";
        if (this.queue.length) this.dispatch(this.queue.shift());
        else this.render(data.displayed || (this.talking ? "Listening to your request…" : "Listening locally."));
      }
    }
  }
  detach(view) {
    if (this.view !== view) return;
    this.view = null;
    // A Streamlit update tears down the old renderer before mounting the new
    // one. Keep the same capture session during that brief handover.
    this.detachTimer = setTimeout(() => {
      if (this.view) return;
      this.stop("Chat is off.");
      document.removeEventListener("visibilitychange", this.hidden);
      if (shared === this) shared = null;
    }, 1400);
  }
  start() {
    if (!this.supported || !isVisible(this.view?.button)) return;
    this.serial++;
    window.speechSynthesis?.cancel();
    const correction = this.edited ? this.view.draft.value.trim().slice(0, TRANSCRIPT_LIMIT) : null;
    this.draftAck = null;
    this.phase = "starting";
    this.render("Starting Chat. Allow microphone access if your browser asks.");
    const serial = this.serial;
    this.startupTimer = setTimeout(() => {
      if (this.serial === serial && this.phase === "starting") {
        this.stop("Microphone did not start. Check this page's microphone permission and try again.");
      }
    }, 12000);
    this.sendTurn(correction === null ? { start: true } : { start: true, draft: correction });
    void this.acquire(this.serial);
  }
  async acquire(serial) {
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      let audio;
      try { audio = new Audio({ sampleRate: RATE }); }
      catch { audio = new Audio(); }
      this.context = audio;
      const resumed = audio.resume().then(() => true, () => false);
      const media = await navigator.mediaDevices.getUserMedia({ audio: {
        channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true
      }});
      if (this.serial !== serial) { media.getTracks().forEach(track => track.stop()); return; }
      this.stream = media;
      this.gate(false);
      if (audio.sampleRate < RATE || !audio.audioWorklet) throw new Error("Audio unavailable");
      const code = URL.createObjectURL(new Blob([workletSource], { type: "text/javascript" }));
      try { await audio.audioWorklet.addModule(code); }
      finally { URL.revokeObjectURL(code); }
      if (!await resumed) throw new Error("Audio unavailable");
      if (serial !== this.serial) return;
      for (const track of media.getAudioTracks()) track.addEventListener("ended", () => {
        if (serial === this.serial) this.stop("Microphone disconnected. Chat is off.");
      });
      this.source = audio.createMediaStreamSource(media);
      this.node = new window.AudioWorkletNode(audio, "route-mic");
      this.source.connect(this.node);
      this.node.connect(audio.destination); // The worklet outputs silence.
      this.node.port.onmessage = ({ data }) => this.frame(data);
      if (!this.pending && this.phase === "starting") this.enable();
    } catch {
      if (serial === this.serial) this.stop("Microphone unavailable. Check this page’s microphone permission.");
    }
  }
  gate(enabled) {
    if (this.stream) for (const track of this.stream.getAudioTracks()) track.enabled = enabled;
  }
  stop(message) {
    this.serial++;
    this.phase = "off";
    clearTimeout(this.startupTimer);
    this.pending = this.preview = null;
    this.queue = [];
    this.gate(false);
    clearTimeout(this.replyTimer);
    clearTimeout(this.previewTimer);
    if (this.node) { this.node.port.onmessage = null; this.node.disconnect(); this.node = null; }
    if (this.source) { this.source.disconnect(); this.source = null; }
    if (this.stream) { this.stream.getTracks().forEach(track => track.stop()); this.stream = null; }
    if (this.context) { void this.context.close().catch(() => {}); this.context = null; }
    this.clearFrames();
    this.render(message);
  }
  clearFrames() {
    this.segment = (this.segment || 0) + 1;
    this.previewText = "";
    this.edited = false;
    this.lead = []; this.frames = []; this.talking = false;
    this.quiet = 0; this.loud = 0; this.noise = 0.003;
    this.nextPreview = 20;
  }
  enable(message) {
    if (!this.node || this.phase === "off") return;
    if (document.hidden || (this.view && !isVisible(this.view.button))) {
      this.stop("Chat is off.");
      return;
    }
    clearTimeout(this.startupTimer);
    this.clearFrames();
    this.phase = "listening";
    this.gate(true);
    this.render(message || "Listening locally.");
  }
  frame(frame) {
    if (this.phase === "off") return;
    if (document.hidden || (this.view && !isVisible(this.view.button))) {
      this.stop("Chat is off.");
      return;
    }
    if (this.phase !== "listening" && !(this.phase === "processing" && !this.pending?.edit)) return;
    const level = Math.sqrt(frame.reduce((sum, x) => sum + x*x, 0) / FRAME);
    const voiced = level >= Math.max(0.007, this.noise * 2.5);
    if (!this.talking) {
      this.lead.push(frame);
      if (this.lead.length > 5) this.lead.shift();
      if (!voiced) this.noise = this.noise * 0.94 + level * 0.06;
      this.loud = voiced ? this.loud + 1 : 0;
      if (this.loud < 2) return;
      this.frames = this.lead;
      this.talking = true;
        this.render("Listening to your request…");
      return;
    }
    this.frames.push(frame);
    this.quiet = voiced ? 0 : this.quiet + 1;
    if (this.quiet >= 11 || this.frames.length >= MAX_FRAMES) {
      if (this.quiet >= 11) this.frames.splice(-Math.max(1,this.quiet-3));
      if (this.frames.length < 5) {
        this.clearFrames();
        this.render("Listening locally.");
      } else this.finalTurn({ audio: wav64(this.frames) });
      return;
    }
    // A partial transcript is a display-only hint. It cannot change the route.
    // Avoid competing with the final turn during a natural pause or a yes/no.
    if (!this.pending && !this.preview && this.view && this.quiet === 0
        && this.frames.length >= this.nextPreview) {
      const id = eventId();
      this.preview = { id, segment: this.segment };
      this.nextPreview = this.frames.length + 24;
      this.previewTimer = setTimeout(() => {
        if (this.preview?.id !== id) return;
        this.preview = null;
        this.flushQueue();
      }, PREVIEW_GRACE_MS);
      this.view.send("preview", { id, audio: wav64(this.frames) });
    }
  }
  finalTurn(fields) {
    this.clearFrames();
    // Keep capturing while the previous phrase is locally transcribed.
    // Once Stop is recognised, stop() drops queued audio without searching it.
    if (this.pending || this.preview) {
      if (this.queue.length < 6) this.queue.push(fields);
      else this.render("Too much speech at once. Pause briefly, then repeat the last phrase.");
      return;
    }
    this.dispatch(fields);
  }
  flushQueue() {
    // Streamlit trigger updates can replace each other. Let the display-only
    // preview acknowledge first, but don't lose the final turn if it fails.
    if (!this.pending && !this.preview && this.queue.length && this.phase !== "off")
      this.dispatch(this.queue.shift());
  }
  dispatch(fields) {
    this.phase = "processing";
    this.render("Writing what you said…");
    this.sendTurn(fields);
  }
  sendTurn(fields) {
    if (!this.view) { this.stop("Chat closed. Microphone is off."); return; }
    const id = eventId();
    this.pending = { id, start: fields.start === true, edit: fields.edit === true };
    clearTimeout(this.replyTimer);
    this.replyTimer = setTimeout(() => {
      if (this.pending?.id === id) this.stop("No reply. Chat is off.");
    }, HANDOFF_MS);
    this.view.send("turn", { id, ...fields });
  }
}

export default function connect({ parentElement, setTriggerValue, data = {} }) {
  const view = {
    button: parentElement.querySelector(".voice-mic"),
    status: parentElement.querySelector(".voice-status"),
    details: parentElement.querySelector("#voice-details"),
    draft: parentElement.querySelector("#voice-transcript"),
    send: setTriggerValue,
    data
  };
  if (!shared) shared = new Chat();
  const chat = shared;
  chat.bind(view);
  return () => chat.detach(view);
}
