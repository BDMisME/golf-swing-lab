import type { components } from "../../../../packages/contracts/generated";

export type SwingFrameTimeline = components["schemas"]["SwingFrameTimeline"];

export function stepFrameTime(
  timeline: SwingFrameTimeline,
  playbackSec: number,
  delta: number,
): number | null {
  const frames = timeline.frame_pts_us;
  if (timeline.clock !== "observed_pts" || !frames.length || !Number.isFinite(playbackSec)) {
    return null;
  }
  const current = Math.round(playbackSec * 1_000_000) + timeline.playback_origin_pts_us;
  let low = 0;
  let high = frames.length;
  while (low < high) {
    const mid = (low + high) >>> 1;
    if (frames[mid] <= current) low = mid + 1;
    else high = mid;
  }
  const index = Math.max(0, Math.min(frames.length - 1, low - 1 + delta));
  return (frames[index] - timeline.playback_origin_pts_us) / 1_000_000;
}
