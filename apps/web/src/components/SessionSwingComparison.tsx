"use client";

import { useEffect, useRef, useState } from "react";
import type { SwingSegmentItem } from "@/lib/api";

export type SwingAlignment = "natural" | "top" | "impact";

function anchor(swing: SwingSegmentItem, alignment: SwingAlignment): number | null {
  if (alignment === "natural") return swing.start_ms / 1000;
  const names = alignment === "top" ? ["top"] : ["impact_estimated", "impact"];
  for (const name of names) {
    const found = swing.events?.find((event) => event.event_name === name);
    if (found && found.time_ms >= swing.start_ms && found.time_ms <= swing.end_ms) {
      return found.time_ms / 1000;
    }
  }
  return null;
}

export default function SessionSwingComparison({
  a, b, alignment, onAlignment,
}: {
  a: SwingSegmentItem;
  b: SwingSegmentItem;
  alignment: SwingAlignment;
  onAlignment: (alignment: SwingAlignment) => void;
}) {
  const left = useRef<HTMLVideoElement>(null);
  const right = useRef<HTMLVideoElement>(null);
  const [rate, setRate] = useState(1);
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState("");
  const anchorA = anchor(a, alignment);
  const anchorB = anchor(b, alignment);
  const available = anchorA !== null && anchorB !== null && a.id !== b.id;
  const startOffset = available ? Math.max(a.start_ms / 1000 - anchorA, b.start_ms / 1000 - anchorB) : 0;
  const endOffset = available ? Math.min(a.end_ms / 1000 - anchorA, b.end_ms / 1000 - anchorB) : 0;

  useEffect(() => {
    left.current?.pause();
    right.current?.pause();
    setPlaying(false);
    setError("");
  }, [a.id, b.id, alignment]);

  useEffect(() => {
    if (!playing || anchorA === null || anchorB === null) return;
    let frame = 0;
    const tick = () => {
      const first = left.current;
      const second = right.current;
      if (!first || !second) return;
      const timelinePosition = first.currentTime - anchorA;
      if (timelinePosition >= endOffset) {
        first.pause();
        second.pause();
        setPlaying(false);
        return;
      }
      const errorSec = second.currentTime - (anchorB + timelinePosition);
      if (!second.seeking && Number.isFinite(errorSec)) {
        if (Math.abs(errorSec) > 0.12) second.currentTime = anchorB + timelinePosition;
        else second.playbackRate = rate * Math.max(0.95, Math.min(1.05, 1 - errorSec));
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, anchorA, anchorB, endOffset, rate]);

  const toggle = async () => {
    const first = left.current;
    const second = right.current;
    if (!first || !second || anchorA === null || anchorB === null) return;
    if (playing) {
      first.pause();
      second.pause();
      setPlaying(false);
      return;
    }
    setError("");
    try {
      first.currentTime = anchorA + startOffset;
      second.currentTime = anchorB + startOffset;
      first.playbackRate = second.playbackRate = rate;
      await Promise.all([first.play(), second.play()]);
      setPlaying(true);
    } catch {
      first.pause();
      second.pause();
      setError("影片尚未能同步播放，請重試。");
    }
  };

  const topAvailable = anchor(a, "top") !== null && anchor(b, "top") !== null;
  const impactAvailable = anchor(a, "impact") !== null && anchor(b, "impact") !== null;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <label htmlFor="alignment">對齊依據</label>
        <select id="alignment" value={alignment} onChange={(e) => onAlignment(e.target.value as SwingAlignment)}
          className="min-h-11 rounded-lg border border-gray-700 bg-black px-2">
          <option value="natural">片段起點</option>
          <option value="top" disabled={!topAvailable}>上桿頂點</option>
          <option value="impact" disabled={!impactAvailable}>估計擊球</option>
        </select>
        <label htmlFor="comparison-speed">速度</label>
        <select id="comparison-speed" value={rate} onChange={(e) => {
          const next = Number(e.target.value);
          setRate(next);
          if (left.current) left.current.playbackRate = next;
          if (right.current) right.current.playbackRate = next;
        }} className="min-h-11 rounded-lg border border-gray-700 bg-black px-2">
          <option value="1">1×</option><option value="0.5">0.5×</option><option value="0.25">0.25×</option>
        </select>
        <button type="button" disabled={!available || endOffset <= startOffset} onClick={toggle}
          className="min-h-11 rounded-lg bg-emerald-700 px-3 disabled:opacity-50">
          {playing ? "暫停" : "同步播放"}
        </button>
      </div>
      {(!topAvailable || !impactAvailable) && <p className="text-xs text-gray-400">缺少雙方都有的事件時，該種對齊方式暫停使用。</p>}
      {error && <p role="alert" className="text-sm text-red-300">{error}</p>}
      <div className="grid gap-2 sm:grid-cols-2">
        {([a, b] as const).map((swing, index) => (
          <div key={`${index}:${swing.id}`}>
            <p className="text-xs text-gray-300">{index === 0 ? "基準球" : "對照球"} · 第 {swing.sequence_no} 球</p>
            <video ref={index === 0 ? left : right} preload="metadata" playsInline muted
              onLoadedMetadata={(event) => { event.currentTarget.currentTime = swing.start_ms / 1000; }}
              src={`/api/videos/${swing.video_id}/stream`}
              className="aspect-video w-full rounded-lg bg-black object-contain" />
          </div>
        ))}
      </div>
    </div>
  );
}
