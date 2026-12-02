"use client";

import { useEffect, useRef } from "react";

/** Spec 18.4: dashboard lists refresh every 20 s. Paused while the tab is hidden. */
export const POLL_MS = 20_000;

export function usePolling(callback: () => void, intervalMs: number = POLL_MS): void {
  const saved = useRef(callback);
  useEffect(() => {
    saved.current = callback;
  }, [callback]);

  useEffect(() => {
    const tick = () => {
      if (document.visibilityState === "visible") saved.current();
    };
    const id = window.setInterval(tick, intervalMs);
    document.addEventListener("visibilitychange", tick);
    return () => {
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [intervalMs]);
}
