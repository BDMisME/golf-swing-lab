"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import SessionScoreTrend from "@/components/SessionScoreTrend";
import SessionReviewFocus, { evidenceHref } from "@/components/SessionReviewFocus";
import SessionSwingComparison, { type SwingAlignment } from "@/components/SessionSwingComparison";
import { useParams, useRouter } from "next/navigation";
import {
  API_BASE_URL,
  apiFetch,
  formatCoverageStatus,
  formatMsToTimestamp,
  SwingSegmentItem,
} from "@/lib/api";

export default function SessionDetailPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const sessionId = params.id;

  const [sessionData, setSessionData] = useState<any>(null);
  const [swings, setSwings] = useState<SwingSegmentItem[]>([]);
  const [report, setReport] = useState<any>(null);
  const [rankingTab, setRankingTab] = useState<
    "posture" | "tempo" | "finish" | "ig"
  >("posture");
  const [compareIds, setCompareIds] = useState<[string, string]>(["", ""]);
  const [alignment, setAlignment] = useState<SwingAlignment>("natural");
  const [manualStartMs, setManualStartMs] = useState(1000);
  const [manualEndMs, setManualEndMs] = useState(4200);
  const [exportMsg, setExportMsg] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [reportLoading, setReportLoading] = useState(true);
  const [reportError, setReportError] = useState<string | null>(null);
  const [sessionError, setSessionError] = useState("");
  const [manualError, setManualError] = useState("");
  const [listError, setListError] = useState(false);
  const requestSequence = useRef(0);
  const [selectedVideoId, setSelectedVideoId] = useState("");
  const [previewSwingId, setPreviewSwingId] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    const request = ++requestSequence.current;
    try {
      const s = await apiFetch<any>(`/api/sessions/${sessionId}`);
      if (request !== requestSequence.current) return;
      setSessionData(s);
      setSessionError("");

      if (s.videos && s.videos.length > 0) {
        const results = await Promise.allSettled(
          s.videos.map((video: { id: string }) =>
            apiFetch<{ items: SwingSegmentItem[] }>(`/api/videos/${video.id}/swings`)
          )
        );
        if (request !== requestSequence.current) return;
        setListError(results.some((entry) => entry.status === "rejected"));
        const list = results.flatMap((entry) => entry.status === "fulfilled" ? entry.value.items || [] : []);
        setSwings(list);
        const query = new URLSearchParams(window.location.search);
        const [left, right] = (query.get("compare") || "").split(",");
        const exists = (id: string) => list.some((swing) => swing.id === id);
        setCompareIds((previous) => {
          const first = exists(left) ? left : exists(previous[0]) ? previous[0] : list[0]?.id || "";
          const second = exists(right) && right !== first ? right
            : exists(previous[1]) && previous[1] !== first ? previous[1]
            : list.find((swing) => swing.id !== first)?.id || "";
          return [first, second];
        });
        const mode = query.get("align");
        if (mode === "top" || mode === "impact" || mode === "natural") setAlignment(mode);
      }

      // 立即解鎖時間軸與切球清單渲染！
      setLoading(false);

      if (s.videos?.some((v: any) => ["queued", "running"].includes(v.latest_job?.status))) {
        setReport(null);
        return;
      }
      setReportLoading(true);
      setReportError(null);
      try {
        const result = await apiFetch<any>(`/api/sessions/${sessionId}/report`);
        if (request === requestSequence.current) setReport(result);
      } catch (error: any) {
        if (request === requestSequence.current) {
          setReport(null);
          setReportError(error.message);
        }
      } finally {
        if (request === requestSequence.current) setReportLoading(false);
      }
    } catch (err: any) {
      if (request !== requestSequence.current) return;
      setSessionError(err.message || "載入場次失敗");
      if (String(err.message).includes("401")) {
        router.push("/login");
      }
      setLoading(false);
    }
  }, [sessionId, router]);

  useEffect(() => {
    loadAll();
    return () => { requestSequence.current++; };
  }, [loadAll]);

  useEffect(() => {
    const hasPendingJob = sessionData?.videos?.some(
      (v: any) =>
        v.latest_job &&
        ["queued", "running"].includes(v.latest_job.status)
    );
    if (!hasPendingJob) return;
    const timer = setInterval(() => {
      loadAll();
    }, 2500);
    return () => clearInterval(timer);
  }, [sessionData, loadAll]);

  const handleTriggerAnalyze = async (videoId: string, force = false) => {
    await apiFetch(`/api/videos/${videoId}/analyze?force=${force}`, {
      method: "POST",
    });
    await loadAll();
  };

  const handleToggleLabel = async (swId: string, currentLabel: string) => {
    const nextLabel = currentLabel === "practice_swing" ? "valid_swing" : "practice_swing";
    await apiFetch(`/api/swings/${swId}`, {
      method: "PATCH",
      body: JSON.stringify({ label: nextLabel }),
    });
    await loadAll();
  };

  const handleAddManualSwing = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!sessionData?.videos?.length) return;
    const vidId = primaryVideo.id;
    setManualError("");
    try {
      await apiFetch(`/api/videos/${vidId}/swings`, {
        method: "POST",
        body: JSON.stringify({
          start_ms: Number(manualStartMs),
          end_ms: Number(manualEndMs),
          label: "swing_candidate",
          ball_strike_status: "strike_unknown",
          notes: "使用者於時間軸手動新增片段",
        }),
      });
      await loadAll();
    } catch (err: any) {
      setManualError(err.message || "新增片段失敗");
    }
  };

  const handleDeleteSwing = async (swingId: string) => {
    await apiFetch(`/api/swings/${swingId}`, { method: "DELETE" });
    await loadAll();
  };

  const handleExportHighlight = async (layout: "original" | "9:16") => {
    const targetIds = currentRankList.slice(0, 3).map((item) => item.segment_id);
    if (!targetIds.length) {
      setExportMsg("此分類目前沒有可匯出的精選球。");
      return;
    }

    setExportMsg("正在建立 MP4 匯出任務...");
    try {
      const exp = await apiFetch<{ id: string; state?: string; status?: string }>("/api/exports", {
        method: "POST",
        body: JSON.stringify({
          segment_ids: targetIds,
          layout,
          format: "mp4",
        }),
      });
      const stateLabel = exp.state || exp.status || "queued";
      setExportMsg(
        `已建立匯出任務 (${layout === "9:16" ? "9:16 直式社群版" : "原始比例"})，狀態：${stateLabel}。可至「匯出中心」下載 MP4。`
      );
    } catch (err: any) {
      setExportMsg(`建立匯出任務失敗：${err?.message || err}`);
    }
  };

  if (loading) {
    return (
      <div className="py-16 text-center text-sm text-gray-400">
        載入練習場次與時間軸分析資料中...
      </div>
    );
  }

  if (!sessionData) {
    return (
      <div className="py-16 text-center text-sm text-red-300">
        {sessionError || "找不到該練習場次資料"} <button className="p-2 underline" onClick={loadAll}>重試</button>
      </div>
    );
  }

  const videos = sessionData.videos || [];
  const primaryVideo = videos.find((v: { id: string }) => v.id === selectedVideoId) || videos[0];
  const clipLabel = (s: SwingSegmentItem) => {
    const index = videos.findIndex((v: { id: string }) => v.id === s.video_id);
    return `${videos.length > 1 ? `影片 ${index + 1} · ` : ""}第 ${s.sequence_no} 球`;
  };
  const videoSwings = swings.filter((swing) => swing.video_id === primaryVideo?.id);
  const pending = videos.some((v: any) => ["queued", "running"].includes(v.latest_job?.status));
  const reportReady = !pending && !reportLoading && !reportError;
  const durationMs = Math.max(1000, primaryVideo?.duration_ms || 16000);
  const selectComparison = (ids: [string, string], mode = alignment) => {
    setCompareIds(ids);
    setAlignment(mode);
    const url = new URL(window.location.href);
    url.searchParams.set("compare", ids.join(","));
    url.searchParams.set("align", mode);
    window.history.replaceState(null, "", url);
  };

  const swingA = swings.find((s) => s.id === compareIds[0]);
  const swingB = swings.find((s) => s.id === compareIds[1]);
  const currentRankList: any[] = report?.rankings?.[rankingTab] || [];

  return (
    <div className="space-y-6">
      {/* 場次標頭 */}
      <section className="flex flex-col justify-between gap-4 rounded-2xl border border-emerald-900/60 bg-[#0d151c] p-5 sm:flex-row sm:items-center">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded bg-emerald-600/20 px-2 py-0.5 text-xs font-bold text-emerald-300 border border-emerald-500/40">
              {sessionData.club}
            </span>
            <span className="text-xs text-gray-400">
              {sessionData.date} · {sessionData.handedness === "right" ? "右打" : "左打"} · {sessionData.camera_angle} 視角
            </span>
          </div>
          <h1 className="mt-1 text-xl font-bold text-white">
            {sessionData.title}
          </h1>
          {sessionData.notes && <p className="mt-1 text-sm text-gray-400">{sessionData.notes}</p>}
        </div>

      </section>

      <SessionReviewFocus focus={report?.review_focus} tempo={report?.summary?.personal_tempo}
        sourceName={videos.length > 1 ? videos.find((v: { id: string }) => v.id === report?.review_focus?.video_id)?.original_name : undefined}
        summary={report?.coach_report?.summary} pending={pending} loading={reportLoading}
        error={reportError} onRetry={loadAll} />
      <details className="rounded-xl border border-gray-800 bg-[#0d141a] px-4 py-2">
        <summary className="cursor-pointer py-2 text-sm font-semibold">影片重掃與精選匯出</summary>
        <div className="mt-3 flex flex-wrap gap-2">
          {primaryVideo && (
            <button
              onClick={() => handleTriggerAnalyze(primaryVideo.id, true)}
              className="rounded-xl border border-emerald-600/50 bg-emerald-950/50 px-3 py-2 text-xs font-semibold text-emerald-300 hover:bg-emerald-600 hover:text-white"
            >
              重新掃描分析 (保留人工校正)
            </button>
          )}
          {currentRankList.length > 0 && <p className="w-full text-sm text-gray-300">
            {{ posture: "姿勢", tempo: "節奏", finish: "收桿", ig: "畫面" }[rankingTab]}精選順序 · {currentRankList.slice(0, 3).map((item) => {
              const swing = swings.find((s) => s.id === item.segment_id);
              return swing ? clipLabel(swing) : "球段載入中";
            }).join(" → ")}
          </p>}
          <button
            onClick={() => handleExportHighlight("original")}
            disabled={!currentRankList.length || !reportReady}
            className="rounded-xl bg-emerald-600 px-3 py-2 text-xs font-bold text-white hover:bg-emerald-500 disabled:opacity-40"
          >
            匯出精選原始比例 MP4
          </button>
          <button
            onClick={() => handleExportHighlight("9:16")}
            disabled={!currentRankList.length || !reportReady}
            className="rounded-xl bg-amber-600 px-3 py-2 text-xs font-bold text-white hover:bg-amber-500 disabled:opacity-40"
          >
            匯出 9:16 直式社群短片
          </button>
        </div>
      </details>
      {listError && <p role="alert">部分影片的球段未載入。<button onClick={loadAll} className="p-2 underline">重新載入</button></p>}
      {exportMsg && (
        <div className="flex items-center justify-between rounded-xl border border-emerald-500/40 bg-emerald-950/40 px-4 py-3 text-xs text-emerald-200">
          <span>{exportMsg}</span>
          <Link href="/exports" className="font-bold underline">
            前往匯出中心 &rarr;
          </Link>
        </div>
      )}

      {/* 影片與佇列狀態 */}
      {primaryVideo?.latest_job && primaryVideo.latest_job.status !== "completed" && (
        <section className="rounded-2xl border border-gray-800 bg-[#0d141a] p-4">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-white">
              分析工作狀態：{primaryVideo.latest_job.status}（階段：{primaryVideo.latest_job.stage}）
            </span>
            <span className="text-emerald-400">
              {primaryVideo.latest_job.progress_pct}% · {primaryVideo.latest_job.message}
            </span>
          </div>
          <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-gray-800">
            <div
              className="h-full bg-emerald-500 transition-all"
              style={{ width: `${primaryVideo.latest_job.progress_pct || 0}%` }}
            />
          </div>
        </section>
      )}

      {/* 互動式時間軸與人工切球區 */}
      <section className="rounded-2xl border border-gray-800 bg-[#0d141a] p-5 space-y-4">
        <div className="flex flex-col justify-between gap-2 sm:flex-row sm:items-center">
          <div>
            <h2 className="text-base font-bold text-white">
              影片時間軸
            </h2>
            <p className="text-xs text-gray-400">
              綠色代表正式揮桿、黃色代表需人工複核、灰色代表空揮練習。點擊任一球可進入單球逐幀骨架檢視。
            </p>
          </div>
          <span className="text-xs text-gray-400">
            總片長：{formatMsToTimestamp(durationMs)} · 本片 {videoSwings.length} 段
          </span>
        </div>

        {videos.length > 1 && <label className="flex flex-wrap items-center gap-2 text-sm">
          目前影片
          <select value={primaryVideo.id} onChange={(e) => setSelectedVideoId(e.target.value)} className="max-w-full rounded-lg bg-gray-900 p-2">
            {videos.map((v: any, i: number) => <option key={v.id} value={v.id}>{i + 1} · {v.original_name}</option>)}
          </select>
        </label>}
        {/* 視覺化時間軸軌道 */}
        <div className="relative h-14 w-full overflow-hidden rounded-xl border border-gray-700 bg-black/60">
          {videoSwings.map((sw) => {
            const leftPct = Math.min(98, Math.max(0, (sw.start_ms / durationMs) * 100));
            const widthPct = Math.max(
              3,
              Math.min(100 - leftPct, ((sw.end_ms - sw.start_ms) / durationMs) * 100)
            );
            const isPractice = sw.label === "practice_swing";
            const needsRev = sw.review_status === "needs_review";
            const bgClass = isPractice
              ? "bg-gray-600/70 border-gray-400"
              : needsRev
                ? "bg-amber-600/75 border-amber-400"
                : "bg-emerald-600/80 border-emerald-400";

            return (
              <Link
                key={sw.id}
                href={`/swings/${sw.id}`}
                style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                className={`absolute top-2 bottom-2 flex flex-col items-center justify-center rounded-lg border px-1 text-[10px] font-bold text-white shadow transition hover:brightness-125 ${bgClass}`}
                aria-label={clipLabel(sw)}
                title={`#${sw.sequence_no} (${formatMsToTimestamp(sw.start_ms)} - ${formatMsToTimestamp(sw.end_ms)})`}
              >
                <span>{sw.sequence_no}</span>
                <span className="hidden text-[9px] opacity-90 md:inline">
                  {sw.overall_score !== null ? `${sw.overall_score}分` : "N/A"}
                </span>
              </Link>
            );
          })}
        </div>

        {/* 手動新增揮桿區段表單 */}
        <form
          onSubmit={handleAddManualSwing}
          className="flex flex-wrap items-end gap-3 rounded-xl border border-gray-800 bg-black/30 p-3 text-xs"
        >
          <div>
            <label htmlFor="manual-start-ms" className="block text-[11px] text-gray-400">手動新增起點 (ms)</label>
            <input
              type="number"
              min={0}
              id="manual-start-ms" value={manualStartMs}
              onChange={(e) => setManualStartMs(Number(e.target.value))}
              className="mt-1 w-28 rounded-lg border border-gray-700 bg-black/60 px-2.5 py-1.5 text-white"
            />
          </div>
          <div>
            <label htmlFor="manual-end-ms" className="block text-[11px] text-gray-400">手動新增終點 (ms)</label>
            <input
              type="number"
              min={500}
              id="manual-end-ms" value={manualEndMs}
              onChange={(e) => setManualEndMs(Number(e.target.value))}
              className="mt-1 w-28 rounded-lg border border-gray-700 bg-black/60 px-2.5 py-1.5 text-white"
            />
          </div>
          {manualError && <p role="alert">{manualError}</p>}
          <button
            disabled={!primaryVideo} type="submit"
            className="rounded-lg border border-emerald-600/60 bg-emerald-600/20 px-3 py-1.5 font-semibold text-emerald-300 hover:bg-emerald-600 hover:text-white"
          >
            + 手動新增揮桿片段
          </button>
        </form>

        {reportReady && report?.summary && (
          <SessionScoreTrend swings={report.swings} delta={report.summary.trend_delta} />
        )}

        {/* 每一球列表 */}
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          {swings.map((sw) => {
            const cov = formatCoverageStatus(sw.overall_score, sw.coverage_ratio);
            return (
              <div
                key={sw.id}
                id={`swing-${sw.id}`}
                className="flex flex-col justify-between rounded-xl border border-gray-800 bg-black/40 p-4"
              >
                <div>
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-bold text-white">
                      {clipLabel(sw)}
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                        sw.label === "practice_swing"
                          ? "bg-gray-800 text-gray-300"
                          : sw.review_status === "needs_review"
                            ? "bg-amber-950 text-amber-300 border border-amber-700/50"
                            : "bg-emerald-950 text-emerald-300 border border-emerald-700/50"
                      }`}
                    >
                      {sw.label === "practice_swing"
                        ? "空揮 (Practice)"
                        : sw.review_status === "needs_review"
                          ? "建議複核"
                          : "正式揮桿"}
                    </span>
                  </div>

                  <div className="mt-1 text-xs text-gray-400">
                    時間碼：{formatMsToTimestamp(sw.start_ms)} – {formatMsToTimestamp(sw.end_ms)}
                  </div>

                  <div className="mt-3 flex items-baseline justify-between">
                    <div>
                      <div className="text-[11px] text-gray-400">綜合動作分</div>
                      <div className="text-xl font-bold text-emerald-400">
                        {cov.displayScore}
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="text-[11px] text-gray-400">IG 吸睛分 (獨立)</div>
                      <div className="text-sm font-semibold text-amber-300">
                        {sw.ig_visual_score ?? "N/A"}
                      </div>
                    </div>
                  </div>
                  <div className="mt-1 text-[11px] text-gray-500">
                    {cov.badgeText} · 信心度 {(sw.confidence * 100).toFixed(0)}%
                    {sw.manual_override && " · 已人工校正"}
                  </div>
                </div>

                <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-gray-800/80 pt-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      href={`/swings/${sw.id}`}
                      className="rounded-lg bg-emerald-600/20 px-3 py-1.5 text-xs font-semibold text-emerald-300 hover:bg-emerald-600 hover:text-white"
                    >
                      單球詳情與軌跡 &rarr;
                    </Link>
                    <Link
                      href={`/tracer-studio/seg_${sw.id}?from=session`}
                      data-testid={`session-open-tracer-${sw.id}`}
                      className="rounded-lg bg-sky-500/20 border border-sky-500/40 px-2.5 py-1.5 text-xs font-semibold text-sky-300 hover:bg-sky-500 hover:text-white transition"
                    >
                      ✨ Tracer Studio
                    </Link>
                    <button
                      type="button"
                      onClick={() => handleToggleLabel(sw.id, sw.label)}
                      className={`rounded-lg px-2.5 py-1 text-[11px] font-semibold transition ${
                        sw.label === "practice_swing"
                          ? "border border-emerald-600/60 bg-emerald-950/40 text-emerald-400 hover:bg-emerald-900/60"
                          : "border border-gray-700 bg-gray-900 text-gray-400 hover:text-gray-200"
                      }`}
                      title={sw.label === "practice_swing" ? "點擊將此球轉為正式揮桿並重新計分" : "點擊將此球設為空揮練習"}
                    >
                      {sw.label === "practice_swing" ? "轉為正式擊球" : "設為空揮"}
                    </button>
                  </div>
                  <button
                    onClick={() => handleDeleteSwing(sw.id)}
                    className="text-xs text-gray-500 hover:text-red-400"
                  >
                    刪除
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* Top 3 / Top 5 多維排行榜 */}
      <section className="rounded-2xl border border-gray-800 bg-[#0d141a] p-5 space-y-4">
        <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
          <div>
            <h2 className="text-base font-bold text-white">
              本場次最佳揮桿排行榜 (Top Swings)
            </h2>
            <p className="text-xs text-gray-400">
              自動排除空揮與指標覆蓋率未達 70% 之低信心片段；IG 視覺吸睛分獨立排名。
            </p>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {[
              { key: "posture", label: "姿勢與動作最佳" },
              { key: "tempo", label: "節奏最流暢" },
              { key: "finish", label: "收桿最平衡" },
              { key: "ig", label: "最適合發 IG" },
            ].map((t) => (
              <button
                key={t.key}
                onClick={() => setRankingTab(t.key as any)}
                className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                  rankingTab === t.key
                    ? "bg-emerald-600 text-white"
                    : "bg-black/40 text-gray-400 hover:text-white"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>

        {currentRankList.length === 0 ? (
          <div className="py-6 text-center text-xs text-gray-500">
            此分類尚無符合 70% 覆蓋率門檻之有效揮桿
          </div>
        ) : (
          <div className="divide-y divide-gray-800">
            {currentRankList.map((item: any, idx: number) => {
              const segId = item.segment_id || item.id;
              const isPreviewing = previewSwingId === segId;
              const vidId = sessionData?.videos?.[0]?.id;
              return (
                  <div key={segId} className="divide-y divide-gray-800/40">
                    <div className="flex flex-col gap-2 py-3 text-xs sm:flex-row sm:items-center sm:justify-between">
                      <div className="flex items-start gap-3">
                        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-emerald-600/20 font-bold text-emerald-300">
                          {idx + 1}
                        </span>
                        <div>
                          <div className="flex items-center gap-2">
                            <Link
                              href={`/swings/${segId}`}
                              className="font-bold text-white hover:text-emerald-400"
                            >
                              第 #{item.sequence_no} 球
                            </Link>
                            <span className="text-[11px] text-gray-400">
                              ({formatMsToTimestamp(item.start_ms)} – {formatMsToTimestamp(item.end_ms)})
                            </span>
                            {item.manual_pinned && (
                              <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300 border border-amber-500/30">
                                手動置頂
                              </span>
                            )}
                          </div>
                          {item.reason && (
                            <p className="mt-0.5 text-[11px] text-emerald-300/90">
                              推薦依據：{item.reason}
                            </p>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center gap-3 self-end sm:self-auto">
                        <div className="text-right">
                          <div className="font-bold text-emerald-400">
                            分類得分 {item.category_score !== null && item.category_score !== undefined ? `${item.category_score} 分` : "無分項"}
                          </div>
                          <div className="text-[10px] text-gray-500">
                            綜合動作 {item.overall_score ?? "N/A"} 分
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5">
                          {vidId && (
                            <button
                              type="button"
                              onClick={() => setPreviewSwingId(isPreviewing ? null : segId)}
                              className={`rounded-lg px-2.5 py-1 text-[11px] font-semibold transition ${
                                isPreviewing
                                  ? "bg-emerald-600 text-white"
                                  : "border border-gray-700 bg-gray-900 text-emerald-400 hover:bg-emerald-950/60"
                              }`}
                            >
                              {isPreviewing ? "收起片段" : "▶ 預覽片段"}
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => {
                              selectComparison([segId, compareIds[1] === segId ? "" : compareIds[1]]);
                              const el = document.getElementById("comparison-section");
                              if (el) el.scrollIntoView({ behavior: "smooth" });
                            }}
                            className="rounded-lg border border-gray-700 bg-gray-900 px-2 py-1 text-[11px] text-gray-300 hover:border-emerald-500 hover:text-emerald-300"
                            title="將此推薦球設為下方雙球比較之基準球"
                          >
                            設為對照
                          </button>
                          <Link
                            href={`/swings/${segId}`}
                            className="rounded-lg bg-emerald-600/20 px-2 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-600 hover:text-white"
                          >
                            詳情 &rarr;
                          </Link>
                        </div>
                      </div>
                    </div>

                    {/* 原地展開即時播放該球片段 */}
                    {isPreviewing && vidId && (
                      <div className="pb-3 pt-2">
                        <div className="overflow-hidden rounded-xl border border-emerald-800/60 bg-black p-2">
                          <div className="mb-1 flex items-center justify-between text-[11px] text-gray-400">
                            <span>第 #{item.sequence_no} 球 片段播放：{formatMsToTimestamp(item.start_ms)} ~ {formatMsToTimestamp(item.end_ms)}</span>
                            <span className="text-emerald-400">循環播放中</span>
                          </div>
                          <video
                            controls
                            playsInline
                            autoPlay
                            loop
                            className="aspect-video w-full max-h-72 rounded-lg"
                            src={`${API_BASE_URL}/api/videos/${vidId}/stream#t=${(item.start_ms / 1000).toFixed(2)},${(item.end_ms / 1000).toFixed(2)}`}
                          />
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          <div className="text-[11px] text-gray-500 border-t border-gray-800/60 pt-2">
            ※ 誠實原則揭露：此動作評分與推薦僅為 2D 幾何指標內部檢核，絕不代表實際擊球距離、球速或球路。
          </div>
        </section>

      {/* 雙球同步對照比較器 (2-Swing Comparison) */}
      {swings.length >= 2 && (
        <section id="comparison-section" className="rounded-2xl border border-gray-800 bg-[#0d141a] p-5 space-y-4">
          <div className="flex flex-col justify-between gap-2 sm:flex-row sm:items-center">
            <div>
              <h2 className="text-base font-bold text-white">
                雙球同步對照比較 (2-Swing Side-by-Side Comparison)
              </h2>
              <p className="text-xs text-gray-400">
                可選擇本場次任意兩球對照 5 項子分數、階段時間差與穩定度變化
              </p>
            </div>
            <div className="flex max-w-full flex-wrap items-center gap-2 text-xs">
              <select
                value={compareIds[0]}
                aria-label="基準球"
                onChange={(e) => selectComparison([e.target.value, e.target.value === compareIds[1] ? compareIds[0] : compareIds[1]])}
                className="rounded-lg border border-gray-700 bg-black/50 px-2.5 py-1.5 text-white"
              >
                {swings.map((s) => (
                  <option key={s.id} value={s.id}>
                    {clipLabel(s)} ({s.overall_score ?? "N/A"}分)
                  </option>
                ))}
              </select>
              <span className="text-gray-500">vs</span>
              <select
                value={compareIds[1]}
                aria-label="對照球"
                onChange={(e) => selectComparison([e.target.value === compareIds[0] ? compareIds[1] : compareIds[0], e.target.value])}
                className="rounded-lg border border-gray-700 bg-black/50 px-2.5 py-1.5 text-white"
              >
                {swings.map((s) => (
                  <option key={s.id} value={s.id}>
                    {clipLabel(s)} ({s.overall_score ?? "N/A"}分)
                  </option>
                ))}
              </select>
            </div>
          </div>

          {swingA && swingB && swingA.id !== swingB.id && (
            <SessionSwingComparison a={swingA} b={swingB} alignment={alignment}
              onAlignment={(mode) => selectComparison(compareIds, mode)} />
          )}

          {swingA && swingB && (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              {[swingA, swingB].map((sw, idx) => (
                <div
                  key={`${sw.id}-${idx}`}
                  className="rounded-xl border border-gray-800 bg-black/40 p-4 space-y-3"
                >
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-bold text-white">
                      {idx === 0 ? "基準球 (A)" : "對照球 (B)"}：{clipLabel(sw)}
                    </span>
                    <span className="text-sm font-bold text-emerald-400">
                      綜合 {sw.overall_score ?? "N/A"} 分
                    </span>
                  </div>
                  <div className="space-y-1.5 text-xs">
                    {Object.entries(sw.subscores || {})
                      .filter(
                        ([k, sub]: [string, any]) =>
                          k !== "ig_visual_breakdown" &&
                          sub &&
                          typeof sub.weight === "number"
                      )
                      .map(([k, sub]: [string, any]) => (
                        <div
                          key={k}
                          className="flex items-center justify-between text-gray-300"
                        >
                          <span>{sub.label_zh || sub.label || k}</span>
                          <span className="font-semibold text-white">
                            {typeof sub.score === "number"
                              ? `${sub.score} 分`
                              : "缺資料"}{" "}
                            (原始值: {sub.raw_value ?? "N/A"} {sub.unit || ""})
                          </span>
                        </div>
                      ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* 規則式 / AI 教練總結報告 (含骨架波紋加載狀態) */}
      {reportLoading && !report?.coach_report && (
        <section className="animate-pulse rounded-2xl border border-gray-800 bg-[#0d161d] p-5 space-y-3">
          <div className="h-4 w-48 rounded bg-gray-700" />
          <div className="h-3 w-72 rounded bg-gray-800" />
          <div className="h-16 w-full rounded-xl bg-gray-800/50" />
        </section>
      )}

      {reportReady && report?.coach_report && (
        <section className="rounded-2xl border border-emerald-900/60 bg-[#0d161d] p-5 space-y-4">
          <div className="flex items-center justify-between">
            <div>
              <h2 className="text-base font-bold text-white">
                本次復盤與下一組練習
              </h2>
              <p className="text-xs text-emerald-400">
                {report.coach_report.notice}
              </p>
            </div>
            <span className="rounded-lg border border-emerald-700/50 bg-emerald-950/60 px-2.5 py-1 text-[11px] text-emerald-300">
              Provider: {report.coach_report.provider}
            </span>
          </div>

          <p className="rounded-xl bg-black/40 p-3.5 text-xs leading-relaxed text-gray-200">
            {report.coach_report.summary}
          </p>

          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <div className="space-y-2">
              <h3 className="text-xs font-bold text-gray-300">
                觀測證據
              </h3>
              {(report.coach_report.observations || []).map(
                (obs: any, i: number) => (
                  <div
                    key={i}
                    className="rounded-xl border border-gray-800 bg-black/40 p-3 text-xs"
                  >
                    <div className="font-bold text-white">{obs.title}</div>
                    <p className="mt-1 text-gray-400">{obs.detail}</p>
                    <div className="mt-1.5 text-[11px] text-emerald-400">
                      指標：{obs.metric_key} = {obs.metric_value ?? "N/A"} · 時間點：
                      {swings.some((sw) => sw.id === obs.segment_id && typeof obs.time_ms === "number" &&
                        sw.events?.some((ev) => ev.time_ms === obs.time_ms && ev.confidence >= 0.65))
                        ? <Link className="underline" href={evidenceHref(obs.segment_id, obs.time_ms)}>{formatMsToTimestamp(obs.time_ms)}</Link>
                        : "缺少可定位的事件"} · 信心度{" "}
                      {Math.round((obs.confidence || 0) * 100)}%
                    </div>
                  </div>
                )
              )}
            </div>

            <div className="space-y-2">
              <h3 className="text-xs font-bold text-gray-300">
                下一組先練一件事
              </h3>
              {(report.coach_report.priority_fixes || []).map(
                (fix: any, i: number) => (
                  <div
                    key={i}
                    className="rounded-xl border border-gray-800 bg-black/40 p-3 text-xs"
                  >
                    <div className="font-bold text-amber-300">
                      {fix.focus_area}
                    </div>
                    <div className="mt-1 text-gray-200">
                      動作提示：{fix.action_cue}
                    </div>
                    <div className="mt-1 text-gray-400">
                      練習方式：{fix.drill_steps}
                    </div>
                    <div className="mt-1 text-[11px] text-emerald-400">
                      重測方式：{fix.target_metric}
                    </div>
                  </div>
                )
              )}
            </div>
          </div>
        </section>
      )}
    </div>
  );
}
