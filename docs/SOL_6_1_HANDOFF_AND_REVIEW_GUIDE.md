# Golf Swing Lab — ChatGPT Sol 6.1 接手說明書與全系統審查改版指南

> **文件版本**：Round 30 Post-Audit Handoff（2026-11-15）
> **目標對象**：ChatGPT **Sol 6.1**（接手進行全專案二次深度審查、架構重整建議與下一階段改版規劃）
> **Repo 分支**：`feat/r4-golf-tracer-studio`（目前最新核心判定為 `MANUAL_STUDIO_BETA_READY`；尚未合併回 `main`）
> **最高準則**：本文件僅記載於目前程式碼庫與實測輸出中**直接觀測到之事實**；所有未實測項目與外部相依受阻項均如實標記為 `BLOCKED` / `NOT_VALIDATED`。

---

## 1. 這個產品要做什麼？（核心定位與解決的痛點）

**Golf Swing Lab（AI 高爾夫揮桿分析系統）** 是一款針對個人高爾夫球友打造的**練球動作分析、量化對照與彈道/揮桿軌跡可視化工作站**（支援網頁端 Mobile-First 與 macOS 原生 PyWebView 桌面啟動器）。

### 1.1 目標使用場景
1. **練習場長片自動化拆解**：球友將 iPhone 固定於後方飛球線（Down-the-Line, DTL）腳架錄製 **10–30 分鐘**（或上傳多段影片，支援 `.MOV` / `.MP4`、HEVC / H.264、VFR 可變影格率與 90°/270° 旋轉中繼資料），不需人工剪輯即可交由背景 Worker 自動掃描、偵測每一顆揮桿並萃取關鍵動作階段。
2. **可解釋動作檢核與雙影片對照**：萃取每顆揮桿之 2D 人體骨架關鍵點，計算僅限 2D 平面可可靠觀測之運動學指標（軀幹前傾、頭部相對位移、手部軌跡重複性、上下桿節奏等），產出附公式、權重、覆蓋率與信心度之內部評分，並與 19–20 類球桿示範揮桿做慢動作（0.25×~1.0×）雙側同步對照與量化差異診斷。
3. **Golf Tracer Studio（R4）逐幀精修與特效匯出**：針對單球片段提供與原片 1:1 對齊的 `Normalized Upright Display Space` 逐幀畫布工作站，結合單一時間權威 `source_pts_us`，讓使用者進行桿頭/球道軌跡檢視、手動 3 點拋物線標定（Launch / Apex / Landing）、Copy-on-Write 修訂版微調與 Undo/Redo，並匯出 1–10 球 H.264 MP4 合輯與 `.tracer.json` 溯源 Sidecar。

### 1.2 最高誠信原則（Truthfulness & Anti-Hallucination）
本系統與一般市面行銷型 AI 揮桿 App 最大差異，在於將「**物理不可觀測就不編造**」寫死在系統契約（`AGENTS.md`、分析引擎與測試守衛）中：
1. **嚴禁編造 2D DTL 單鏡頭無法觀測的物理量**：包含球速（Ball Speed）、桿頭速度（Clubhead Speed）、飛行距離（Carry/Total）、甜蜜點效率（Smash Factor）、精確 3D 身體旋轉角度、精確桿面角（Clubface Angle）與實際球路（Slice / Hook / Draw / Fade）。
2. **狀態語意嚴格分離**：區分 `swing_candidate`、`valid_swing`、`practice_swing`（空揮）；擊球證據區分 `confirmed_strike` / `estimated_strike` / `strike_unknown` / `no_ball`；擊球時間標示為 `impact_estimated_ms` 並附推定來源。
3. **評分誠信閘門**：`Score v1`（0–100）明定為產品內部可重現動作檢核指標，若有效指標權重覆蓋率 `< 70%`，必須設 `overall_nullable = null` 並顯示「資料不足 / 無法可靠評分」。
4. **離線優先（Offline-First）**：`enable_external_llm` 預設為 `False`（`LLM_PROVIDER=none` 完整可用），以規則式幾何證據引擎（`RuleBasedCoachProvider`）提供診斷與 Drill 練習，絕不強迫用戶先填外部 API Key。

