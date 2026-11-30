import Link from "next/link";
import { formatMsToTimestamp } from "@/lib/api";

interface TempoSample {
  count: number;
  median: number | null;
  minimum: number | null;
  maximum: number | null;
}

interface Props {
  focus?: { segment_id: string; sequence_no: number; time_ms: number; title: string; cue: string } | null;
  sourceName?: string;
  tempo?: { club: string; current: TempoSample; prior: TempoSample };
  summary?: string;
  pending: boolean;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
}

export function evidenceHref(segmentId: string, timeMs: number) {
  return `/swings/${encodeURIComponent(segmentId)}?evidence_ms=${timeMs}`;
}

function ratio(value: number) {
  return `${Number(value.toFixed(2))}:1`;
}

function tempoDescription(sample: TempoSample) {
  if (sample.median === null || sample.minimum === null || sample.maximum === null) {
    return `已有 ${sample.count} 球可用，累積 3 球即可比較。`;
  }
  const spread = sample.maximum === sample.minimum
    ? "這組量到的時間比相同"
    : `範圍 ${ratio(sample.minimum)} 到 ${ratio(sample.maximum)}`;
  return `${sample.count} 球 · 中位數 ${ratio(sample.median)} · ${spread}。`;
}

export default function SessionReviewFocus({ focus, sourceName, tempo, summary, pending, loading, error, onRetry }: Props) {
  return (
    <section aria-label="本場復盤" className="rounded-2xl border border-emerald-800 bg-[#0c1917] p-5">
      {pending || loading ? (
        <p role="status" className="text-sm text-emerald-100">{pending ? "正在分析影片，完成後會顯示本場復查重點。" : "正在讀取本場復盤…"}</p>
      ) : error ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm">
          <p>無法載入本場報告。{error}</p>
          <button onClick={onRetry} className="min-h-11 rounded-lg border border-emerald-600 px-3">重試</button>
        </div>
      ) : (
        <>
          <h2 className="text-lg font-bold text-white">{focus?.title || "本場復查重點"}</h2>
          <p className="mt-2 text-sm leading-relaxed text-emerald-100">{focus?.cue || summary || "完成影片分析後即可復盤。"}</p>
          {focus && sourceName && <p className="mt-2 break-all text-xs text-gray-300">來源影片 · {sourceName}</p>}
          {focus && (
            <Link href={evidenceHref(focus.segment_id, focus.time_ms)}
              className="mt-4 inline-flex min-h-11 items-center rounded-lg bg-emerald-700 px-4 text-sm font-bold text-white hover:bg-emerald-600">
              看這一格 · 第 {focus.sequence_no} 球 {formatMsToTimestamp(focus.time_ms, 3)}
            </Link>
          )}
          {tempo && (
            <div className="mt-4 border-t border-emerald-900 pt-3 text-sm text-emerald-100">
              <h3 className="font-semibold text-white">我的 {tempo.club} 上下桿時間比</h3>
              <p className="mt-1">本場 {tempoDescription(tempo.current)}</p>
              {tempo.prior.count > 0 && <p className="mt-1">過去同球桿 {tempoDescription(tempo.prior)}</p>}
            </div>
          )}
        </>
      )}
    </section>
  );
}
