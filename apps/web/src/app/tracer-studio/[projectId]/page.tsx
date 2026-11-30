"use client";

import Link from "next/link";
import { apiFetch } from "@/lib/api";
import type { SwingFrameTimeline } from "@/lib/media-clock";
import { useParams, useRouter } from "next/navigation";
import React, { useCallback, useEffect, useState } from "react";
import TracerCanvasEditor, {
  type StudioEditToolMode,
} from "../../../components/tracer/TracerCanvasEditor";
import TracerExportPanel from "../../../components/tracer/TracerExportPanel";
import TracerInspectorPanel from "../../../components/tracer/TracerInspectorPanel";
import TracerStylePanel from "../../../components/tracer/TracerStylePanel";
import TracerTimeline from "../../../components/tracer/TracerTimeline";
import {
  analyzeTracerProject,
  applyTracerManualEdits,
  buildAuthenticatedMediaUrl,
  createOrGetTracerProject,
  createTracerExport,
  getTracerProjectDetail,
  listTracerModels,
  listTracerPresets,
  rollbackTracerRevision,
  updateTracerAnchors,
  updateTracerRecipe,
} from "../../../lib/tracer/transforms";
import type {
  AudioMode,
  CanonicalTrackPoint,
  ExportAspectRatio,
  RenderRecipeV1,
  TrackType,
  TracerExportItem,
  TracerModelItem,
  TracerProjectDetail,
} from "../../../lib/tracer/types";