---

## 2. 系統架構與 Monorepo 檔案版圖

### 2.1 服務拓樸與技術棧
- **前端（`apps/web`）**：Next.js 15.5.28（App Router）、React 19、TypeScript 5.7、Tailwind CSS、Vitest 3.2.7，共有 10 個建置路由（靜態 + 動態）。
- **後端 API（`apps/api`）**：FastAPI、SQLAlchemy 2、Alembic（`0001_initial_schema.py` ~ `0003_tracer_studio.py`）、Pydantic v2、Argon2id 密碼雜湊 + HMAC-SHA256 Token（Cookie / Bearer / Query Token）。
- **背景 Worker（`apps/worker`）**：Redis + RQ（亦支援本機單機測試/桌面版 `inline_worker_fallback=True`），負責 `tasks.py`（轉碼/分析/R3 匯出）與 `tracer_tasks.py`（R4 模型盤點/雙軌分析/R4 特效匯出）。
- **共享分析核心（`packages/analysis`）**：FFmpeg / FFprobe、OpenCV、MediaPipe `PoseLandmarker`（`pose_landmarker_lite.task`）、`ultralytics` YOLOv8x-Pose / YOLOv8n、`tracer/*` 17 個子模組、黃金基準評估（`evaluation/`）。
- **儲存抽象（`packages/storage/s3_client.py`）**：支援 `LocalStorageService`（預設本機 NVMe `~/.golfswinglab/storage`）、`S3StorageService`（MinIO/S3 相容）與 `HybridStorageService`。
- **桌面封裝與部署（`desktop_app.py`、`infra/`）**：PyWebView 原生視窗外殼、Docker Compose（`compose.dev.yml` / `compose.prod.yml`）與 Zeabur 多服務範本（`infra/zeabur/template.yaml`）。

### 2.2 資料庫核心模型（`apps/api/models.py`）
- **R1–R3 核心表（17 張）**：`users`, `user_settings`, `practice_sessions`, `videos`, `uploads`, `upload_parts`, `analysis_jobs`, `swing_segments`, `swing_events`, `pose_artifacts`, `swing_metrics`, `swing_scores`, `favorites`, `exports`, `analysis_feedback`, `audit_events`, `reference_swings`。
- **R4 Tracer Studio 表（8 張）**：`tracer_projects`, `tracer_jobs`, `tracer_track_revisions`, `tracer_manual_edits`, `tracer_anchor_revisions`, `tracer_render_recipes`, `tracer_exports`, `tracer_model_registry`。
  - **關鍵設計**：Studio 所有錨點時間/空間覆寫均記錄於 `tracer_anchor_revisions`，與 R3 `swing_events` / `swing_scores` 完全隔離，確保零互踩。

---

## 3. 目前實作的完整功能清冊

### A. 前端頁面路由（`apps/web/src/app/*`）
1. **`/`（練習場次總覽儀表板）**：顯示個人練習場次列表、平均分/最佳球摘要、導覽列與 401 過期重新登入引導。
2. **`/login`（登入 / 註冊頁）**：支援登入與註冊新帳號，管理 Bearer Token 與 Cookie 憑證。
3. **`/sessions/new`（新增場次與大檔分片上傳頁）**：支援球桿（7I/Driver 等）、慣用手（right/left）、視角設定；以 `computeChunkPlan` 執行預設 8MB 分片續傳與即時進度條，完成後自動派送背景分析任務。
4. **`/sessions/[id]`（場次詳情與時間軸工作區）**：
   - 即時輪詢分析階段進度（probe / proxy / coarse_scan / fine_scan / scoring）與取消/重試控制。
   - 顯示場次級報告、共同動作問題摘要、四大排行榜（綜合分 / IG 視覺分 / 節奏 / 穩定度）。
   - 支援影片時間軸瀏覽、手動新增/刪除揮桿片段、加入精選（Favorites）、建立單球或 2–3 球原始/9:16 匯出任務、開啟雙球比較或進入 R4 Tracer Studio。
