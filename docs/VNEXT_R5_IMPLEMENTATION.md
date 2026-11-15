# Golf Swing Lab vNext / R5 實作與驗證

2026-11-15 · 實作基準 `62f47df` · [改版計畫](VNEXT_R5_ARCHITECTURE_REVIEW_AND_ROADMAP.md)

## 已實作

| 階段 | 交付 |
| --- | --- |
| P0 | 同來源媒體改用伺服器保存、可撤銷的 HttpOnly Cookie。API 不再接受 Query Token。鎖定管理員示範匯入與修改、Golden Set 授權、儲存鍵登錄與可讀狀態。分片限制、ETag、大小與 SHA-256 檢查已接通。生產環境由 Worker 驗證合併的影片，未驗證不得串流。資料庫派工紀錄可補派 Redis，重掃保留 Studio、收藏、回饋或匯出關聯的片段。Tracer 提交匯出時保存來源、片段時間、軌跡、錨點與配方。場次刪除會撤銷關聯媒體讀取並安排物件清理。 |
| P1 | 場次可跨影片選兩球比較，依片段起點、上桿頂點或估計擊球對齊。既有單球及 Studio 深連結保留，Studio 可回場次球列，開啟工作區時不會自動重掃。單球與 Studio 逐幀使用對應媒體時間碼。原片時間碼不足時，Studio 限於預覽。一般與 Tracer 匯出共用匯出中心。已抽出 Auth、媒體服務、Tracer 匯出輸入與輔助追蹤服務、示範匯入介面、姿勢幾何、音訊分析及可觀測指標。 |
| P2 | Studio 可選一至三個可見桿頭影格，檢視並採用局部光流候選。缺點位、低紋理或前後追蹤誤差過大時停止傳播。人工點與推估點分別記錄，推估線無追蹤連結時斷開。採用會新增可回滾修訂。PyAV 原片解碼核對影格 PTS，呈現取樣幀率與實際拍攝幀率分開。MP4 與 sidecar 可辨識人工輔助推估和示意球路。新增雙人標註盲測評估程式，按素材條件輸出覆蓋、誤畫及像素誤差。 |

所有核心流程保留 `LLM_PROVIDER=none`。自動 Gate 2／3 維持 `BLOCKED / NOT_VALIDATED`。介面不會把三幀引導或 120／240 fps 呈現取樣當成拍攝幀率認證，也不產生球速、桿頭速度、飛行距離、Smash Factor、精確 3D 角度、桿面角或實際球路。

## 本機啟用與升級

1. 以 `uv sync --locked` 取得新增的原片解碼相依。Web 端用 `npm --prefix apps/web ci` 安裝依賴。
2. 對目標 DB 執行 `uv run alembic -c apps/api/alembic.ini upgrade head`。新版 migration 分別新增可撤銷工作階段、Tracer 匯出快照及 RQ 派工紀錄。
3. 同時更新 Web、API 與 Worker。瀏覽器升級後需重新登入。Next.js 以 `API_UPSTREAM_URL` 指定只供伺服器存取的 FastAPI 位址，預設本機 `http://127.0.0.1:28000`。Compose 生產版使用服務網路位址，對外提供 HTTPS Web 並配置 `APP_BASE_URL`、獨立密鑰及儲存憑證。
4. 要試用桿頭引導，設定 `ENABLE_TRACER_ASSIST=true` 並重新啟動 API。原片載入後，進 Studio 選取引導點、檢視候選，再採用修訂。此功能預設關閉。
5. 生產環境關閉本機匯入與 Golden Set 標註，關閉 inline worker。資料庫的待派工紀錄由 Worker 補派。生產版上線前，輪替用於舊 Bearer 的登入密鑰並同步部署，避免把新 Cookie 登出等同於舊 Bearer 作廢。

版本回退先排空工作，保留新 migration 與資料。回退 Web 時須選用支援同來源 Cookie 的版本，半自動功能可直接關閉。已接受的軌跡與匯出可按既有流程讀取。舊瀏覽器工作階段需要重新登入。生產環境持續維持資料與媒體授權限制。

## 驗證與未關閉項目

- 單元、SQLite 與 PostgreSQL／Redis 整合回歸見 [測試報告](TEST_REPORT.md)。同來源 HTTP smoke 走已建置的 Next.js 與 FastAPI，驗證登入、Cookie、上傳、原片 Range、場次刪除與登出，使用合成短片及隔離儲存。
- PostgreSQL migration 往返與 Redis 補派有實際容器證據。MinIO 的 Docker Hub 及 Quay 映像拉取遭拒，本輪的媒體整合使用暫存 Local Storage。完整 MinIO／Compose 流程仍待環境可用後補測。
- 尚未驗證 iPhone Safari 實機、10／30 分鐘斷線續傳、雙球同步 P95、更新後的原生 WebKit 24 組像素驗收，及高速 iPhone 原片／雙標註盲測。合成 240 fps 影格測試涵蓋時間碼與解碼，無法代表真實追蹤準確率。
- P0 目前涵蓋提交後未派送的補派及原子領取。運算中強制終止的完整復原矩陣、帳號總容量配額、物件保留週期與雲端回收驗證仍待下一輪。新增服務是漸進拆分，仍有共用播放控制與原片、代理片逐格對照的後續工作。
- CI 已同步 OpenAPI 與產生的 TypeScript，檢查既有 HTTP 操作及成功狀態是否移除。更細的回應欄位相容性仍須擴充。

## 盲測輸入

使用 `uv run python scripts/evaluate_vnext_tracer_blind.py truth.json predictions.json --mode assisted` 產生分層統計。真值指定 `split=holdout`，各片段列出 `id`、`target`、`capture_group`、`source_sha256`、正立畫面尺寸、雙人標註 ID 與 `annotation_status=adjudicated`。逐幀填原片 `source_pts_us`、`visibility`，可見時填 `x_norm` 與 `y_norm`。預測清單包含同一片段及來源雜湊，點位照原始 provenance。腳本輸出統計，驗收結果仍須按 Roadmap 樣本與門檻獨立審核。
