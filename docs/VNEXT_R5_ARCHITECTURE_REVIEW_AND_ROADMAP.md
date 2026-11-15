# Golf Swing Lab vNext / R5 深度審查與改版計畫

2026-11-15 · 原始碼基準 `d7d7ccc` · 產品線「R3 復盤與教練 → R4 Tracer Studio → vNext / R5」。這裡的 R5 是產品版本。`AGENTS.md` 的 R5 是早期偵測工程里程碑，兩套編號並存。

建議交付順序為 **P0 修正權限與保全使用者成果 → P1 串起復盤、比較與製作 → P2 小規模驗證半自動追蹤**。可以維持個人手動 Studio Beta 的既有證據，對外 SaaS 上線須先完成 P0 門檻。Gate 2、Gate 3 各自需完成實拍驗證，半自動通過也不會自動提升這兩關的狀態。

本輪為接手文件與原始碼靜態審查。Round 29、30 既有測試數字均為歷史紀錄。本輪新增的時間、品質與成功率門檻均為提案。證據基準見 [Round 30 接手說明書](SOL_6_1_HANDOFF_AND_REVIEW_GUIDE.md) 與 [R4 驗收報告](r4/FINAL_DELIVERY_REPORT.md)。

## 1. 現況健檢

### 1.1 系統與 25 張表的責任