5. **`/swings/[id]`（單球分析與專業示範對照頁）**：
   - 內建 `CleanMotionOverlay` Canvas 疊圖（AI 教練模式 / 對照模式 / Pro 圖層開關：骨架、手部軌跡、臀線 Tush Line、頭部框）。
   - 9 階段事件標籤跳轉、分數透明明細（「怎麼算的？」子分數權重與覆蓋率顯示）、`manual_feedback` 回饋紀錄。
   - 整合 `SwingComparisonPlayer`：對接 19–20 類球桿示範庫、Mode A 自然節奏 vs Mode B 階段線性對齊（Top/Impact 0ms 錨點）、`PlaybackDriftController` 平滑調速、雙側獨立 Zoom/Pan、量化姿勢比較表（區分「相對示範差異」與「實驗性參考常模」雙軸徽章）與 Priority Fix Drill 改善課表。
6. **`/tracer-studio/[projectId]`（R4 Golf Tracer Studio 逐幀工作站）**：
   - `TracerCanvasEditor`：鎖定原片高解析串流（顯示 `Source: ORIGINAL` 徽章），60fps `requestVideoFrameCallback` 幀同步繪製、逐幀點位選取/拖拉即時預覽、新增/刪除錨點、0 點切片啟動「標定起飛球位（Launch → Apex → Landing）」生成物理拋物線。
   - `TracerTimeline`：基於 `source_pts_us` 的微秒級時間軸與逐幀步進、Address/Top/Impact/Launch/Finish 時間錨點覆寫。
   - `TracerInspectorPanel` & `TracerStylePanel`：Copy-on-Write 修訂版檢視、Undo/Redo、回滾 Revision 1、重新掃描高解析原片、6 種 Flight FX 風格（`Clean`, `Neon`, `Beam`, `Gradient`, `Tail`, `Pulse`）與 6 組官方預設配方、`artistic_extension` 藝術延伸虛線切換。
   - `TracerExportPanel`：設定構圖（`original` / `9:16` / `16:9`）、CFR 幀率（`30` / `60`）、音訊（`preserve` / `mute`），顯示 Visual Parity 對齊報表並下載 MP4 與 `.tracer.json` Sidecar。
7. **`/exports`（R1–R3 精選短片匯出中心）**：查看單球或合輯匯出佇列狀態與下載 MP4。
8. **`/settings`（個人設定與權重管理）**：設定預設球桿、慣用手、相機視角、動態調整 `Score v1` 5 項權重（儲存後後端即時重算歷史揮桿分數）、離線/外部 AI Coach Provider 設定（僅 Server 端寫入 API Key，絕不回傳瀏覽器）。
9. **`/audit`（Golden Set 真值標註與音訊瞬態校正台）**：逐球檢視並確認/修正 `address` / `takeaway` / `top` / `impact` / `finish` 真值時間碼，支援音訊峰值輔助與 `human_verified` 狀態回溯/重設。

