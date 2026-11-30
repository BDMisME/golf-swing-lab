# Golf Swing Lab vNext / R5 實作與驗證

2026-11-16 · 續作基準 `02e3bab` · [改版計畫](VNEXT_R5_ARCHITECTURE_REVIEW_AND_ROADMAP.md)

## 已實作

| 階段 | 交付 |
| --- | --- |
| P0 | 同來源媒體改用伺服器保存、可撤銷的 HttpOnly Cookie。API 不再接受 Query Token。鎖定管理員示範匯入與修改、Golden Set 授權、儲存鍵登錄與可讀狀態。分片限制、ETag、大小與 SHA-256 檢查已接通。生產環境由 Worker 驗證合併的影片，未驗證不得串流。資料庫派工紀錄可補派 Redis，重掃保留 Studio、收藏、回饋或匯出關聯的片段。Tracer 提交匯出時保存來源、片段時間、軌跡、錨點與配方。場次刪除會撤銷關聯媒體讀取並安排物件清理。 |
| P1 | 場次可跨影片選兩球比較，依片段起點、上桿頂點或估計擊球對齊。既有單球及 Studio 深連結保留，Studio 可回場次球列，開啟工作區時不會自動重掃。單球與 Studio 逐幀使用對應媒體時間碼。原片時間碼不足時，Studio 限於預覽。一般與 Tracer 匯出共用匯出中心。已抽出 Auth、媒體服務、Tracer 匯出輸入與輔助追蹤服務、示範匯入介面、姿勢幾何、音訊分析及可觀測指標。 |
| P2 | Studio 可選一至三個可見桿頭影格，檢視並採用局部光流候選。缺點位、低紋理或前後追蹤誤差過大時停止傳播。人工點與推估點分別記錄，推估線無追蹤連結時斷開。採用會新增可回滾修訂。PyAV 原片解碼核對影格 PTS，呈現取樣幀率與實際拍攝幀率分開。MP4 與 sidecar 可辨識人工輔助推估和示意球路。新增雙人標註盲測評估程式，按素材條件輸出覆蓋、誤畫及像素誤差。 |

所有核心流程保留 `LLM_PROVIDER=none`。自動 Gate 2／3 維持 `BLOCKED / NOT_VALIDATED`。介面不會把三幀引導或 120／240 fps 呈現取樣當成拍攝幀率認證，也不產生球速、桿頭速度、飛行距離、Smash Factor、精確 3D 角度、桿面角或實際球路。

## 本機啟用與升級

1. 以 `uv sync --locked` 取得原片解碼相依。Web 端使用 Node.js 22.12 以上的 22.x 或 24.x，執行 `npm --prefix apps/web ci` 安裝依賴。
2. 對目標 DB 執行 `uv run alembic -c apps/api/alembic.ini upgrade head`。目前 head 為 `0009_proxy_frame_map`。既有的代理影片在下一次重建代理時取得原片 PTS 對照。舊 Tracer 匯出保留原先的下載行為。
3. 同時更新 Web、API 與 Worker。瀏覽器升級後需重新登入。Next.js 以 `API_UPSTREAM_URL` 指定只供伺服器存取的 FastAPI 位址，預設本機 `http://127.0.0.1:28000`。Compose 生產版使用服務網路位址，對外提供 HTTPS Web 並配置 `APP_BASE_URL`、獨立密鑰及儲存憑證。
4. 要試用桿頭引導，設定 `ENABLE_TRACER_ASSIST=true` 並重新啟動 API。原片載入後，進 Studio 選取引導點、檢視候選，再採用修訂。此功能預設關閉。
5. 生產環境關閉本機匯入、Golden Set 標註和 inline worker。Compose 指定隨程式附帶的 MediaPipe，待 API 確認資料庫、Redis 和 MinIO 就緒後啟動 Web 與 Worker。API 和 Worker 映像預設使用 CPU 版 PyTorch。使用 GPU 的建置可明確傳入 `UV_TORCH_BACKEND`。資料庫的待派工紀錄由 Worker 補派。生產版上線前，輪替用於舊 Bearer 的登入密鑰並同步部署。

版本回退先排空工作，保留新 migration 與資料。回退 Web 時須選用支援同來源 Cookie 的版本，半自動功能可直接關閉。已接受的軌跡與匯出可按既有流程讀取。舊瀏覽器工作階段需要重新登入。生產環境持續維持資料與媒體授權限制。

## 本輪補強與驗證邊界

- P0 每帳號預設保留 64 GiB 原片容量，包含未完成上傳。未完成或驗證失敗的上傳滿 24 小時進入回收。一般和新版 Tracer 匯出按帳號保存設定回收，原片與 Studio 修訂仍由場次管理。Worker 僅在 RQ 確認終止，或工作已超過逾時加安全區間且 Redis 無紀錄時，嘗試取得 PostgreSQL 工作鎖並補派。已在開發 Compose 的 PostgreSQL、Redis、MinIO 服務實測匯出程序中斷與到期回收。
- P1 新代理產生時把轉碼器實際選取的輸入影格 PTS 存成對照檔。單球頁能以對照檔將播放位置帶進 Studio。缺少對照的舊檔直接開啟 Studio，精準編修仍依原片時間表與可用的畫面尺寸。拆出上傳路由、比較型別、姿勢比較契約與改善建議、事件資料型別、Tracer 回應及候選區間計算。CI 重新產生 OpenAPI 與 TypeScript，並檢查既有成功狀態及具名回應欄位。
- P2 評估器按拍攝層列出正／負片、可見覆蓋、錯畫、P50／P90 像素誤差，以及人工與輔助模式的成對耗時。合成高速案例用於確認解碼及時間映射。實拍精度與省時幅度需獨立雙人標註及計時。
- [測試報告](TEST_REPORT.md) 記錄開發與生產 Compose 本機驗證、實際 macOS WKWebView 與各項狀態。完整故障與併發次數矩陣、全旋轉與來源切換矩陣、iPhone 實機長片及五人驗收、對外 HTTPS 環境與日誌仍須驗證。原有專業比較播放器的播放控制可以繼續分批抽離。

此後複驗增加了四類工作的六個實際中斷點、10 組匯出與錨點編修併發、10／30 分鐘的受控負載基線，以及 macOS WebKit 90°／270° VFR 逐幀與原片／代理切換。公開 HTTPS／APM、實機長片和雙人盲測仍待驗收。 [複驗數據](reports/vnext_r5_acceptance.json)

## 盲測輸入

使用 `uv run python scripts/evaluate_vnext_tracer_blind.py truth.json predictions.json --mode assisted` 產生分層統計。真值指定 `split=holdout`，各片段列出 `id`、`target`、`capture_group`、`source_sha256`、正立畫面尺寸、雙人標註 ID 與 `annotation_status=adjudicated`。逐幀填原片 `source_pts_us`、`visibility`，可見時填 `x_norm` 與 `y_norm`。預測清單包含同一片段及來源雜湊，點位照原始 provenance。輔助流程的成對計時以 `manual_seconds`、`guided_seconds` 記錄。腳本輸出統計，驗收結果仍須按 Roadmap 樣本與門檻獨立審核。
