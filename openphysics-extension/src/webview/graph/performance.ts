/** Opt-in frame sampling for the actual webview. No observer runs while idle. */
export function sampleGraphFrames(durationMs = 3000): Promise<Record<string, unknown>> {
  if (!Number.isFinite(durationMs) || durationMs < 100 || durationMs > 30000) {
    return Promise.reject(new Error("Frame sample duration must be 100–30000 ms"));
  }
  return new Promise((resolve) => {
    const start = performance.now();
    const intervals: number[] = [];
    let previous: number | undefined;
    let hidden = document.hidden;
    let frame: number;
    const visibility = () => { hidden ||= document.hidden; };
    const tick = (timestamp: number) => {
      if (previous !== undefined) intervals.push(timestamp - previous);
      previous = timestamp;
      frame = requestAnimationFrame(tick);
    };
    document.addEventListener("visibilitychange", visibility);
    frame = requestAnimationFrame(tick);
    setTimeout(() => {
      cancelAnimationFrame(frame);
      document.removeEventListener("visibilitychange", visibility);
      const sorted = intervals.sort((a, b) => a - b);
      const percentile = (fraction: number) => sorted.length
        ? sorted[Math.min(sorted.length - 1, Math.ceil(sorted.length * fraction) - 1)] : null;
      resolve({ requestedMs: durationMs, elapsedMs: performance.now() - start,
        intervals: sorted.length, medianMs: percentile(0.5), p95Ms: percentile(0.95),
        maxMs: sorted.at(-1) ?? null, intervalsOver25ms: sorted.filter((ms) => ms > 25).length,
        hiddenDuringSample: hidden, viewport: { width: innerWidth, height: innerHeight, devicePixelRatio },
        measurement: "requestAnimationFrame intervals; not GPU paint durations" });
    }, durationMs);
  });
}