### B. 後端 API 端點群（`apps/api`）
- **系統與認證（`main.py`）**：`/healthz`, `/readyz`, `/api/auth/register`, `/api/auth/login`, `/api/auth/logout`, `/api/auth/me`
- **場次與大檔上傳（`main.py`）**：`/api/sessions` (CRUD), `/api/uploads/initiate`, `/api/uploads/{id}/parts/sign`, `/api/uploads/{id}/parts/{n}/content`, `/api/uploads/{id}/complete`, `/api/uploads/{id}/abort`
- **影片、串流與儲存安全（`main.py`）**：`/api/videos/{id}`, `/api/videos/{id}/stream` (HTTP 206 Range + `X-GSL-Media-Source` header), `/api/storage/file` (含跨用戶 IDOR 與路徑遍歷防護)
- **任務、揮桿與比較（`main.py`）**：`/api/videos/{id}/analyze`, `/api/jobs/{id}` (`cancel`/`retry`), `/api/swings/{id}` (`PATCH`/`DELETE`), `/api/swings/{id}/posture-comparison`, `/api/swings/{id}/deep-insight`, `/api/favorites`, `/api/sessions/{id}/report`, `/api/exports`, `/api/settings`
- **示範庫（`routers/reference_swings.py`）**：20 類球桿目錄、清單/明細、HTTP 206 串流、本機白名單匯入（`/import-local`）、Multipart 上傳、PATCH/DELETE
- **Golden Set 審計（`routers/audit.py`）**：Golden Sets 讀取、事件修正、單球重設、48kHz PCM 音訊峰值擷取
- **R4 Tracer Studio（`routers/tracer_studio.py`）**：18 個 `/api/tracer/*` 端點（Feature flag 保護、Projects CRUD、Models availability、Analyze trigger、CoW Manual Edits/Undo/Redo/Rollback、Anchor Revisions、Render Recipes & Presets、1–10 球批次 Export 與 Sidecar 下載）

### C. CV / 分析 / 特效核心引擎（`packages/analysis/*`）
1. **`probe.py` & `exporter.py`**：`ffprobe` PTS/VFR/Rotation 解析、Safari 相容 H.264 Proxy 轉碼、縮圖提取、R3 單球與多球 9:16 FFmpeg 剪輯。
2. **`detection/scanner.py` & `events/state_machine.py`**：Coarse-to-Fine 掃描、IoU 去重、9 階段有限狀態機、Waggle 抑制與下桿 180~650ms 物理合理性校準、靜止球與空揮/步行負樣本過濾。
3. **`pose/extractor.py` & `yolo_extractor.py`**：MediaPipe Pose Landmarker 與 YOLOv8x-Pose 雙後端抽象。
4. **`scoring/engine.py`**：5 大指標計算與權重加權、70% 覆蓋率閘門、`ig_visual_score` 視覺呈現分數、可解釋 `explanation` 產生。
5. **`posture_comparison.py` & `coach.py`**：2D 等比例影像座標系統（`x_iso = x_norm * A`）、旋轉 Metadata 單次校正守衛、雙軸評語（相對差異 vs 實驗常模）、`RuleBasedCoachProvider` / `OpenAICompatibleCoachProvider` / `GeminiCoachProvider`。
6. **`tracer/*`（17 模組）**：`media_clock.py`、`segment_context.py`、`frame_reader.py`（滑動視窗高解析解碼）、`transforms.py`（與前端 1:1 數學對等）、`clubhead_detector.py`、`shaft_geometry.py`、`swing_tracker.py`、`shot_detector.py`、`shot_tracker.py`、`camera_motion.py`、`roi_planner.py`、`interpolation.py`（PTS-aware Catmull-Rom / Hermite）、`edit_merge.py`、`fx_schema.py`、`fx_renderer.py`、`compositor.py`（像素級 Visual Parity 驗證）、`studio_exporter.py`（FFmpeg 合成 + A/V 同步 + Sidecar 寫出）。

---

## 4. Round 30 本輪已完成修復清單與當前實測狀態

### 4.1 本輪審查並修復項目
1. **儲存層安全強化（IDOR + Path Traversal）**：
   - `packages/storage/s3_client.py`：`LocalStorageService._resolve` 新增 `..`、空字串、Null Byte 檢查及 `.resolve().is_relative_to()` 根目錄逃逸（包含 symlink）防護。
   - `apps/api/main.py`：`get_storage_file`（`GET /api/storage/file`）新增 `_authorize_storage_key`，針對 `raw/`、`proxies/`、`thumbnails/`、`videos/`、`exports/`、`exports/tracer/`、`tracer/tracks/` 與資料庫 `Video`/`ExportJob`/`TracerExportJob` 紀錄強制執行 `verify_owner` 擁有權驗證與 `AuditEvent` 記錄，拒絕跨帳戶讀取與未知私密鍵探測。
   - 新增獨立單元與安全回歸測試 `tests/test_storage_security_guards.py`（2/2 通過）。
