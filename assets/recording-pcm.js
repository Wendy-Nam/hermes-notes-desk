class NotesDeskPcmProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 16000;
    this.buffer = new Int16Array(this.targetRate * 3);
    this.offset = 0;
    this.phase = 0;
    this.total = 0;
    this.count = 0;
    this.port.onmessage = ({data}) => {
      if (data !== "flush") return;
      this.sendChunk();
      this.port.postMessage("flushed");
    };
  }

  sendChunk() {
    if (this.offset === 0) return;
    const chunk = this.offset === this.buffer.length ? this.buffer : this.buffer.slice(0, this.offset);
    this.port.postMessage(chunk.buffer, [chunk.buffer]);
    this.buffer = new Int16Array(this.targetRate * 3);
    this.offset = 0;
  }

  process(inputs) {
    const channel = inputs[0]?.[0];
    if (!channel) return true;
    for (const sample of channel) {
      this.total += sample;
      this.count++;
      this.phase += this.targetRate;
      if (this.phase < sampleRate) continue;
      this.phase -= sampleRate;
      const level = Math.max(-1, Math.min(1, this.total / this.count));
      this.buffer[this.offset++] = level * (level < 0 ? 32768 : 32767);
      this.total = 0;
      this.count = 0;
      if (this.offset === this.buffer.length) this.sendChunk();
    }
    return true;
  }
}

registerProcessor("notes-desk-pcm", NotesDeskPcmProcessor);
