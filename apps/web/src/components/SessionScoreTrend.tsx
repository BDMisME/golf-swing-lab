"use client";

import { useState } from "react";
import Link from "next/link";
import type { SwingSegmentItem } from "@/lib/api";

const metrics = [
  ["overall", "綜合動作分"], ["spine_tilt_stability", "軀幹前傾"],
  ["head_stability", "頭部位移"], ["tempo_consistency", "節奏一致性"],
] as const;

export default function SessionScoreTrend({ swings, delta }: { swings: SwingSegmentItem[]; delta: number | null }) {
  const [metric, setMetric] = useState<string>("overall");
  const comparable = swings.filter((s) => s.overall_score !== null);
  if (delta === null) {
    return <p className="text-sm text-gray-400">累積至少 6 球同版本的有效分數後即可比較前後半組。</p>;
  }
  const points = swings.map((s, i) => {
    const score = s.overall_score === null || metric === "overall" ? s.overall_score : s.subscores?.[metric]?.score;
    const x = 25 + 550 * i / Math.max(1, swings.length - 1);
    return { s, x, score, y: typeof score === "number" ? 110 - score : null };
  });
  const path = points.map((p, i) => p.y === null ? "" : `${i && points[i-1].y !== null ? "L" : "M"}${p.x} ${p.y}`).join(" ");
  return (
    <section className="space-y-3 rounded-xl border border-gray-800 p-4 text-sm">
      <h3 className="font-semibold text-white">本場動作分變化</h3>
      <p>共 {comparable.length} 球，後半組綜合均分較前半組{delta >= 0 ? "增加" : "減少"} {Math.abs(delta)} 分。</p>
      <div className="flex flex-wrap gap-2">{metrics.map(([key, label]) =>
        <button type="button" key={key} onClick={() => setMetric(key)} aria-pressed={metric === key}
          className={`rounded-lg px-3 py-2 ${metric === key ? "bg-emerald-700 text-white" : "bg-gray-800"}`}>{label}</button>)}</div>
      <svg viewBox="0 0 600 135" className="w-full" aria-label={`${metrics.find(([key]) => key === metric)?.[1]}逐球分數`}>
        <path d={path} fill="none" stroke="#34d399" strokeWidth="2" />
        {points.map(({ s, x, y, score }) => y !== null && <Link key={s.id} href={`/swings/${s.id}`} aria-label={`第 ${s.sequence_no} 球 ${score} 分`}>
          <circle cx={x} cy={y} r="4" fill="#6ee7b7" /><text x={x} y={y - 5} textAnchor="middle" fontSize="10" fill="white">{score}</text>
        </Link>)}
      </svg>
    </section>
  );
}