2. **R4 Worker 執行期缺陷與 Anchors 載入修復**：
   - `apps/worker/tracer_tasks.py`：移除存取不存在之欄位 `video.raw_info_json`，改從 `PracticeSession` 讀取 `camera_angle` 與 `handedness`；修正 `run_tracer_export_job` 呼叫 `_load_segment_context_from_db` 時未傳入 `project=project` 導致匯出遺漏 Studio 手動 `TracerAnchorRevision` 覆寫之缺陷；補齊 `ctx.timeline` 與 `ctx.source_video_path` 空值防呆。
3. **前後端 Schema / 型別契約對齊**：
   - `apps/api/schemas_tracer.py` 與 `apps/web/src/lib/tracer/types.ts` 將 `original_video_stream_url` 統一修正為可空（`str | None` / `string | null`），反映無原始檔時之真實型別。
   - `apps/web/src/lib/__tests__/tracer_studio.test.ts` 補齊 `CanonicalTrackPoint` 必要欄位 `error_flags` 與 `coordinate_space_version`，修復 `tsc --noEmit` 編譯失敗。
4. **前端匯出與設定頁錯誤修復**：
   - `apps/web/src/app/exports/page.tsx`：修正輪詢條件使用 `e.state || e.status`（原本讀取 `e.status` 導致匯出狀態永遠不自動輪詢）、補上 `failed` 狀態紅色警示、並改用 `buildAuthenticatedMediaUrl` 產生帶認證下載連結。
   - `apps/web/src/app/sessions/[id]/page.tsx`：修正建立匯出任務後讀取 `exp.state || exp.status`（原本僅讀 `exp.status` 顯示 `undefined`）並補上 try/catch 錯誤顯示。
   - `apps/web/src/app/settings/page.tsx`：為 `handleSave` 補上 `catch` 錯誤處理與畫面 Alert 提示。
5. **全域靜態分析清零**：
   - 修復 `packages/analysis/` 與 `apps/` 共 46 項 `mypy` 型別錯誤（含 `posture_comparison.py` 空值縮小、`golden_registry.py` / `golden_eval.py` 變數遮蔽、`state_machine.py` / `scanner.py` TypedDict 與空值守衛、`fx_renderer.py` / `camera_motion.py` / `shot_detector.py` OpenCV 型別對齊、`compositor.py` / `segment_context.py` / `edit_merge.py`）與 27 項 `ruff` Lint 錯誤。

### 4.2 驗證執行結果（Round 30 最新實測）
| 檢查項目 | 指令 | 最新實測結果 | 備註 / 條件 |
|---|---|---|---|
| **Python 型別檢查** | `.venv/bin/mypy apps packages` | `PASS`（63 檔案 0 錯誤） | 最終修改後執行 |
| **Python Lint** | `.venv/bin/ruff check apps packages tests/test_storage_security_guards.py --select F,B,E7,E9 --ignore B008` | `PASS`（0 錯誤） | 最終修改後執行 |
| **前端型別與單元測試** | `npm --prefix apps/web run lint && npm --prefix apps/web test` | `PASS`（`tsc` 0 錯誤；Vitest 2 檔 8/8 通過） | 最終修改後執行 |
| **前端正式建置** | `npm --prefix apps/web run build` | `PASS`（10/10 路由編譯成功，0 錯誤） | 最終修改後執行 |
| **離線單元/CV/Tracer/安全測試** | `.venv/bin/pytest -q tests/test_auto_accuracy_correction.py ... tests/test_tracer_engines.py`（14 個測試檔） | `PASS`（82 passed, 1 skipped, 0 failed in 27.34s） | 最終修改後執行，含新增 `test_storage_security_guards.py` |
| **全量 pytest（未起 Postgres/Redis 容器）** | `.venv/bin/pytest -q` | `141 passed, 2 skipped, 25 failed`（修補前基準） | 25 項失敗皆因本機未啟動 `localhost:25432` PostgreSQL 服務所致 |
| **Gate 2 (Swing Tracer 自動追蹤)** | 25 支實拍切片評估 | `BLOCKED / NOT_VALIDATED` | 缺商業授權 `swingtrace-yolo11m.pt`；純幾何輔助僅 ~39.7% 覆蓋率 |
| **Gate 3 (Shot Tracer 自動追蹤)** | 25 支實拍切片評估 | `BLOCKED / NOT_VALIDATED` | 缺 `>=120fps` 高速攝影機與雙重標註 GT |