export default function TracerStudioProjectPage() {
  const params = useParams();
  const router = useRouter();
  const rawProjectId = String(params?.projectId || "");

  const [timeline, setTimeline] = useState<SwingFrameTimeline | null>(null);
  const [assistAnchors, setAssistAnchors] = useState<Array<{ source_pts_us: number; x_norm: number; y_norm: number }>>([]);
  const [assistPreview, setAssistPreview] = useState<CanonicalTrackPoint[] | null>(null);
  const [analysisJobId, setAnalysisJobId] = useState<string | null>(null);
  const [returnToSession, setReturnToSession] = useState(false);
  const [project, setProject] = useState<TracerProjectDetail | null>(null);
  const [presets, setPresets] = useState<RenderRecipeV1[]>([]);
  const [models, setModels] = useState<TracerModelItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [busy, setBusy] = useState<boolean>(false);
  const [exporting, setExporting] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [toastMsg, setToastMsg] = useState<string | null>(null);

  const [currentPtsUs, setCurrentPtsUs] = useState<number>(0);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [activeTrackType, setActiveTrackType] =
    useState<TrackType>("club_head");
  const [toolMode, setToolMode] = useState<StudioEditToolMode>("inspect");
  const [showAnchorPoints, setShowAnchorPoints] = useState<boolean>(true);

  const [previewAspect, setPreviewAspect] =
    useState<ExportAspectRatio>("original");
  const [exportFps, setExportFps] = useState<30 | 60>(60);
  const [audioMode, setAudioMode] = useState<AudioMode>("preserve");
  const [latestExport, setLatestExport] = useState<TracerExportItem | null>(
    null
  );
  const [videoSourceMode, setVideoSourceMode] = useState<
    "ORIGINAL" | "PROXY_FALLBACK"
  >("ORIGINAL");
  const [undoStack, setUndoStack] = useState<
    Array<{ trackType: TrackType; fromRev: number; toRev: number }>
  >([]);
  const [redoStack, setRedoStack] = useState<
    Array<{ trackType: TrackType; fromRev: number; toRev: number }>
  >([]);

  const loadWorkspace = useCallback(async () => {
    if (!rawProjectId) return;
    setLoading(true);
    setErrorMsg(null);
    try {
      let projData: TracerProjectDetail;
      if (rawProjectId.startsWith("seg_")) {
        const segId = rawProjectId.slice(4);
        projData = await createOrGetTracerProject({
          segment_id: segId,
          auto_analyze: false,
        });
        router.replace(`/tracer-studio/${projData.id}${window.location.search}`);
      } else {
        try {
          projData = await getTracerProjectDetail(rawProjectId);
        } catch {
          // 若傳入為 segment_id，自動建立對應專案
          projData = await createOrGetTracerProject({
            segment_id: rawProjectId,
            auto_analyze: false,
          });
        }
      }

      const [presetRes, modelRes] = await Promise.all([
        listTracerPresets(),
        listTracerModels(),
      ]);

      setProject(projData);
      if (projData.recipe?.export_format?.aspect_ratio) {
        setPreviewAspect(projData.recipe.export_format.aspect_ratio);
      }
      setVideoSourceMode(
        projData.original_video_stream_url ? "ORIGINAL" : "PROXY_FALLBACK"
      );
      setPresets(presetRes.presets || []);
      setModels(modelRes.models || []);
      const query = new URLSearchParams(window.location.search);
      setReturnToSession(query.get("from") === "session");
      const resumePts = Number(query.get("pts"));
      const defaultPts =
        projData.anchors?.impact_pts_us ||
        projData.clip_start_pts_us ||
        0;
      setCurrentPtsUs(resumePts >= projData.clip_start_pts_us && resumePts <= projData.clip_end_pts_us ? resumePts : defaultPts);
    } catch (err: any) {
      setErrorMsg(err?.message || "無法載入 Golf Tracer Studio 專案");
    } finally {
      setLoading(false);
    }
  }, [rawProjectId, router]);

  useEffect(() => {
    loadWorkspace();
  }, [loadWorkspace]);

  useEffect(() => {
    if (typeof window !== "undefined") {
      (window as any).__GSL_SET_PREVIEW_ASPECT__ = (aspect: ExportAspectRatio) => {
        setPreviewAspect(aspect);
      };
    }
  }, []);

  const segmentId = project?.segment_id;
  const currentExportId = latestExport?.id;
  const currentExportState = latestExport?.state;
  useEffect(() => {
    const controller = new AbortController();
    setTimeline(null);
    if (segmentId && videoSourceMode === "ORIGINAL") {
      apiFetch<SwingFrameTimeline>(`/api/swings/${segmentId}/frame-timeline?source=original`, { signal: controller.signal })
        .then((data) => { if (!controller.signal.aborted) setTimeline(data); })
        .catch(() => {});
    }
    return () => controller.abort();
  }, [segmentId, videoSourceMode]);

  useEffect(() => {
    if (!currentExportId || !["queued", "running"].includes(currentExportState ?? "")) return;
    const controller = new AbortController();
    const timer = window.setInterval(() => {
      apiFetch<TracerExportItem>(`/api/tracer/exports/${currentExportId}`, { signal: controller.signal })
        .then((item) => { if (!controller.signal.aborted) setLatestExport(item); })
        .catch(() => {});
    }, 1500);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [currentExportId, currentExportState]);

  const projectId = project?.id;
  useEffect(() => {
    if (!analysisJobId || !projectId) return;
    const controller = new AbortController();
    const timer = window.setInterval(async () => {
      try {
        const job = await apiFetch<{ state: string; error_message?: string }>(`/api/tracer/jobs/${analysisJobId}`, { signal: controller.signal });
        if (controller.signal.aborted || ["queued", "running"].includes(job.state)) return;
        setAnalysisJobId(null);
        if (job.state === "failed") setErrorMsg(job.error_message || "追蹤未完成，請查看原片後重試");
        setProject(await getTracerProjectDetail(projectId));
      } catch {
        if (!controller.signal.aborted) setErrorMsg("無法取得追蹤進度");
      }
    }, 1500);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [analysisJobId, projectId]);

  const hasGeometry = Number(project?.geometry.upright_width) > 0 && Number(project?.geometry.upright_height) > 0;
  const canEdit = timeline?.clock === "observed_pts" && videoSourceMode === "ORIGINAL" && hasGeometry;

  const showToast = (msg: string) => {
    setToastMsg(msg);
    setTimeout(() => setToastMsg(null), 4000);
  };

  const handleReanalyze = async () => {
    if (!project) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await analyzeTracerProject(project.id, {
        run_swing_tracer: true,
        run_shot_tracer: true,
        run_sync: false,
      });
      if (res.job_state === "failed") throw new Error("追蹤未能開始，請稍後重試");
      if (res.project) setProject(res.project);
      if (["queued", "running"].includes(res.job_state)) setAnalysisJobId(res.job_id);
      showToast(res.job_state === "completed" ? "已完成原片掃描" : "已送出原片掃描");
    } catch (err: any) {
      setErrorMsg(err?.message || "重新分析失敗");
    } finally {
      setBusy(false);
    }
  };

  const handlePointEdit = async (op: {
    op: "add" | "move" | "delete";
    source_pts_us: number;
    x_norm?: number;
    y_norm?: number;
  }) => {
    if (!project || !canEdit) {
      setErrorMsg("原片影格時間碼不可用，暫時只能預覽。");
      return;
    }
    const prevRev =
      activeTrackType === "club_head"
        ? project.active_swing_revision
        : project.active_shot_revision;
    setBusy(true);
    setErrorMsg(null);
    try {
      const updated = await applyTracerManualEdits(project.id, {
        track_type: activeTrackType,
        expected_revision: prevRev,
        edits: [
          {
            op: op.op,
            source_pts_us: op.source_pts_us,
            x_norm: op.x_norm,
            y_norm: op.y_norm,
            point_role: "manual_anchor",
            note: `Studio ${op.op} at ${op.source_pts_us}us`,
          },
        ],
        recompute_between_manual_anchors: true,
        note: `Studio ${op.op} point`,
      });
      const nextRev =
        activeTrackType === "club_head"
          ? updated.active_swing_revision
          : updated.active_shot_revision;
      setUndoStack((prev) => [
        ...prev,
        { trackType: activeTrackType, fromRev: prevRev, toRev: nextRev },
      ]);
      setRedoStack([]);
      setProject(updated);
      showToast(
        `已建立 Copy-on-Write 新修訂版 (${
          activeTrackType === "club_head"
            ? `Swing Rev #${updated.active_swing_revision}`
            : `Shot Rev #${updated.active_shot_revision}`
        })`
      );
    } catch (err: any) {
      setErrorMsg(err?.message || "套用手動編輯失敗");
    } finally {
      setBusy(false);
    }
  };

  const handleUndo = async () => {
    if (!project || undoStack.length === 0) return;
    const last = undoStack[undoStack.length - 1];
    setBusy(true);
    setErrorMsg(null);
    try {
      const updated = await rollbackTracerRevision(
        project.id,
        last.trackType,
        last.fromRev
      );
      setUndoStack((prev) => prev.slice(0, -1));
      setRedoStack((prev) => [...prev, last]);
      setProject(updated);
      showToast(
        `已復原 ${last.trackType} 至修訂版 Rev #${last.fromRev}`
      );
    } catch (err: any) {
      setErrorMsg(err?.message || "復原修訂版失敗");
    } finally {
      setBusy(false);
    }
  };

  const handleRedo = async () => {
    if (!project || redoStack.length === 0) return;
    const next = redoStack[redoStack.length - 1];
    setBusy(true);
    setErrorMsg(null);
    try {
      const updated = await rollbackTracerRevision(
        project.id,
        next.trackType,
        next.toRev
      );
      setRedoStack((prev) => prev.slice(0, -1));
      setUndoStack((prev) => [...prev, next]);
      setProject(updated);
      showToast(
        `已重做 ${next.trackType} 至修訂版 Rev #${next.toRev}`
      );
    } catch (err: any) {
      setErrorMsg(err?.message || "重做修訂版失敗");
    } finally {
      setBusy(false);
    }
  };

  const handleSpatialAnchorSet = async (
    kind: "launch" | "apex" | "landing",
    xyNorm: [number, number]
  ) => {
    if (!project || !canEdit) {
      setErrorMsg("原片影格時間碼不可用，暫時只能預覽。");
      return;
    }
    const prevShotRev = project.active_shot_revision;
    setBusy(true);
    setErrorMsg(null);
    try {
      const updated = await updateTracerAnchors(project.id, {
        ...(kind === "launch"
          ? { launch_xy_norm: xyNorm, launch_pts_us: currentPtsUs }
          : kind === "apex"
          ? { apex_xy_norm: xyNorm, apex_pts_us: currentPtsUs }
          : {
              landing_xy_norm: xyNorm,
              landing_pts_us: currentPtsUs,
              artistic_extension_enabled: true,
            }),
        recompute_tracks: true,
      });
      if (updated.active_shot_revision !== prevShotRev && prevShotRev >= 1) {
        setUndoStack((prev) => [
          ...prev,
          {
            trackType: "ball",
            fromRev: prevShotRev,
            toRev: updated.active_shot_revision,
          },
        ]);
        setRedoStack([]);
      }
      setProject(updated);
      setToolMode("inspect");
      showToast(
        kind === "launch"
          ? "已設定起飛球位 (Launch XY) 基準錨點"
          : kind === "apex"
          ? "已設定彈道最高點 (Apex) 錨點"
          : "已設定落點錨點並啟用虛線藝術延伸段"
      );
    } catch (err: any) {
      setErrorMsg(err?.message || "設定空間錨點失敗");
    } finally {
      setBusy(false);
    }
  };

  const handleClearShotAnchors = async () => {
    if (!project) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const updated = await updateTracerAnchors(project.id, {
        clear_launch: true,
        clear_apex: true,
        clear_landing: true,
        artistic_extension_enabled: false,
        recompute_tracks: true,
      });
      setProject(updated);
      showToast("已清除飛球 Launch / Apex / 落點空間錨點");
    } catch (err: any) {
      setErrorMsg(err?.message || "清除飛球空間錨點失敗");
    } finally {
      setBusy(false);
    }
  };

  const handleSetTemporalAnchorAtCurrentPts = async (
    anchorKey:
      | "address_pts_us"
      | "top_pts_us"
      | "impact_pts_us"
      | "finish_pts_us"
      | "launch_pts_us"
  ) => {
    if (!project || !canEdit) {
      setErrorMsg("原片影格時間碼不可用，暫時只能預覽。");
      return;
    }
    setBusy(true);
    setErrorMsg(null);
    try {
      const updated = await updateTracerAnchors(project.id, {
        [anchorKey]: currentPtsUs,
        recompute_tracks: true,
      });
      setProject(updated);
      showToast(`已更新 Studio 錨點 ${anchorKey} = ${currentPtsUs} us`);
    } catch (err: any) {
      setErrorMsg(err?.message || "更新時間錨點失敗");
    } finally {
      setBusy(false);
    }
  };

  const handleRollbackToRevision1 = async (trackType: TrackType) => {
    if (!project) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const updated = await rollbackTracerRevision(project.id, trackType, 1);
      setProject(updated);
      showToast(`已將 ${trackType} 軌道還原至自動推論 Revision 1`);
    } catch (err: any) {
      setErrorMsg(err?.message || "還原修訂版失敗");
    } finally {
      setBusy(false);
    }
  };

  const handleSelectPreset = async (presetId: string) => {
    if (!project) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const updated = await updateTracerRecipe(project.id, {
        preset_id: presetId,
      });
      setProject(updated);
      showToast(`已切換特效配方為 ${updated.recipe.name}`);
    } catch (err: any) {
      setErrorMsg(err?.message || "切換預設配方失敗");
    } finally {
      setBusy(false);
    }
  };

  // P1-3: 移除靜默吞錯，若 PUT /api/tracer/projects/{id}/recipe 失敗立即回滾 UI 狀態並顯示明確錯誤橫幅
  const handleRecipeChange = async (nextRecipe: RenderRecipeV1) => {
    if (!project) return;
    const previousRecipe = project.recipe;
    setErrorMsg(null);
    setProject({
      ...project,
      recipe: nextRecipe,
    });
    try {
      const updated = await updateTracerRecipe(project.id, {
        recipe: nextRecipe,
      });
      setProject(updated);
    } catch (err: any) {
      setProject((cur) => (cur ? { ...cur, recipe: previousRecipe } : cur));
      setErrorMsg(
        err?.message || "儲存渲染配方失敗，已自動回滾至前一個配方狀態"
      );
    }
  };

  const handleToggleArtisticExtension = async (enabled: boolean) => {
    if (!project) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const existingLanding =
        project.anchors?.anchors_json?.landing_xy_norm || [0.58, 0.42];
      const updated = await updateTracerAnchors(project.id, {
        artistic_extension_enabled: enabled,
        landing_xy_norm: enabled
          ? (existingLanding as [number, number])
          : undefined,
        recompute_tracks: true,
      });
      setProject(updated);
      showToast(
        enabled
          ? "已啟用遠端落點藝術延伸 (虛線標示為 artistic_only)"
          : "已關閉藝術延伸，僅顯示實測與物理追蹤段"
      );
    } catch (err: any) {
      setErrorMsg(err?.message || "切換藝術延伸失敗");
    } finally {
      setBusy(false);
    }
  };

  const collectAssistAnchor = (pts: number, x: number, y: number) => {
    if (!canEdit || !timeline) return;
    const nearest = timeline.frame_pts_us.reduce((best, next) => Math.abs(next - pts) < Math.abs(best - pts) ? next : best, Infinity);
    if (Math.abs(nearest - pts) > 500) {
      setErrorMsg("請先用前一格或後一格停在原片影格，再點選清楚可見的桿頭。");
      return;
    }
    setAssistPreview(null);
    setAssistAnchors((previous) => [...previous.filter((a) => a.source_pts_us !== nearest), {
      source_pts_us: nearest, x_norm: x, y_norm: y,
    }].slice(-3));
  };

  const requestAssistance = async (apply: boolean) => {
    if (!project || !canEdit || !assistAnchors.length) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const result = await apiFetch<{ points: CanonicalTrackPoint[]; proposed_count: number; project?: TracerProjectDetail }>(
        `/api/tracer/projects/${project.id}/assist`, {
          method: "POST",
          body: JSON.stringify({ anchors: assistAnchors, expected_revision: project.active_swing_revision, apply }),
        },
      );
      if (result.project) {
        setUndoStack((previous) => [...previous, {
          trackType: "club_head", fromRev: project.active_swing_revision, toRev: result.project!.active_swing_revision,
        }]);
        setRedoStack([]);
        setProject(result.project);
        setAssistPreview(null);
        setAssistAnchors([]);
        setToolMode("inspect");
        showToast("已保存人工引導修訂");
      } else {
        setAssistPreview(result.points);
        showToast(result.proposed_count > 0
          ? `找到 ${result.proposed_count} 個局部推估點，請逐幀確認。`
          : "附近影格無可靠追蹤點，目前只有人工點。");
      }
    } catch (err: any) {
      setErrorMsg(err?.message || "暫時無法產生候選軌跡");
    } finally {
      setBusy(false);
    }
  };

  const handleTriggerExport = async () => {
    if (!project) return;
    setExporting(true);
    setErrorMsg(null);
    try {
      const expRes = await createTracerExport({
        project_id: project.id,
        aspect_ratio: previewAspect,
        fps: exportFps,
        audio_mode: audioMode,
        recipe_override: project.recipe,
        run_sync: false,
      });
      setLatestExport(expRes);
      showToast(expRes.state === "completed" ? "短片與來源紀錄已完成" : expRes.state === "failed" ? "匯出失敗，請查看錯誤" : "已送出匯出，可在匯出中心查看");
    } catch (err: any) {
      setErrorMsg(err?.message || "匯出特效影片失敗");
    } finally {
      setExporting(false);
    }
  };

  if (loading) {
    return (
      <div className="min-h-screen bg-slate-950 text-slate-100">
        <div className="max-w-7xl mx-auto px-4 py-12 text-center text-sm text-slate-400">
          正在載入 Golf Tracer Studio 高解析度雙軌工作區...
        </div>
      </div>
    );
  }

  if (!project) {
    return (
      <div className="min-h-screen bg-slate-950 text-slate-100">
        <div className="max-w-3xl mx-auto px-4 py-12 space-y-4">
          <div className="bg-rose-950/60 border border-rose-700 text-rose-200 p-4 rounded-2xl text-sm">
            {errorMsg || "找不到指定的 Golf Tracer Studio 專案"}
          </div>
          <Link
            href="/"
            className="inline-block px-4 py-2 rounded-xl bg-slate-800 hover:bg-slate-700 text-xs text-slate-200"
          >
            ← 返回練習場列表
          </Link>
        </div>
      </div>
    );
  }

  const swingPts = project.swing_track?.points || [];
  const shotPts = project.shot_track?.points || [];
  // P0-3: Studio 預覽優先載入 original_video_stream_url (?source=original)，確保與匯出原片完全同源
  const primaryStreamPath =
    videoSourceMode === "ORIGINAL" && project.original_video_stream_url
      ? project.original_video_stream_url
      : project.video_stream_url;
  const streamUrl = buildAuthenticatedMediaUrl(primaryStreamPath);
  const fallbackProxyUrl = buildAuthenticatedMediaUrl(project.video_stream_url);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 pb-16">
      <main className="max-w-[1440px] mx-auto px-4 py-5 space-y-4">
        {/* 頂部專案標題與誠信狀態橫幅 */}
        <div className="flex flex-wrap items-center justify-between gap-3 bg-slate-900/90 border border-slate-800 px-4 py-3 rounded-2xl">
          <div className="flex items-center gap-3">
            <Link
              href={returnToSession && project.session_id ? `/sessions/${project.session_id}#swing-${project.segment_id}` : `/swings/${project.segment_id}`}
              className="px-3 py-1.5 rounded-xl bg-slate-800 hover:bg-slate-700 text-xs text-slate-200 font-medium"
            >
              {returnToSession ? "← 返回場次" : "← 返回單球"}
            </Link>
            <div>
              <h1
                data-testid="tracer-project-title"
                className="text-base font-bold text-white flex items-center gap-2"
              >
                <span>✨ {project.title}</span>
                <span className="text-xs px-2 py-0.5 rounded-full bg-cyan-500/20 text-cyan-300 border border-cyan-500/40 font-mono">
                  R4 Tracer Studio
                </span>
              </h1>
              <p className="text-[11px] text-slate-400 font-mono">
                原片 SHA256: {project.source_video_sha256.slice(0, 16)}... ·
                正向解析度：{hasGeometry
                  ? `${project.geometry.upright_width} × ${project.geometry.upright_height}`
                  : "未知"}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span
              data-testid="badge-video-source"
              className={`px-2.5 py-1 rounded-xl font-mono font-semibold border ${
                videoSourceMode === "ORIGINAL"
                  ? "bg-indigo-500/20 border-indigo-400/40 text-indigo-200"
                  : "bg-amber-500/20 border-amber-400/40 text-amber-200"
              }`}
            >
              Source: {videoSourceMode}
            </span>
            <span
              data-testid="badge-swing-status"
              className={`px-2.5 py-1 rounded-xl font-mono font-semibold border ${
                project.swing_status === "AUTO_TRACED" ||
                project.swing_status === "MANUAL_ASSISTED"
                  ? "bg-emerald-500/20 border-emerald-500/40 text-emerald-300"
                  : "bg-amber-500/20 border-amber-500/40 text-amber-300"
              }`}
            >
              Swing: {project.swing_status} (Rev #{project.active_swing_revision})
            </span>
            <span
              data-testid="badge-shot-mode"
              className={`px-2.5 py-1 rounded-xl font-mono font-semibold border ${
                project.shot_mode === "AUTO_OBSERVED" ||
                project.shot_mode === "MANUAL_ANCHORED"
                  ? "bg-cyan-500/20 border-cyan-500/40 text-cyan-300"
                  : project.shot_mode === "ARTISTIC_EXTENSION"
                  ? "bg-pink-500/20 border-pink-500/40 text-pink-300"
                  : "bg-slate-800 border-slate-700 text-slate-300"
              }`}
            >
              Shot: {project.shot_mode} (Rev #{project.active_shot_revision})
            </span>
          </div>
        </div>

        {errorMsg && (
          <div
            data-testid="studio-error-banner"
            className="bg-rose-950/70 border border-rose-700 text-rose-200 px-4 py-2.5 rounded-xl text-xs"
          >
            ⚠️ {errorMsg}
          </div>
        )}
        {toastMsg && (
          <div
            data-testid="studio-toast"
            className="bg-emerald-950/80 border border-emerald-600 text-emerald-200 px-4 py-2.5 rounded-xl text-xs font-medium"
          >
            ✅ {toastMsg}
          </div>
        )}

        {/* 主工作區雙欄佈局 */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
          {/* 左側：雙軌特效畫布與真實 PTS 逐幀時間軸 (7 cols) */}
          <div className="lg:col-span-7 space-y-3">
            <TracerCanvasEditor
              videoUrl={streamUrl}
              frameTimeline={timeline}
              fallbackVideoUrl={fallbackProxyUrl}
              onVideoSourceFallback={() => {
                if (videoSourceMode === "ORIGINAL") {
                  setVideoSourceMode("PROXY_FALLBACK");
                }
              }}
              uprightWidth={project.geometry.upright_width || 1080}
              uprightHeight={project.geometry.upright_height || 1920}
              clipStartPtsUs={project.clip_start_pts_us}
              clipEndPtsUs={project.clip_end_pts_us}
              currentPtsUs={currentPtsUs}
              playbackOriginPtsUs={timeline?.playback_origin_pts_us ?? 0}
              onPtsUsChange={setCurrentPtsUs}
              isPlaying={isPlaying}
              onPlayingChange={setIsPlaying}
              recipe={project.recipe}
              previewAspect={previewAspect}
              swingPoints={assistPreview ?? swingPts}
              shotPoints={shotPts}
              topPtsUs={project.anchors?.top_pts_us ?? null}
              impactPtsUs={project.anchors?.impact_pts_us ?? null}
              activeTrackType={activeTrackType}
              toolMode={canEdit ? toolMode : "inspect"}
              showAnchorPoints={showAnchorPoints}
              onPointEdit={handlePointEdit}
              onAssistAnchor={collectAssistAnchor}
              onSpatialAnchorSet={handleSpatialAnchorSet}
            />

            {!canEdit && <p className="text-xs text-amber-300">目前只能預覽。逐幀標註需有可驗證的原片時間碼與畫面尺寸。</p>}
            {analysisJobId && <p role="status" className="text-xs text-slate-300">原片追蹤處理中…</p>}
            {project.metadata_json?.assist_enabled === true && (
              <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-700 p-3 text-sm">
                <button type="button" disabled={!canEdit || busy} onClick={() => {
                  setActiveTrackType("club_head");
                  setIsPlaying(false);
                  setToolMode("assist_anchor");
                }} className="min-h-11 rounded bg-slate-800 px-3 disabled:opacity-50">選引導點</button>
                <span>已選 {assistAnchors.length}/3 個影格</span>
                <button type="button" disabled={!assistAnchors.length || busy} onClick={() => requestAssistance(false)}
                  className="min-h-11 rounded bg-slate-800 px-3 disabled:opacity-50">檢視候選</button>
                <button type="button" disabled={!assistPreview || busy} onClick={() => requestAssistance(true)}
                  className="min-h-11 rounded bg-emerald-800 px-3 disabled:opacity-50">採用修訂</button>
                <button type="button" onClick={() => { setAssistAnchors([]); setAssistPreview(null); setToolMode("inspect"); }}
                  className="min-h-11 rounded bg-slate-800 px-3">清除</button>
                <p className="w-full text-xs text-slate-300">逐幀點選可見桿頭。候選為局部光流推估，遮擋時請保留空白。</p>
              </div>
            )}
            {timeline?.source === "original" && timeline.presentation_fps_p50 != null && (
              <p className="text-xs text-slate-400">
                片段呈現取樣約 {timeline.presentation_fps_p50} fps · 拍攝幀率未驗證
              </p>
            )}
            <TracerTimeline
              clipStartPtsUs={project.clip_start_pts_us}
              clipEndPtsUs={project.clip_end_pts_us}
              currentPtsUs={currentPtsUs}
              timeline={timeline}
              isPlaying={isPlaying}
              onPlayingChange={setIsPlaying}
              onPtsUsChange={setCurrentPtsUs}
              anchors={project.anchors}
              onSetTemporalAnchorAtCurrentPts={
                handleSetTemporalAnchorAtCurrentPts
              }
              swingPoints={swingPts}
              shotPoints={shotPts}
            />
          </div>

          {/* 右側：逐幀檢查工具箱 + Flight FX 配方 + 影片匯出面板 (5 cols) */}
          <div className="lg:col-span-5 space-y-4">
            <TracerInspectorPanel
              project={project}
              models={models}
              activeTrackType={activeTrackType}
              onActiveTrackTypeChange={setActiveTrackType}
              toolMode={toolMode}
              onToolModeChange={setToolMode}
              showAnchorPoints={showAnchorPoints}
              onShowAnchorPointsChange={setShowAnchorPoints}
              onReanalyze={handleReanalyze}
              onRollbackToRevision1={handleRollbackToRevision1}
              onUndo={handleUndo}
              onRedo={handleRedo}
              canUndo={undoStack.length > 0}
              canRedo={redoStack.length > 0}
              onClearShotAnchors={handleClearShotAnchors}
              onJumpToPtsUs={(pts) => {
                setIsPlaying(false);
                setCurrentPtsUs(pts);
              }}
              onDeletePointAtPtsUs={(pts) =>
                handlePointEdit({ op: "delete", source_pts_us: pts })
              }
              currentPtsUs={currentPtsUs}
              isBusy={busy}
            />

            <TracerStylePanel
              recipe={project.recipe}
              presets={presets}
              anchors={project.anchors}
              onSelectPreset={handleSelectPreset}
              onRecipeChange={handleRecipeChange}
              onToggleArtisticExtension={handleToggleArtisticExtension}
              isBusy={busy}
            />

            <TracerExportPanel
              previewAspect={previewAspect}
              onPreviewAspectChange={setPreviewAspect}
              exportFps={exportFps}
              onExportFpsChange={setExportFps}
              audioMode={audioMode}
              onAudioModeChange={setAudioMode}
              onTriggerExport={handleTriggerExport}
              latestExport={latestExport}
              isExporting={exporting}
            />
          </div>
        </div>
      </main>
    </div>
  );
}
