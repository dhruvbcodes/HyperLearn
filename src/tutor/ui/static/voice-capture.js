"use strict";

// AudioWorklet: hands the microphone's first channel to the page in small pieces.
class VoiceCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.piece = new Float32Array(2048);
    this.length = 0;
  }

  process([input]) {
    const channel = input[0];
    if (!channel) return true;
    if (this.length + channel.length > this.piece.length) {
      this.port.postMessage(this.piece.slice(0, this.length));
      this.length = 0;
    }
    this.piece.set(channel, this.length);
    this.length += channel.length;
    return true;
  }
}

registerProcessor("voice-capture", VoiceCapture);