---

## 5. 留給 Sol 6.1 重點審查與規劃改版的技術債清单

1. **巨型單體檔案拆解困難度高**：
   - `apps/api/main.py`（2,326 行）、`apps/web/src/components/SwingComparisonPlayer.tsx`（2,265 行）、`packages/analysis/posture_comparison.py`（1,437 行）、`packages/analysis/events/state_machine.py`（1,437 行）、`apps/api/routers/tracer_studio.py`（1,175 行）、`packages/analysis/detection/scanner.py`（1,171 行）、`apps/web/src/app/swings/[id]/page.tsx`（1,048 行）。需要系統性模組化切分（Service Layer 與 UI Subcomponents）。
2. **測試基礎建設與 DB 環境耦合**：
   - 部分測試直接連線 `.env` 預設之 PostgreSQL `localhost:25432` 與現存資料（如 `test_reference_events_consistency.py` 假設庫內剛好有 18 筆示範庫），缺乏透過 `conftest.py` 隔離「純單元 / SQLite 整合 / 需要 Docker Compose 與真實資料的 E2E」測試標記（`pytest.mark`）。
3. **認證、權限粒度與媒體憑證設計**：
   - `?token=` Query String 用於 `<video>` 串流雖解決跨埠 Cookie 問題，但 Token 可能進入存取日誌；未來可評估短效單資源 Scope Media Token。
   - `apps/api/routers/reference_swings.py` 目前的 `/import-local`、`upload`、`PATCH`、`DELETE` 僅驗證 `get_current_user`，在多人部署環境下未區分 `admin` 與一般用戶（個人單機版 OK，SaaS 多租戶有跨用戶竄改共用示範庫風險）。
   - `apps/web/src/app/login/page.tsx` 在前端預設填入開發用帳密狀態（`useState("golfer@swinglab.local")` 等），正式公開版應移除預設密碼預填。
4. **R3 單球播放器與 R4 Studio 體驗斷層**：
   - `apps/web/src/app/swings/[id]/page.tsx` 的 `stepFrame` 仍以固定 `33.333ms` 步進，尚未統一使用真實 FPS / `source_pts_us`；且「R3 單球檢視 + 雙球比較」與「R4 Tracer Studio」目前是分離頁面，使用者工作流可進一步設計流暢串接與統一播放器核心。
5. **CV 自動追蹤受限下的「半自動 / 輔助追蹤」產品化設計**：
   - 既然 30/60fps 單鏡頭無法合法通過全自動 Swing/Shot Tracer 門禁，如何重新設計 **Human-in-the-Loop（點擊 2–3 個關鍵幀引導局部追蹤 / 光流吸附）** 與高幀率 iPhone 120/240fps 支援，既提升效率又不違背誠信原則，是最重要的產品設計題。
6. **Mac 獨立打包與 Zeabur 雲端自動化**：
   - 目前桌面版為 `repo-dependent developer Mac app`；`infra/zeabur/template.yaml` 尚未經過真實雲端部署實測；`packages/contracts/openapi.json` 與 `types.ts` 需要 CI 自動校驗避免前後端漂移。

---

## 6. 給 ChatGPT Sol 6.1 的審查與改版規劃 Prompt

請將以下虛線框內完整 Prompt 複製給 **ChatGPT Sol 6.1**，開始全盤架構審查與改版規劃：

