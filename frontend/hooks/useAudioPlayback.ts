"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { speakUrl } from "@/lib/api/voice";
import { DEFAULT_SPEECH_RATE, getSpeechRate, setSpeechRate, subscribeSpeechRate } from "@/lib/speechRate";

export function useAudioPlayback() {
  const [isSpeaking, setIsSpeaking] = useState(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const rate = useSyncExternalStore(subscribeSpeechRate, getSpeechRate, () => DEFAULT_SPEECH_RATE);

  // Apply a speed change immediately to audio that is already playing.
  useEffect(() => {
    if (audioRef.current) audioRef.current.playbackRate = rate;
  }, [rate]);

  const speak = useCallback((text: string) => {
    audioRef.current?.pause();
    const audio = new Audio(speakUrl(text));
    // Loading resets playbackRate to defaultPlaybackRate, so set both.
    audio.defaultPlaybackRate = getSpeechRate();
    audio.playbackRate = getSpeechRate();
    audioRef.current = audio;
    setIsSpeaking(true);
    audio.onended = () => setIsSpeaking(false);
    audio.onerror = () => setIsSpeaking(false);
    audio.play().catch(() => setIsSpeaking(false));
  }, []);

  const stop = useCallback(() => {
    audioRef.current?.pause();
    setIsSpeaking(false);
  }, []);

  return { isSpeaking, speak, stop, rate, setRate: setSpeechRate };
}
