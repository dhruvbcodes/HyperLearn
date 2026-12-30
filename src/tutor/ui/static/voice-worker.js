"use strict";

// Speech recognition with TinyASR, off the main thread. It downloads and checks the model,
// loads the WebAssembly engine and turns 16 kHz mono audio into text. The calls into the engine
// are adapted from TinyASR's demo page (Apache-2.0); see vendor/tinyasr/README.md.

const BASE =
  "https://huggingface.co/TelegramMessenger/TinyASR/resolve/0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239/models/";
const FILES = [
  {
    url: `${BASE}en-ru-uk.tzf.gz`,
    size: 33400935,
    sha256: "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53",
  },
  {
    // Voice activity detection; the engine will not load without it.
    url: `${BASE}silero_vad.onnx.gz`,
    size: 1936861,
    sha256: "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13",
  },
];
const CACHE = "hyperlearn-voice-v1";
const LANGUAGE = "en";
const CHUNK = 5 * 16000;

let engine = null;
let models = 0;

const fail = (kind) => Object.assign(new Error(kind), { kind });

// Cache Storage can be missing or refuse to work (private windows, full disk).
async function openCache() {
  try {
    return await caches.open(CACHE);
  } catch {
    return null;
  }
}

async function isCached() {
  const cache = await openCache();
  if (!cache) return false;
  try {
    const hits = await Promise.all(FILES.map((file) => cache.match(file.url)));
    return hits.every(Boolean);
  } catch {
    return false;
  }
}

async function intact(bytes, { size, sha256 }) {
  if (bytes.byteLength !== size) return false;
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("") === sha256;
}

async function download(file, onBytes) {
  let response;
  try {
    response = await fetch(file.url, { credentials: "omit", referrerPolicy: "no-referrer" });
  } catch {
    throw fail("network");
  }
  if (!response.ok) throw fail("network");
  const bytes = new Uint8Array(file.size);
  const reader = response.body.getReader();
  let length = 0;
  for (;;) {
    let part;
    try {
      part = await reader.read();
    } catch {
      throw fail("network");
    }
    if (part.done) break;
    if (length + part.value.length > file.size) throw fail("integrity");
    bytes.set(part.value, length);
    length += part.value.length;
    onBytes(part.value.length);
  }
  if (length !== file.size || !(await intact(bytes, file))) throw fail("integrity");
  return bytes;
}

async function fetchChecked(file, cache, onBytes) {
  try {
    const hit = await cache?.match(file.url);
    if (hit) {
      const bytes = new Uint8Array(await hit.arrayBuffer());
      if (await intact(bytes, file)) {
        onBytes(bytes.length);
        return bytes;
      }
      await cache.delete(file.url);
    }
  } catch {
    // a broken cache is the same as an empty one
  }
  const bytes = await download(file, onBytes);
  try {
    await cache?.put(file.url, new Response(bytes));
  } catch {
    // no room: it will be downloaded again next time
  }
  return bytes;
}

async function gunzip(bytes) {
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

async function wasmBytes(name) {
  let response;
  try {
    response = await fetch(`/static/vendor/tinyasr/${name}`);
  } catch {
    throw fail("network");
  }
  if (!response.ok) throw fail("network");
  return response.arrayBuffer();
}

async function instantiate() {
  let bytes = await wasmBytes("tinyasr-relaxed.wasm");
  if (!WebAssembly.validate(bytes)) bytes = await wasmBytes("tinyasr.wasm");
  const env = { now: () => performance.now() / 1000 };
  return (await WebAssembly.instantiate(bytes, { env })).instance.exports;
}

// Memory can grow during any call, so views are made fresh each time.
function put(bytes) {
  const pointer = engine.tinyasr_alloc(bytes.length);
  new Uint8Array(engine.memory.buffer).set(bytes, pointer);
  return [pointer, bytes.length];
}

const free = ([pointer, length]) => engine.tinyasr_dealloc(pointer, length);

function readString(pointer) {
  const memory = new Uint8Array(engine.memory.buffer);
  return new TextDecoder().decode(memory.slice(pointer, memory.indexOf(0, pointer)));
}

async function load() {
  if (models) return;
  const cache = await openCache();
  const total = FILES.reduce((sum, file) => sum + file.size, 0);
  let done = 0;
  let shown = -1;
  const onBytes = (count) => {
    done += count;
    const percent = Math.floor((done / total) * 100);
    if (percent !== shown) postMessage({ type: "download", percent: (shown = percent) });
  };
  const files = [];
  for (const file of FILES) files.push(await fetchChecked(file, cache, onBytes));
  postMessage({ type: "preparing" });
  engine = await instantiate();
  const [model, vad] = await Promise.all(files.map(gunzip));
  const a = put(model);
  const v = put(vad);
  const error = put(new Uint8Array(256));
  models = engine.tinyasr_load(a[0], a[1], v[0], v[1], error[0], error[1]);
  [a, v, error].forEach(free);
  if (!models) throw fail("engine");
}

function transcribe(pcm) {
  const language = put(new TextEncoder().encode(`${LANGUAGE}\0`));
  const error = put(new Uint8Array(512));
  const file = engine.tinyasr_file_new(models, language[0], 0, error[0], error[1]);
  [language, error].forEach(free);
  if (!file) throw fail("engine");
  const words = [];
  const drain = () => {
    for (let next; (next = engine.tinyasr_file_next(file)); ) {
      words.push(...JSON.parse(readString(next)));
    }
  };
  for (let offset = 0; offset < pcm.length; offset += CHUNK) {
    const chunk = pcm.subarray(offset, offset + CHUNK);
    const pointer = engine.tinyasr_alloc(chunk.length * 4);
    new Float32Array(engine.memory.buffer, pointer, chunk.length).set(chunk);
    engine.tinyasr_file_push(file, pointer, chunk.length);
    engine.tinyasr_dealloc(pointer, chunk.length * 4);
    drain();
    const percent = Math.floor((Math.min(offset + CHUNK, pcm.length) / pcm.length) * 100);
    postMessage({ type: "writing", percent });
  }
  engine.tinyasr_file_finish(file);
  drain();
  engine.tinyasr_file_free(file);
  // `join` marks a word written onto the previous one without a space.
  return words
    .map((word, i) => (i && !word.join ? " " : "") + word.text)
    .join("")
    .trim();
}

onmessage = async ({ data }) => {
  try {
    if (data.type === "check") {
      postMessage({ type: "checked", cached: await isCached() });
    } else if (data.type === "load") {
      await load();
      postMessage({ type: "ready" });
    } else if (data.type === "transcribe") {
      postMessage({ type: "text", text: transcribe(data.pcm) });
    }
  } catch (error) {
    postMessage({ type: "error", kind: error.kind ?? "engine" });
  }
};