```markdown
你現在以 Principal Product Architect / Staff CV & Full-Stack Engineer 的身分，接手審查並規劃 **Golf Swing Lab（AI 高爾夫揮桿分析系統）** 的下一階段全面改版（vNext / R5）。

### 【背景與嚴格限制】
1. 我已提供完整的《Golf Swing Lab 接手說明書》（含產品定位、R0–R4 功能版圖、DB/API/CV 架構、Round 30 已修復與實測盤點、以及已知技術債清單）。
2. 本專案最高紅線為 **Truthfulness & Anti-Hallucination（最高誠信原則）**：
   - 2D DTL 單鏡頭影片**絕對不可**編造球速、桿頭速度、飛行距離、Smash Factor、3D 旋轉角度、桿面角或實際球路（Slice/Hook）。
   - 未經真實標註或受限於商用權重/硬體（如 30/60fps 下的 Gate 2 Swing 自動追蹤、Gate 3 Shot 自動追蹤），必須維持 `BLOCKED / NOT_VALIDATED` 與降級標記，不可用合成動畫或手腕座標冒充實測追蹤。
   - `LLM_PROVIDER=none` 離線規則式引擎必須能完整運行全部核心流程。

### 【請你依序完成以下 5 項任務】
1. **全面現況健檢與盲點挑戰**：
   - 檢視現有 R0–R4 架構、8 + 17 張資料庫表、R3（單球/比較/教練）與 R4（Tracer Studio）的工作流切分、安全邊界（含媒體 Query Token、示範庫權限粒度、SaaS 多租戶隔離）、以及測試基礎建設，列出我們目前可能遺漏的高風險設計漏洞或產品摩擦點。
2. **UI/UX 與產品工作流再設計（Product Redesign）**：
   - 針對「個人練習場用 iPhone 錄 10–30 分鐘影片 → 回來復盤 → 雙球對照 → 製作/匯出彈道與揮桿軌跡短片」這條核心旅程，提出更直覺的資訊架構（Information Architecture），特別檢討 `/sessions/[id]`、`/swings/[id]` 與 `/tracer-studio/[projectId]` 的整合方式與 Mobile-First 操作流暢度。
3. **巨型模組重構藍圖（Codebase Refactoring Plan）**：
   - 針對超過千行的單體檔案（`apps/api/main.py`、`SwingComparisonPlayer.tsx`、`posture_comparison.py`、`state_machine.py`、`tracer_studio.py`、`scanner.py`），提出不中斷現有功能與測試的漸進式拆解邊界、Service Layer 抽象與 API Contract CI 同步方案。
4. **CV / Tracer 實用化演進策略（誠信前提下的效率突破）**：
   - 在堅持不造假的前提下，針對目前 Gate 2（缺商用桿頭權重、高遮擋）與 Gate 3（缺 120fps+ 攝影機）的現實限制，設計具體可落地的技術路線（例如：Human-in-the-Loop 關鍵 3 幀引導光流追蹤、iPhone 120/240fps VFR/HEVC 專用路徑、開源/自建小規模標註資料集收集與評估閉環）。
5. **分階段改版執行計劃（Roadmap & Acceptance Gates）**：
   - 產出一份可由工程師直接執行的改版 Roadmap（拆分為 P0 止血與基礎設施、P1 架構重構與 UX 整合、P2 半自動追蹤與新功能），每階段明確列出：目標、修改範圍、不相容風險、回滾策略、與可量化的客觀 Acceptance Criteria（含需區分的單元測試、SQLite 整合測試、Docker E2E 與真實實機標記）。

請先向我確認你是否需要先讀取專案中特定檔案（例如 `apps/api/main.py`、`apps/api/models.py`、`SwingComparisonPlayer.tsx`、`tracer_studio.py` 或 `packages/analysis/posture_comparison.py`）的程式碼細節，再開始輸出第一版深度審查報告與改版計劃；所有回應與文件請一律使用繁體中文（台灣）。
```
