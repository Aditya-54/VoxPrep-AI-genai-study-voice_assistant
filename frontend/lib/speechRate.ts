export const SPEECH_RATES = [0.75, 1, 1.25, 1.5, 1.75, 2] as const;
export const DEFAULT_SPEECH_RATE = 1.25;

const STORAGE_KEY = "voxprep-speech-rate";
const listeners = new Set<() => void>();
// Keeps the choice for this visit when localStorage is unavailable.
let fallbackRate = DEFAULT_SPEECH_RATE;

export function getSpeechRate(): number {
  try {
    const saved = Number(localStorage.getItem(STORAGE_KEY));
    if (SPEECH_RATES.some((r) => r === saved)) return saved;
  } catch {
    // storage blocked
  }
  return fallbackRate;
}

export function setSpeechRate(rate: number) {
  fallbackRate = rate;
  try {
    localStorage.setItem(STORAGE_KEY, String(rate));
  } catch {
    // storage blocked
  }
  listeners.forEach((notify) => notify());
}

export function subscribeSpeechRate(notify: () => void) {
  listeners.add(notify);
  return () => {
    listeners.delete(notify);
  };
}
