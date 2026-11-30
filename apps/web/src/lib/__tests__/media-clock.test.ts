import { describe, expect, it } from "vitest";
import { seekTimeInsideFrame, stepFrameTime, type SwingFrameTimeline } from "../media-clock";

const timeline: SwingFrameTimeline = {
  source: "original", clock: "observed_pts", stream_url: "/media",
  capture_rate_verified: false,
  playback_origin_pts_us: 100000,
  frame_pts_us: [100000, 116667, 139000, 143167, 150000],
};

describe("原片影格步進", () => {
  it("以實際變動間隔和播放起點步進", () => {
    expect(stepFrameTime(timeline, 0.016667, 1)).toBe(0.039);
    expect(stepFrameTime(timeline, 0.043167, -2)).toBe(0.016667);
    expect(stepFrameTime(timeline, 0.05, 1)).toBe(0.05);
  });

  it("資料不足時停用逐幀步進", () => {
    expect(stepFrameTime({ ...timeline, clock: "unavailable" }, 0, 1)).toBeNull();
  });

  it("定位到目標影格內並維持原始 PTS", () => {
    expect(seekTimeInsideFrame(timeline, 0.016667)).toBeCloseTo(0.017667);
    const short = { ...timeline, frame_pts_us: [100_000, 101_000, 101_100] };
    expect(seekTimeInsideFrame(short, 0.001)).toBeCloseTo(0.00105);
    expect(seekTimeInsideFrame(timeline, 0.04)).toBe(0.04);
    expect(seekTimeInsideFrame(null, 0.016667)).toBe(0.016667);
  });
});

it("只有轉碼有記錄的代理影格可傳入原片編修", async () => {
  const { originalPtsAt } = await import("../media-clock");
  const proxy = { ...timeline, source: "proxy" as const, original_pts_us: [420_000, null, 480_000] };
  expect(originalPtsAt(proxy, 0.016667)).toBeNull();
  expect(originalPtsAt(proxy, 0.039)).toBe(480_000);
  expect(originalPtsAt(timeline, 0.039)).toBe(139_000);
});

it("以原片的觀測 PTS 定位建議，包括時間零與非等距的影格", async () => {
  const { evidenceFrameTime } = await import("../media-clock");
  expect(evidenceFrameTime(timeline, 0)).toBe(0);
  expect(evidenceFrameTime(timeline, 16)).toBe(0.016667);
  expect(evidenceFrameTime(timeline, 40)).toBe(0.039);
  expect(evidenceFrameTime({ ...timeline, source: "proxy" }, 16)).toBeNull();
  expect(evidenceFrameTime({ ...timeline, frame_pts_us: [] }, 16)).toBeNull();
});
