"use strict";

// Voice answers for written questions. Audio is recorded and transcribed in this browser;
// nothing is uploaded. Reads app.js's `session` and watches the DOM it renders, so app.js
// needs no hooks.
(() => {
  const MAX_SECONDS = 5 * 60;
  const STALL_MS = 60_000;
  const SIMD_PROBE = new Uint8Array([
    0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0, 10, 10, 1, 8, 0, 65, 0, 253,
    15, 253, 98, 11,
  ]);
  const supported =
    typeof WebAssembly === "object" &&
    WebAssembly.validate(SIMD_PROBE) &&
    typeof Worker === "function" &&
    typeof AudioWorkletNode === "function" &&
    typeof OfflineAudioContext === "function" &&
    typeof DecompressionStream === "function" &&
    Boolean(navigator.mediaDevices?.getUserMedia) &&
    Boolean(globalThis.crypto?.subtle);
  const answer = document.getElementById("answer");
  const label = document.getElementById("answer-label");
  if (!supported || !answer || !label) return;

  const MESSAGES = {
    network: () =>
      navigator.onLine
        ? "Could not download what voice input needs. Check your connection and try again."
        : "You are offline. Connect once to download the speech model.",
    integrity: () => "The downloaded speech model failed its integrity check and was discarded.",
    engine: () => "Speech recognition stopped working in this browser. Try again.",
    denied: () =>
      "Microphone access is blocked. Allow it in your browser's site settings, then try again.",
    missing: () => "No microphone found.",
    busy: () => "The microphone could not start. Another app may be using it.",
    silence: () => "No speech heard.",
  };

  function make(tag, props) {
    return Object.assign(document.createElement(tag), props);
  }
  function micIcon() {
    const svg = "http://www.w3.org/2000/svg";
    const icon = document.createElementNS(svg, "svg");
    const path = document.createElementNS(svg, "path");
    const shape = { viewBox: "0 0 24 24", width: 16, height: 16, "aria-hidden": true, focusable: false };
    for (const [name, value] of Object.entries(shape)) icon.setAttribute(name, value);
    const line = {
      d: "M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": 1.8,
      "stroke-linecap": "round",
    };
    for (const [name, value] of Object.entries(line)) path.setAttribute(name, value);
    icon.append(path);
    return icon;
  }
  function button(text, kind) {
    return make("button", { type: "button", className: `btn btn-${kind}`, textContent: text });
  }

  const head = make("div", { className: "voice-head" });
  const speak = button("Speak", "secondary");
  speak.id = "speak";
  speak.hidden = true;
  speak.prepend(micIcon());
  label.before(head);
  head.append(label, speak);

  const panel = make("div", { id: "voice", className: "voice" });
  const status = make("p", { className: "voice-status" });
  status.setAttribute("role", "status");
  // The clock and percentages change too often to be read out, so they sit outside the live region.
  const detail = make("span", { className: "voice-detail" });
  const bar = make("progress", { max: 100, className: "voice-bar" });
  bar.setAttribute("aria-label", "Download progress");
  const download = button("Download", "primary");
  const stop = button("Stop", "primary");
  const cancel = button("Cancel", "quiet");
  const actions = make("div", { className: "voice-actions" });
  actions.append(download, stop, cancel);
  panel.append(status, detail, bar, actions);
  head.after(panel);

  const page = document.getElementById("view-practice");
  let worker = null;
  let engineReady = false;
  let job = null; // the attempt in progress; every step checks it is still the current one

  function questionKey() {
    const current = typeof session === "undefined" ? null : session;
    const open =
      current &&
      !document.getElementById("session").hidden &&
      current.status !== "completed" &&
      current.question.grader_type === "rubric";
    return open ? `${current.id} ${current.question.id} ${current.question.version}` : null;
  }

  function show(state, text = "", extra = "") {
    panel.dataset.state = state;
    status.textContent = text;
    detail.textContent = extra;
    bar.hidden = state !== "downloading";
    download.hidden = state !== "asking";
    stop.hidden = state !== "listening";
    actions.hidden = state === "idle" || state === "notice";
    speak.disabled = !actions.hidden;
  }

  // Ends an attempt: frees the microphone and audio, and stops a worker that is mid-task.
  function release(attempt) {
    clearInterval(attempt.clock);
    clearTimeout(attempt.stall);
    attempt.stream?.getTracks().forEach((track) => track.stop());
    attempt.node?.port.close();
    if (attempt.context && attempt.context.state !== "closed") attempt.context.close();
    attempt.pieces = [];
  }

  function dropWorker() {
    worker?.terminate();
    worker = null;
    engineReady = false;
  }

  function finish(message = "", focus = speak) {
    const attempt = job;
    if (!attempt) return;
    job = null;
    release(attempt);
    // A worker that is loading or writing cannot be interrupted, only ended.
    if (attempt.waiting) dropWorker();
    const hadFocus = panel.contains(document.activeElement) || document.activeElement === speak;
    show(message ? "notice" : "idle", message);
    if (focus === answer || hadFocus || document.activeElement === document.body) {
      if (!speak.hidden || focus === answer) focus.focus();
    }
  }

  const failed = (kind) => {
    if (kind === "engine" || kind === "integrity") dropWorker();
    finish(MESSAGES[kind]());
  };

  // One request to the worker. Replies arrive until `last`; silence for too long means it died.
  function ask(attempt, message, last, onProgress = () => {}, transfer = []) {
    attempt.waiting = true;
    return new Promise((resolve, reject) => {
      const crash = () => reject("engine");
      const watch = () => {
        clearTimeout(attempt.stall);
        attempt.stall = setTimeout(crash, STALL_MS);
      };
      if (!worker) {
        worker = new Worker("/static/voice-worker.js");
        engineReady = false;
      }
      worker.onerror = (event) => {
        event.preventDefault();
        reject(navigator.onLine ? "engine" : "network");
      };
      worker.onmessageerror = crash;
      worker.onmessage = ({ data }) => {
        if (job !== attempt) return;
        watch();
        if (data.type === "error") reject(data.kind);
        else if (data.type === last) {
          clearTimeout(attempt.stall);
          attempt.waiting = false;
          resolve(data);
        } else onProgress(data);
      };
      watch();
      worker.postMessage(message, transfer);
    });
  }

  async function guard(attempt, step) {
    try {
      await step();
    } catch (error) {
      if (job === attempt) failed(typeof error === "string" ? error : "engine");
    }
  }

  async function micBlocked() {
    try {
      return (await navigator.permissions.query({ name: "microphone" })).state === "denied";
    } catch {
      return false; // not every browser can say; getUserMedia will
    }
  }

  function start() {
    const key = questionKey();
    if (job || !key) return;
    const attempt = (job = { key, pieces: [] });
    // Made during the click so that browsers let it run.
    attempt.context = new AudioContext();
    show("preparing", "Getting ready…");
    cancel.focus();
    guard(attempt, async () => {
      if (await micBlocked()) throw "denied";
      if (job !== attempt) return;
      if (!engineReady) {
        const { cached } = await ask(attempt, { type: "check" }, "checked");
        if (job !== attempt) return;
        if (!cached) {
          show("asking", "Downloads the speech model once, 35 MB. Your voice stays on this device.");
          download.focus();
          return;
        }
      }
      await loadAndListen(attempt);
    });
  }

  async function loadAndListen(attempt) {
    if (!engineReady) {
      await ask(attempt, { type: "load" }, "ready", (data) => {
        if (data.type === "download" && panel.dataset.state === "downloading") {
          bar.value = data.percent;
          detail.textContent = `${data.percent}%`;
        } else if (data.type === "preparing") {
          show("preparing", "Getting ready…");
          cancel.focus();
        }
      });
      if (job !== attempt) return;
      engineReady = true;
    }
    await listen(attempt);
  }

  async function listen(attempt) {
    // The learner may have left during the download: never open the microphone unseen.
    if (page.hidden) return finish();
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      if (["NotAllowedError", "SecurityError"].includes(error.name)) throw "denied";
      if (["NotFoundError", "OverconstrainedError"].includes(error.name)) throw "missing";
      throw "busy";
    }
    // Cancelled while the permission prompt was open.
    if (job !== attempt) return stream.getTracks().forEach((track) => track.stop());
    attempt.stream = stream;
    if (page.hidden) return finish();
    try {
      await attempt.context.audioWorklet.addModule("/static/voice-capture.js");
    } catch {
      throw navigator.onLine ? "engine" : "network";
    }
    if (job !== attempt) return;
    attempt.node = new AudioWorkletNode(attempt.context, "voice-capture");
    attempt.node.port.onmessage = ({ data }) => attempt.pieces.push(data);
    attempt.context.createMediaStreamSource(stream).connect(attempt.node);
    await attempt.context.resume();
    if (job !== attempt) return;
    if (page.hidden) return finish();
    // The device was unplugged or access was withdrawn: keep what was heard.
    stream.getAudioTracks()[0].onended = () => write(attempt);

    const started = performance.now();
    const clock = () => {
      const seconds = Math.floor((performance.now() - started) / 1000);
      const minutes = Math.floor(seconds / 60);
      detail.textContent = `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
      if (seconds >= MAX_SECONDS) {
        attempt.limited = true;
        write(attempt);
      }
    };
    show("listening", "Listening");
    clock();
    attempt.clock = setInterval(clock, 250);
    stop.focus();
  }

  async function resample(pieces, rate) {
    const length = pieces.reduce((sum, piece) => sum + piece.length, 0);
    if (!length) return new Float32Array(0);
    const offline = new OfflineAudioContext(1, Math.ceil((length * 16000) / rate), 16000);
    const buffer = offline.createBuffer(1, length, rate);
    const channel = buffer.getChannelData(0);
    let offset = 0;
    for (const piece of pieces) {
      channel.set(piece, offset);
      offset += piece.length;
    }
    const source = offline.createBufferSource();
    source.buffer = buffer;
    source.connect(offline.destination);
    source.start();
    return (await offline.startRendering()).getChannelData(0);
  }

  function write(attempt) {
    if (job !== attempt || attempt.writing) return;
    attempt.writing = true;
    const { pieces } = attempt;
    const rate = attempt.context.sampleRate;
    release(attempt); // the microphone goes off the moment recording ends
    show("writing", "Writing…");
    cancel.focus();
    guard(attempt, async () => {
      const pcm = await resample(pieces, rate);
      if (job !== attempt) return;
      if (!pcm.some((sample) => Math.abs(sample) > 0.001)) return finish(MESSAGES.silence());
      const { text } = await ask(
        attempt,
        { type: "transcribe", pcm },
        "text",
        (data) => (detail.textContent = `${data.percent}%`),
        [pcm.buffer],
      );
      if (job !== attempt) return;
      if (attempt.key !== questionKey()) return finish();
      if (!text) return finish(MESSAGES.silence());
      append(text, attempt.limited);
    });
  }

  function append(text, limited) {
    const before = answer.value;
    const joined = before + (before && !/\s$/.test(before) ? " " : "") + text;
    const max = answer.maxLength > 0 ? answer.maxLength : Infinity;
    // Never leave half of a two-unit character at the cut.
    const kept = joined.length > max ? joined.slice(0, max).replace(/[\uD800-\uDBFF]$/, "") : joined;
    if (kept.length > before.length) answer.value = kept;
    answer.dispatchEvent(new Event("input", { bubbles: true }));
    let note = limited ? "Stopped at 5 minutes. " : "";
    if (kept.length < joined.length) {
      note += `The answer box holds ${max} characters, so the end of what you said was left out.`;
    } else note += "Added to your answer. Check it before you submit.";
    finish(note, answer);
  }

  speak.addEventListener("click", start);
  download.addEventListener("click", () => {
    const attempt = job;
    if (!attempt || panel.dataset.state !== "asking") return;
    // The first context may have idled out while the question was on screen.
    attempt.context.resume().catch(() => {});
    bar.value = 0;
    show("downloading", "Downloading the speech model", "0%");
    cancel.focus();
    guard(attempt, () => loadAndListen(attempt));
  });
  stop.addEventListener("click", () => job && write(job));
  cancel.addEventListener("click", () => finish());

  // A new question, a finished one or a logout ends the attempt and clears old messages.
  let key = null;
  function sync() {
    const next = questionKey();
    speak.hidden = !next;
    panel.hidden = !next;
    if (next === key) return;
    key = next;
    if (job && job.key !== next) finish();
    show("idle");
  }
  const observer = new MutationObserver(sync);
  observer.observe(document.getElementById("prompt"), { childList: true });
  observer.observe(document.getElementById("session"), { attributeFilter: ["hidden"] });
  observer.observe(document.getElementById("submit"), { attributeFilter: ["hidden"] });

  // Leaving the page ends a recording; what was said is still written into the answer.
  new MutationObserver(() => {
    if (page.hidden && job && panel.dataset.state === "listening") write(job);
  }).observe(page, { attributeFilter: ["hidden"] });

  function shutDown() {
    finish();
    dropWorker();
  }
  document.getElementById("logout").addEventListener("click", shutDown);
  window.addEventListener("pagehide", shutDown);
  show("idle");
  sync();
})();
