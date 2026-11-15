import { describe, expect, it } from "vitest";
import { stepFrameTime, type SwingFrameTimeline } from "../media-clock";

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
});

it("只有轉碼有記錄的代理影格可傳入原片編修", async () => {
  const { originalPtsAt } = await import("../media-clock");
  const proxy = { ...timeline, source: "proxy" as const, original_pts_us: [420_000, null, 480_000] };
  expect(originalPtsAt(proxy, 0.016667)).toBeNull();
  expect(originalPtsAt(proxy, 0.039)).toBe(480_000);
  expect(originalPtsAt(timeline, 0.039)).toBe(139_000);
});
