# TinyASR, vendored

On-device speech recognition from https://github.com/dkaraush/tinyasr, Apache-2.0 (see LICENSE).

- Source commit: `c2e03f26442ab2e4b9e14c3919a85eede2f86d84`
- The `.wasm` files are the upstream prebuilt ones, unchanged. Nothing is built here.
- `relaxed` is the relaxed SIMD build; it is used where the browser accepts it.

| File | Source | SHA-256 |
|---|---|---|
| `tinyasr.wasm` | `web/tinyasr.wasm` | `feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7` |
| `tinyasr-relaxed.wasm` | `web/tinyasr-relaxed.wasm` | `02f5b68c069a71596817992adfdfeb1657e979b39fdb9463c48ecbef7acf1e1d` |
| `LICENSE` | `LICENSE` | `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30` |

## Adapted code

`static/voice-worker.js` adapts how upstream's demo page (`web/index.html`, same commit, Apache-2.0)
calls the WebAssembly C API: instantiation with `env.now`, buffer handling, model loading and the
file transcription loop. It is rewritten for this app and changed: single thread only, one language,
size and hash checks, and Cache Storage.

## Model files (not vendored)

The browser downloads these from Hugging Face on first use, at revision
`0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239` of `TelegramMessenger/TinyASR`, and checks size and
SHA-256 before use. The voice activity detector is Silero VAD (MIT).

| File | Bytes | SHA-256 |
|---|---|---|
| `models/en-ru-uk.tzf.gz` | 33400935 | `5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53` |
| `models/silero_vad.onnx.gz` | 1936861 | `4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13` |