Next.js 管理使用者工作區，FastAPI 與 SQLAlchemy 管理身分、狀態和持久化，Redis/RQ 是既有 R3 派工選項。R4 路由部分直接執行分析或渲染，也使用 API 內的執行緒。Local、S3/MinIO、Hybrid 共同供應原始影片、代理影片與匯出。PyWebView 包裝同一套 Web/API，部署另有 Compose 和 Zeabur 樣板。依 [API 組裝](../apps/api/main.py#L96)、[Tracer 分析路由](../apps/api/routers/tracer_studio.py#L408)、[儲存實作](../packages/storage/s3_client.py#L61)、[資料模型](../apps/api/models.py#L31) 及 [R4 migration](../apps/api/migrations/versions/0003_tracer_studio.py#L13)。

| 邊界 | 模型 | vNext 決策 |
| --- | --- | --- |
| 既有 17 表 · 身分與稽核 | `users`、`user_settings`、`audit_events` | 目前帳號就是隔離單位。將使用者、管理員與標註者的權限按用途分開。等團隊共享成為需求才導入工作區與成員表。 |
| 既有 17 表 · 場次與匯入 | `practice_sessions`、`videos`、`uploads`、`upload_parts`、`analysis_jobs` | 任務與素材分開生命週期。Session 刪除、取消上傳、重試與清理可分別復原，保留來源雜湊。 |
| 既有 17 表 · 復盤與匯出 | `swing_segments`、`swing_events`、`pose_artifacts`、`swing_metrics`、`swing_scores`、`favorites`、`exports`、`analysis_feedback` | 場次重掃保留有下游依賴的穩定球 ID，對事件與分析結果做版本化。復盤、收藏和匯出持續指向正確版本。 |
| 既有 17 表 · 示範 | `reference_swings` | 現為共用表。P0 定為管理員維護、已登入者讀取的策展目錄。若日後允許私人示範，先補 owner、可見性和串流授權。 |
| Tracer 8 表 · 專案、任務、編修 | `tracer_projects`、`tracer_jobs`、`tracer_track_revisions`、`tracer_manual_edits`、`tracer_anchor_revisions` | 維持 Studio 與 R3 事件及分數的寫入隔離。加上專案來源版本、編輯前置版本、作用中修訂的原子切換。 |
| Tracer 8 表 · 輸出與模型 | `tracer_render_recipes`、`tracer_exports`、`tracer_model_registry` | 提交匯出時凍結輸入。模型登錄為系統層資訊，權重路徑與部署細節只供操作人員。 |

`AGENTS.md` 描述 Score v1。實際預設版本字串為 `score-v2.1`，且設定頁可觸發歷史重算。P0 鎖定現有回應與測試 fixture，明訂公式版本、使用者權重版本和重算政策。保留覆蓋率低於 70% 時 `overall_nullable=null`，比較不同版本時標示差異。見 [評分設定](../apps/api/config.py#L115) 與 [設定更新](../apps/api/main.py#L2245)。

### 1.2 風險與盲點

| 優先 | 原始碼確認 | 影響與修正方向 |
| --- | --- | --- |
| P0 | 共用 `get_current_user` 接受查詢字串中的登入 Token。瀏覽器將同一個預設七天憑證存入 localStorage 並放進媒體網址。登出只清 Cookie。[驗證](../apps/api/auth.py#L52) · [共用依賴](../apps/api/auth.py#L125) · [前端](../apps/web/src/lib/tracer/transforms.ts#L176) · [登出](../apps/api/main.py#L328) | 媒體憑證外洩的影響範圍等同整個帳號。Web 採同來源 HttpOnly Cookie，寫入檢查 CSRF/Origin。確有跨來源需求時，另發 5 分鐘、只限指定媒體 ID、版本與讀取方法的票券，續期僅在登入狀態有效。停用共用 Query Token，輪替舊憑證。私有媒體、票券響應採 `private, no-store`，代理、APM、客戶端錯誤收集與存取日誌遮罩敏感查詢。 |
| P0 | 示範串流宣告 `token` 但未驗證，且回應指定公開快取。示範新增、匯入、修改、刪除驗證登入身分，沒有角色判斷。本機匯入涵蓋整個應用程式資料目錄。[示範串流](../apps/api/routers/reference_swings.py#L415) · [本機匯入](../apps/api/routers/reference_swings.py#L482) · [修改](../apps/api/routers/reference_swings.py#L644) | 目錄與串流權限不一致，一般帳號可改變他人使用的比較基準。雲端停用本機匯入。個人版保留管理員從獨立匯入目錄上傳。示範片媒體、比較端點的 `ref_id` 和目錄使用同一套讀取規則。 |
| P0 | Golden Set list/detail 找不到自己的影片時退回全庫 SHA 查詢，回應包含影片及場次 ID。修改、重設和擷取音訊只要求登入。[Golden Set 路由](../apps/api/routers/audit.py#L49) | 跨帳號的 metadata 可能外露，低權限操作可污染共用真值。刪除全庫 fallback、預設關閉雲端標註台，標註者可讀寫指定資料集。驗收集使用簽章或雜湊固定的唯讀版本，標註修改有獨立稽核。 |
| P0 | Production Compose 傳入的 secret、bucket 環境變數名稱與設定欄位不符，且未明定 `APP_ENV=production`。登入頁有開發帳密預填。[Compose](../infra/compose.prod.yml#L42) · [設定](../apps/api/config.py#L86) · [登入頁](../apps/web/src/app/login/page.tsx#L8) | 環境命名不一致可能繞開預期的啟動檢查。部署以生產模式啟動，強制注入 secret、管理員與儲存憑證並關閉 inline fallback。移除帳密預填，應用帳號與 DB／Redis／物件儲存的網路出入口最小化。 |
| P0 | 可選 LLM 路徑在全域啟用後，可組合使用者設定的 base URL 與系統預設 API Key。場次教練快取只用場次 ID、球數及 Provider。[教練 API](../apps/api/main.py#L1994) · [個人設定](../apps/api/main.py#L2245) | 啟用外部功能後，有憑證誤送風險。租戶部署先停用外部路徑，日後由營運管理出站位址清單並綁定憑證與 Provider。快取以 owner、分析 revision、評分權重、示範 revision、教練版本與同意狀態為準。 |
| P0 | 長片重掃會刪除非 `manual_override` 的舊片段，Studio project FK 指向該片段並可級聯刪除。匯出建單只凍結部分配方，Worker 執行時讀取當下作用中的軌跡、錨點與配方。[掃描寫入](../apps/worker/tasks.py#L208) · [模型](../apps/api/models.py#L498) · [匯出建單](../apps/api/routers/tracer_studio.py#L1029) · [渲染](../apps/worker/tracer_tasks.py#L532) | 重跑分析可能移除已編修專案。預覽到匯出之間的修改也可能改變輸出。P0 先擋住影響既有作品的重掃或停用該入口，之後對有下游依賴的球保留穩定 ID 或封存版本。匯出建單凍結每球來源 SHA、時間範圍、軌跡／錨點修訂、配方、構圖與輸出版本。 |
| P0 | Tracer `run_sync` 預設為真，非同步路徑會在 API 行程啟 daemon thread。建專案是先查再新增，編修使用最大修訂號加一，缺少共同鎖或版本比較。[Schema](../apps/api/schemas_tracer.py#L28) · [建立專案](../apps/api/routers/tracer_studio.py#L274) · [編修](../apps/api/routers/tracer_studio.py#L565) | 重複點擊或 API 重啟可能造成重複工作、懸掛任務、修訂競爭及孤立物件。雲端走持久佇列與同一個修訂提交服務，API 在 DB 交易內寫入任務與待派送紀錄，復原程序補派。Worker 以狀態與 lease 原子領取；對同專案寫入做版本比較，衝突可重新載入。 |
| P0 | Web 逐片把上傳內容送 API，該路徑會把一片讀進記憶體。合併後還在請求中下載完整物件並 probe。場次刪除路由只刪 DB 記錄。[上傳端](../apps/web/src/app/sessions/new/page.tsx#L38) · [後端](../apps/api/main.py#L690) · [合併](../apps/api/main.py#L818) · [刪除](../apps/api/main.py#L495) | 需驗證大檔併發、失敗重試與刪除的實際資源成本。P0 加入分片長度、數量、校驗與 quota，限制並監測解析程序，將完整 probe 移至可重試 Worker。以 tombstone 禁止新讀取，清理器回收原片、代理、暫存、sidecar、匯出與殘留 multipart。現行 R4 檔案讀取也須在乾淨 MinIO Worker 驗證。[Tracer 原片解析](../packages/analysis/tracer/segment_context.py#L94) |
| P1 | R3 單球固定 33.333 ms 步進，Studio 有原片時間表也有推算 CFR grid。原片與代理片的來源切換、旋轉和比較錨點各有不同處理。[單球步進](../apps/web/src/app/swings/%5Bid%5D/page.tsx#L227) · [時間表](../packages/analysis/tracer/media_clock.py#L169) · [Studio 入口](../apps/web/src/app/tracer-studio/%5BprojectId%5D/page.tsx#L499) | 30 fps 步進操作移到 60 fps 或 VFR 會落在錯誤影格。預覽代理時須顯示來源。能編修的影格需有可追到原片的 PTS 與像素轉換。 |
| P1 | `deep-insight` 缺乏可用動作差異時仍生成預設觀察和 0.85 信心度。Studio 起手式可用推算時間補藝術控制點。[教練入口](../apps/api/main.py#L1736) · [人工軌跡生成](../packages/analysis/tracer/edit_merge.py#L240) | 證據不足時應回傳缺資料及原因。畫面與輸出要區分可見點、人工輸入、推估與視覺特效。評分、訓練資料與自動 Gate 均排除無觀測的資料。 |
| P0 驗證 | CI 有 Postgres、Redis、MinIO，但指定後端測試只跑三個檔案。部分其他測試用全域 DB 連線與固定 18 筆示範。已提交 OpenAPI 是 27 paths／34 operations，未收錄目前 audit、reference、tracer 路由。接手文件列出的 register 未見於當前路由。[CI](../.github/workflows/ci.yml#L9) · [測試](../tests/test_reference_events_consistency.py#L34) · [OpenAPI](../packages/contracts/openapi.json#L8) · [Auth 路由](../apps/api/main.py#L289) | 既有手動 Beta 驗收需保留，CI 要改用分層測試、可重建 seed、合約差異檢查，並明確決定登入頁是否保留註冊入口。 |

多人資料以服務端 session 的 owner 作為上下文，每次查詢先帶 owner，再讀關聯資料。私有物件鍵從已核權的資料列取出，複雜的批次與 Worker 同樣逐筆驗證 web 提交者、場次、影片、球和 Tracer project 的歸屬。以 PostgreSQL 複合 FK 補強有重複 owner 欄位的核心鏈，例如 `(owner_id, video_id)`。遷移先統計並處理既有不一致列，對私有物件一致回傳 404 並留稽核。Round 30 的儲存層穿越與 owner 防護繼續保留。

Round 30 文件記錄離線子集 82 通過、1 跳過。全量的 25 個失敗是修補前、缺 live PostgreSQL 的結果。Round 29 的 167 通過與 WKWebView 24/24 屬於歷史手動流程證據。完整測試目前最需要的是乾淨環境可重現性，以及使用兩個普通帳號驗證資料讀取、寫入、背景任務和媒體等多入口。

## 2. 產品工作流與資訊架構

```mermaid
flowchart LR
  A[新增場次與上傳] --> B[場次復盤]
  B --> C[檢視單球]
  B --> D[選兩球比較]
  C --> D
  C --> E[製作短片]
  D --> E
  E --> F[匯出中心]
  F --> B
```

| 入口 | 場景與行動 |
| --- | --- |
| `/sessions/new` | 選長片或多段原片，記錄球桿、視角、慣用手。每檔顯示已送達分片與後端處理階段。Safari 被暫停時提示回來繼續。保存場次／上傳 ID 與分片進度，必要時請重新選原檔並比對檔案指紋。完成後引導回該場次。 |
| `/sessions/[id]` | 復盤主工作區。首屏顯示進度或「待確認／可復盤」摘要與一個建議行動。球列表優先提供篩選、收藏、待確認與跳回時間軸。選兩球後出現底部比較列。場次同時有成功和失敗的檔案時，成功的部分可先看。 |
| `/swings/[id]` | 單球深連結與場次內共用的檢視元件。播放、事件及一項優先改善放上方，分數公式與骨架圖層可展開。保留「跟本場另一球比較」與「跟示範比較」，以來源、視角、校正狀態和版本標示差異。 |
| `/sessions/[id]?compare=A,B&align=top` | 新的可返回比較入口。球員的兩球與示範為兩種來源模式。以 Top、估計擊球或自然節奏對齊，缺錨點時禁用該模式並顯示原因。手機預設直向堆疊兩段畫面及一套控制，橫向空間足夠時並排。 |
| `/tracer-studio/[projectId]` | 保留獨立深連結與 `seg_` 舊入口轉接。從復盤帶入球 ID、游標時間、來源場次並返回原列表位置。手機先顯示裁切預覽與預設，進階逐幀、錨點、修訂與樣式用底部面板切換。選取或開啟既有作品不派出掃描，開始追蹤須明確操作。 |
| `/exports` | 以單一清單呈現一般短片與軌跡短片。保持既有 R3 與 R4 匯出端點和球數上限，各任務顯示來源、選取的修訂、進度、錯誤與重試。由 Studio 匯出時直接顯示進度，可離開編輯器。 |

URL 只保留資源 ID、比較模式與對齊方式。游標和捲動位置存在當前使用者的工作階段，專案草稿與所有修訂由後端持久化。深連結由伺服器重新核權。手機用大按鈕和單手可及的播放、前後一格與標註控制，縮放與拖曳提供按鈕替代。切換模式或登出時釋放不用的解碼器，標註草稿有保存狀態且不因重新登入遺失。

四種片上標記為「影像可見」、「人工標記」、「局部推估」、「示意特效」。球不可見時提示「畫面中無法可靠辨識球」，可選原片短剪、人工補點或輸出明確標成「示意軌跡」的特效。示意標記同時寫進可分享 MP4 和 sidecar。保留「估計擊球時間」的上游語意，畫面相同也不把空揮或來源不明當成擊球確認。

## 3. 漸進式重構與 API 合約

先固定路由、錯誤碼、已儲存 revision、評分結果與時序基線。每支 PR 對應一個可獨立復原的模組。純搬移 PR 保留既有 import、position role、事件順序、分數權重以及空值語意。處理演算法變化時另用版本與明確驗收。先拆出可測的純函式，最後拆排程與 UI 狀態。

| 現況 | 先抽出的責任 | 保護既有行為 |
| --- | --- | --- |
| `apps/api/main.py` 2,326 行 | 先抽 Auth／Media，再抽 Upload／Job、Sessions／Swings、Reports／Exports。保留 `main:app` 組裝、中介層、lifespan、設定和健康檢查。 | 逐端點移到 `APIRouter`，維持 path、status、headers、operation ID 與依賴覆寫。授權修正的行為變更單獨提交。[主 API](../apps/api/main.py#L153) |
| `SwingComparisonPlayer.tsx` 2,265 行 | 先抽示範選擇、差異表與教練區，再拆雙影片視窗、控制列、`useComparisonPlayback`。沿用既有漂移控制器，底層共用媒體時鐘與來源管理。 | 用 fake clock 驗證 seek、rate、事件與 fallback。瀏覽器測試驗證換示範、自然／階段模式、反覆 seek、單側操作與 unmount 清理。[播放器](../apps/web/src/components/SwingComparisonPlayer.tsx#L177) |
| `posture_comparison.py` 1,437 行 | 分出回應模型、等比例幾何與座標、phase 取樣、指標與品質、相對／常模評語與 drill。 | 舊公開函式作為門面。固定 0/90/180/270°、橫直、左右手、雙方缺點位與低信心 fixture。沿用 `x_iso=x_norm*aspect` 及旋轉僅一次。[姿勢對照](../packages/analysis/posture_comparison.py#L724) |
| `state_machine.py` 1,437 行 | 先移出可觀測指標，依序拆候選生成與選取、事件時間修正、輸出組合。 | 保留 `SwingPhaseStateMachine`、`DetectedEvent`、`SwingHypothesis`。對事件排序、事件來源、信心度、拒絕理由做快照。維持估計擊球與空揮分類。[事件狀態機](../packages/analysis/events/state_machine.py#L176) |
| `tracer_studio.py` 1,175 行 | 分出 project 讀取、修訂／錨點／rollback、配方、分析與匯出。將路由直接呼叫其他路由的地方改用 service。 | 保留 schema、舊 project ID 與 sidecar readers。用交易與 idempotency 保護建專案和 revision。渲染只接受版本固定的輸入，R3 事件與分數前後內容須一致。[Tracer 路由](../apps/api/routers/tracer_studio.py#L274) |
| `scanner.py` 1,171 行 | 分離音訊峰值、影片取樣與 coarse window、fine scan 與高 FPS 局部校正、候選去重與品質摘要。 | 保留 `CoarseToFineDetector` 與既有輸出，先固定每窗口候選、IoU 勝出者、真實時間碼及負樣本，再抽排程和 I/O。[掃描器](../packages/analysis/detection/scanner.py#L189) |

**Service Layer。** 讀取 service 取得已核權的資料或明確拒絕。寫入 service 管理交易、狀態轉移與修訂，不依賴 FastAPI Request。SQLAlchemy 模型沿用，先針對跨入口的操作抽 service。API 與 Worker 共用該操作，但各自建立自己的 DB session。儲存、佇列、時間與解碼用小型介面注入，CV 計算接收需用到的資料結構。昂貴的 I/O 和渲染放在短交易之外，提交前以版本／lease 檢查，物件成功寫入才讓 DB 指標可見，失敗後可清理。

**API Contract CI。** 在可配置 DB、無外部服務依賴的匯出模式，用 FastAPI/Pydantic 產生排序固定的 OpenAPI。先補明確的 request／response model 及一致錯誤契約，對 `state/status` 用舊欄位讀取相容層，另定 `null`、缺欄位與軌跡 provenance 的語意。固定 TypeScript 產生器版本，提交或建置時產生前端型別，避免另抄一份 tracer type。CI 重新產生後要求零未提交差異，並和目標分支做相容性比較。對已公開路由核對 operation ID、狀態碼、`206/416`、`Content-Range`、source header，以及 MP4／sidecar 的驗證和 MIME。舊 API 的破壞式變更需版本化。已有別名或過渡讀法採先擴充、再遷移、最後移除。[OpenAPI 匯出器](../packages/contracts/export_openapi.py#L1)

**共用時鐘。** 以原片 SHA、`source_pts_us`、影格索引與座標版本組成編修位置。UI 分開保留 clip-relative time、呈現時間、輸出 CFR 三種時間。以 `requestVideoFrameCallback` 的實際畫面回呼確認 seek，精準編輯遇到瀏覽器跳幀時，使用按原片 PTS 解碼的靜態影格，避免代理片內插產生新證據。利用 sidecar 的代理→原片對照追蹤重複或捨棄影格。涉及旋轉、鏡像、crop、letterbox 時以同一份正規化轉換供點擊、Canvas、比較與匯出。PTS 或映射未知的素材允許粗略瀏覽，停用精準標註。

## 4. CV 與 Tracer 演進

### 4.1 Gate 2 · 三幀引導局部桿頭追蹤

1. 從原片取 Top、下桿早段與隨揮等鄰近候選，使用者挑兩至三個看得清楚桿頭的影格點選。只接受可見區域的人工觀測，允許標記「遮擋／出畫／看不清」。手腕最多協助縮小搜尋區域。
2. 從引導幀向前後做短視窗稀疏金字塔 Lucas–Kanade。候選點用局部紋理、雙向回追誤差、前後解一致性、相機位移與可信區域檢查。以原片 PTS 限制傳播距離，先用 50 ms 單側上限與 1080p 等效 2 px 回追誤差作為開發集起始值。遇到遮擋、模糊、兩側結果不一致或低紋理直接斷線，請使用者補點。閾值在開發集校準後固定，再進盲測。[OpenCV 光流文件](https://docs.opencv.org/4.x/d4/dee/tutorial_optical_flow.html)
3. 存成候選 revision，逐點保留人工／光流／偵測／插值／不可見的來源、frame PTS、ROI、演算法與版本。由使用者接受後寫入 `MANUAL_ASSISTED`，可 Undo/Redo。人工核准光流段仍保留其推估來源。未核准不上片。短時插值或示意曲線在輸出標明，排除於自動追蹤真值與覆蓋指標。

現階段 25 段切片的純幾何覆蓋僅約 39.7%（Round 30）。無授權模型、足量獨立標註與盲測前，30/60 fps 自動模式維持 `BLOCKED / NOT_VALIDATED`。保留手動為預設。模型登錄審核程式碼、權重、訓練來源、商用與再散布權、SHA、CPU/MPS 相容性。先與現有純幾何及光流基線比較，再評估新模型。

### 4.2 Gate 3 · 原片高速路徑

練習場長片照常 30/60 fps，另外錄一小段 120/240 fps 原始 Slo-mo 供特定一球觀測。導入原片時保留容器、codec、PTS timebase、旋轉、慢動作編輯與來源 SHA。有些輸出已把慢動作轉成播放時間或只保留較低呈現幀率，因此以實際解碼的獨立影格與來源中繼資料判定。可復原的拍攝時間與播放時間個別保存。無法確定時標示「高速原片未確認」。代理片只供播放。從估計擊球附近局部解碼，斷點允許缺測。可見段只能描述畫面中的 2D 位置。過曝、球出畫、遮蔽、亮點混淆或沒有可靠連續觀測時維持 `UNAVAILABLE`。[Apple 慢動作拍攝](https://support.apple.com/zh-tw/guide/iphone/iph61f49e4bb/ios) · [FFprobe 影格資訊](https://ffmpeg.org/ffprobe.html)

可見的 Launch 點與畫面外的 Apex／Landing 控制點在介面分別呈現。人工三點只定義螢幕上的曲線。輸出禁止球速、桿頭速度、飛距、Smash Factor、3D 角度、桿面角、實際球路與無證據的擊球確認。高幀率解決部分時間取樣限制，實拍遮擋、快門模糊、曝光和出畫仍會讓追蹤失敗。未有合格原片與雙標註前，Gate 3 維持 `BLOCKED / NOT_VALIDATED`。

### 4.3 實拍標註與評估

- 第一批目標 160 個切片，50 段 30/60 fps 桿頭、50 段 120/240 fps 球、另 60 段保留給驗收，至少 8 位球友、12 個場次。驗收端至少 20 段桿頭、20 段球、20 段困難／負例。包含左／右手、各球桿、室內外、不同光線與距離、鏡頭晃動、無球／空揮、出畫和局部遮擋。切片依球友及原始場次分割，原片與轉碼、重拍相似樣本不得跨集。此規模足供試行，效果推廣需擴大樣本。
- 標註每個 eval 影格的原片 PTS、點位、可見性與遮擋理由。兩人獨立標，1080p 等效座標差大於 4 px 或可見性不一致則仲裁，仍無法辨識歸為不可評估。預先定義計算方式並保存所有拒絕原因。轉供訓練前要求授權與個別同意，並記錄可撤回來源、用途與保存期限。外部開源資料僅以授權明確的檔案為準，資料缺逐幀桿頭／球標註時只使用符合的標註用途。
- 報告按目標、有效拍攝幀率、遮擋與來源分層，列出接受率、可見影格覆蓋率、P50/P90 位置誤差、誤畫率與拒絕率。誤差用源畫面正立短邊換算為 1080 像素。覆蓋率分母為所有 GT 可見影格，含追蹤拒絕的片段。誤畫率獨立計算在不可見／負例上輸出的點。比較「人工全手動」與「三幀輔助」時，以操作者交叉分配，記錄完成時間、點擊次數、成品誤差與取消率。
- 長片獨立驗收另建 10 支 10–30 分鐘 iPhone DTL 影片。以每個場次為單位記錄 Precision、Recall、假陽性／小時、Top/Impact 誤差與未評分率。空揮、走路、試擺及其他打席為負例。已有 25 個切片供回歸，獨立長片及高速短片另計成效。

## 5. Roadmap 與驗收門檻

各階段的量化值是**建議上線門檻**，可拿來建立工作票與測試。P0 先建立現有基線後鎖定硬體、素材清單與計算方式。每次紀錄 Git SHA、migration、素材雜湊、裝置／OS、瀏覽器、FFmpeg、環境、期望及結果。狀態分成軟體檢查的 `PASS/FAIL`、外部條件的 `BLOCKED`、真實效果的 `NOT_VALIDATED`。裝置測試未跑時不得以 CI WebKit 代記。

CI 對所有 PR 跑無服務的 `unit` 與 `sqlite` 檢查，合併前要求 `docker_e2e`。`real_device` 和 `real_accuracy` 由人工啟動，分別產出裝置操作與實拍準確率證據。Postgres 專有約束、鎖、併發和故障復原留在 Docker E2E。效能先量固定環境下 10／30 分鐘素材的首段可播時間、處理等待、每個 Worker 的 RSS、失敗率及磁碟尖峰。P1 搬移版以各項 P95 不劣於 P0 基線 10% 為容量回歸門檻，超過須重測並找出原因。

### P0 · 止血與基礎設施

| 工作順序 | 交付及依賴 |
| --- | --- |
| P0.1 媒體、示範、標註與生產模式 | 先鎖住 SaaS 入口。補生產設定、關閉高權限端點、認證與日誌遮罩。前端改採同來源並接上 scoped media 票券後，停用 Query 登入 Token。 |
| P0.2 續傳、資料保全、任務與匯出 | 加入檔案限制／配額與完整合併驗證。修重掃資料保護、凍結匯出輸入。以 DB 劃分派工與領取，集中 TTL／取消／復原／清理。 |
| P0.3 測試與合約基礎 | 與 P0.1 起同步建立 app factory 和獨立測試 DB。先產出 API 基線及功能回歸矩陣，再把相容性檢查設成 CI 必須通過的項目。 |

相容風險包括舊媒體 URL 失效、舊桌面版 Token 流程、任務格式不同、清理誤刪。採前端與 API 同版部署及桌面升版檢查。現有任務先排空或用舊 worker 完成。匯出快照、job lease、owner 約束先增量遷移，再驗證與切換。清理器先 dry run 並列出對應原片與依賴，再開啟實際清理。回滾時暫停受影響的寫入與派工，切回可核權的既有流程或暫停媒體與匯入。安全限制持續生效，保留 DB 擴充與匯出快照。

| 驗收層 | 完成條件 |
| --- | --- |
| 單元 | 媒體票券過期、受眾、資源、版本與方法都覆蓋。Range 前段、開區間、suffix、無效或越界請求全數符合既定 200/206/416 行為。校驗分片、清理冪等與非法狀態轉移。 |
| SQLite 整合 | 暫存 DB、foreign keys 開啟。以匿名、普通 A、普通 B、管理員／標註者按路由驗證，兩帳號在場次、影片、原片／代理、比較、匯出、Studio 修訂、上傳與 Golden Set 拒絕矩陣 100% 符合預期，無跨帳號內容或 ID。所有核心動線在 `LLM_PROVIDER=none` 且封鎖外部網路時完成。 |
| Docker E2E | 使用獨立 Postgres 16／Redis／MinIO 實例。空 DB 與一份種好 `0003` 的 DB 可升級。驗證 20 次重複／中斷分片合併、10 次重複派工、3 種分析或匯出的前中後重啟，各案例最終只有一筆成功結果或一筆可重試終態。併發匯出與編輯 10 次，全部輸出建單版本。重掃後受保護的作品保全率 100%。以 access/proxy/APM log 確認憑證原文出現 0 次。 |
| 真實實機 | 至少一支 iPhone Safari，以兩個帳號進行原片與代理的 seek 播放、重新登入、匯出下載、播放環境中斷後恢復。以兩支各 10、30 分鐘原片測斷線續傳，網路恢復後已確認分片重傳 0 片，每個檔案只生成一個分析工作。記錄型號／OS，狀態依證據登錄。 |

### P1 · 重構與復盤整合

P1.1 移動 API 與 CV 邊界並引入相容門面，接著 P1.2 統一媒體時鐘、來源及座標，最後 P1.3 串場次、單球、雙球比較、Studio 和匯出中心。採同一 UI 與 API 版號試行，先讓既有路由及舊書籤透過相容層工作。風險是 proxy 映射錯幀、歷史資料顯示差異、瀏覽器時鐘漂移及比較狀態遺失。各入口有功能旗標，可切回既有 UI。讀不到舊素材的精準 PTS 時保留瀏覽並關閉精準編修。

| 驗收層 | 完成條件 |
| --- | --- |
| 單元 | 六個模組特徵測試全部通過。搬移 PR 的事件來源、品質旗標、revision 語意、排名、分數與輸出順序在固定 fixture 完全一致。OpenAPI 與 TS 重新生成差異 0，已公開路由破壞式差異 0，或帶核准的版本遷移。 |
| SQLite 整合 | 舊場次／單球／Studio 深連結、cookie 過期後恢復、雙球選擇、切換模式、同一專案再次開啟和回原場次至少各一案例。Studio 編輯及匯出前後，來源球的 R3 事件與分數序列內容一致。 |
| Docker E2E | 瀏覽器測 30/60 fps、VFR、90°／270°、不同長寬、缺錨點、原片不可用至少各一例。實際呈現影格逐幀測 20 個可定址點，精編落在指定原片 frame index。雙球同步 30 秒、每秒取樣，穩定區 P95 PTS 漂移 ≤100 ms。既有 WKWebView 標準保留 24/24 checkpoint、中心線偏移 ≤2 px、時間差 ≤1 個輸出幀，並在相應環境做實測。 |
| 真實實機 | 至少 5 位球友在 iPhone Safari 由場次完成比較、復盤、製作並找到匯出，4/5 無提示完成，已處理完成的場次至提交第一支短片中位操作時間 ≤3 分鐘。另以 iOS Safari 與 macOS WKWebView 各驗證一次原片與代理切換。保持手機常用按鈕至少 44 CSS px 並可直向操作。 |

### P2 · 半自動追蹤與高速素材

P2.1 先交付 provenance／拒絕規則與手動流程，P2.2 加三幀輔助及驗收收集，P2.3 加 iPhone 高速原片診斷與 Gate 3 研究。半自動按素材條件與使用者旗標開啟。現有手動點及示意配方保留相容讀取，標籤以來源補齊。回滾關閉候選生成及高速分析，保留已接受的 revision 與匯出快照，由手動流程選取可讀的作品。模型資料或效能不達門檻則延後該素材層級，維持手動方案。

| 驗收層 | 完成條件 |
| --- | --- |
| 單元 | 合成遮擋、出畫、亮點混淆、低紋理、錯誤 PTS、變速與旋轉一律產生預期降級。人工採納後來源欄位完整保留。禁止的物理指標在 API 回應、報告、畫面與匯出測試 fixture 出現 0 次。 |
| SQLite 整合 | 兩客戶端編修同一版，單一成功且另一方收到明確衝突。撤銷重做與下載各 10 次，點位與所屬 revision 全數匹配。現有手動模式與零點位、原片不存在情境可安全降級。 |
| Docker E2E | 分別匯出觀測、人工與示意模式，MP4 視覺標籤與 sidecar 同源。至少覆蓋 1/2/3/5/10 球、原比例／16:9／9:16、30/60 fps、有聲及靜音的既有 24 組矩陣。含高速 HEVC fixture 的測試只證明解碼與時間映射。聲軌存在、容器同步及人耳知覺同步分開登錄。 |
| 真實實機與盲測 | 半自動試行需至少 20 段保留桿頭片，與手動相比中位完成時間減少 ≥30%，採納段 P90 位置誤差 ≤8 px，GT 可見覆蓋率 ≥60%，不可見影格的錯畫率 ≤1%。各幀率分層完整公布。高速路徑需 120、240 fps 各 5 支原始素材，另測至少 2 支已重編碼的慢動作輸出是否正確降級。 |

自動 Gate 的開啟條件獨立於 P2 手動／輔助。對要公開的目標與幀率層，建議至少各 30 個盲測正例、20 個負例，真實可見點覆蓋 ≥80%、P90 ≤8 px、不可見點錯畫率 ≤1%，且每個負例都不得輸出「已觀測到完整軌跡」的結果。Gate 2 另需合法權重或經驗證的替代方案。Gate 3 另需拍攝條件可辨識及高速雙標註。樣本不足或指標沒過的層維持 `BLOCKED`、`NOT_VALIDATED` 或實測 `FAIL`。長片獨立自動偵測另以 Precision ≥95%、Recall ≥90% 和各事件誤差分布報告，不與短片關卡合併。

**交接起點。** 第一支工程 PR 建立兩帳號授權矩陣，修示範串流與 Golden Set 授權並補 production 設定檢查。第二支 PR 啟用可撤銷的媒體授權並切換前端來源。第三支 PR 用 Postgres／MinIO 驗證重掃保全、固定匯出版本及重啟復原。開始拆 R3／R4 工作區前，以現有 Mac 手動 Beta 路徑和真實素材鎖定回歸基線。Zeabur 實際部署與獨立 Mac 發行各自留待對應環境驗證。
