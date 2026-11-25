import type { AudioBands, AudioSignalSnapshot } from "./types";

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return value < 0 ? 0 : value > 1 ? 1 : value;
}

export type AudioSignalBus = {
  setInput(level: number, bands?: AudioBands): void;
  setOutput(level: number, bands?: AudioBands): void;
  clearInput(): void;
  clearOutput(): void;
  clearAll(): void;
  read(): AudioSignalSnapshot;
};

/**
 * React の再レンダーを起こさずにマイク・TTS の音量と4帯域スペクトルを共有する信号バス。
 * 将来の Live2D リップシンクや VRM 表情制御も同じ snapshot を参照する。
 */
export function createAudioSignalBus(): AudioSignalBus {
  const inputBands: [number, number, number, number] = [0, 0, 0, 0];
  const outputBands: [number, number, number, number] = [0, 0, 0, 0];
  let inputLevel = 0;
  let outputLevel = 0;

  const snapshot: AudioSignalSnapshot = {
    inputLevel: 0,
    outputLevel: 0,
    inputBands,
    outputBands,
    source: "none",
  };

  const applyBands = (
    target: [number, number, number, number],
    level: number,
    bands?: AudioBands,
  ) => {
    if (bands) {
      target[0] = clamp01(bands[0]);
      target[1] = clamp01(bands[1]);
      target[2] = clamp01(bands[2]);
      target[3] = clamp01(bands[3]);
    } else {
      target[0] = level;
      target[1] = level * 0.85;
      target[2] = level * 0.65;
      target[3] = level * 0.45;
    }
  };

  return {
    setInput(level: number, bands?: AudioBands) {
      inputLevel = clamp01(level);
      applyBands(inputBands, inputLevel, bands);
    },
    setOutput(level: number, bands?: AudioBands) {
      outputLevel = clamp01(level);
      applyBands(outputBands, outputLevel, bands);
    },
    clearInput() {
      inputLevel = 0;
      inputBands[0] = 0;
      inputBands[1] = 0;
      inputBands[2] = 0;
      inputBands[3] = 0;
    },
    clearOutput() {
      outputLevel = 0;
      outputBands[0] = 0;
      outputBands[1] = 0;
      outputBands[2] = 0;
      outputBands[3] = 0;
    },
    clearAll() {
      this.clearInput();
      this.clearOutput();
    },
    read(): AudioSignalSnapshot {
      snapshot.inputLevel = inputLevel;
      snapshot.outputLevel = outputLevel;
      snapshot.source =
        outputLevel > 0.005 ? "tts" : inputLevel > 0.005 ? "mic" : "none";
      return snapshot;
    },
  };
}
