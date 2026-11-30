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

export function originalPtsAt(
  timeline: SwingFrameTimeline | null,
  playbackSec: number,
): number | null {
  if (timeline?.clock !== "observed_pts" || !Number.isFinite(playbackSec)) return null;
  const current = Math.round(playbackSec * 1_000_000) + timeline.playback_origin_pts_us;
  const frames = timeline.frame_pts_us;
  let lo = 0;
  let hi = frames.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (frames[mid] <= current) lo = mid + 1;
    else hi = mid;
  }
  const index = lo - 1;
  if (index < 0) return null;
  const last = frames[frames.length - 1];
  if (current > last && current - last > 50_000) return null;
  return timeline.source === "original" ? frames[index] : timeline.original_pts_us?.[index] ?? null;
}

export function seekTimeInsideFrame(timeline: SwingFrameTimeline | null, playbackSec: number): number {
  if (!timeline || stepFrameTime(timeline, playbackSec, 0) !== playbackSec) return playbackSec;
  const next = stepFrameTime(timeline, playbackSec, 1);
  const previous = stepFrameTime(timeline, playbackSec, -1);
  const interval = next !== null && next > playbackSec
    ? next - playbackSec
    : playbackSec - (previous ?? playbackSec);
  // 整數微秒可能比容器的實際影格邊界早一點。只偏移播放定位，編修仍使用原片 PTS。
  return playbackSec + Math.min(0.001, interval / 2);
}

/** 偵測事件以整數毫秒記錄，定位最接近的原片 PTS。 */
export function evidenceFrameTime(timeline: SwingFrameTimeline, eventMs: number): number | null {
  if (timeline.source !== "original" || !Number.isFinite(eventMs)) return null;
  const sec = eventMs / 1000;
  const before = stepFrameTime(timeline, sec, 0);
  const after = stepFrameTime(timeline, sec, 1);
  if (before === null || after === null) return null;
  return Math.abs(after - sec) < Math.abs(before - sec) ? after : before;
}
