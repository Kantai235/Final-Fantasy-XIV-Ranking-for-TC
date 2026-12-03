# Cloudflare 排行榜排程器

`workers/rankings-scheduler/` 只負責查詢 GitHub Actions 狀態及送出 `workflow_dispatch`。FFLogs 抓取、checkpoint、資料守恆檢查與 Data／Users／Pages 發布仍留在原本的 GitHub Actions，不將來源資料或 FFLogs 憑證交給 Worker。

程式預設 `ENABLED=false`，需要完成下列啟用流程才會自動觸發。程式碼存在或 dry-run 成功都不代表線上排程已啟用。

## 觸發規則

1. Cloudflare 使用 `*/5 * * * *`，每 5 分鐘執行一次檢查。
2. 查詢目標 workflow 的最近紀錄，以及整個主 repo 的 `in_progress`、`queued`、`waiting`、`pending`、`requested`。任一任務尚未完成就略過，包括人工更新、其他分支與緊急部署；不能只看最新幾筆或忽略較舊的排隊任務。
3. 全部確認空閒，且最近一輪排行榜 run 建立時間距今至少 30 分鐘，才對 `main` 送出一次 dispatch。工作若執行超過 30 分鐘，完成後的下一次檢查即可考慮啟動；不累積漏掉的每個時段。
4. POST 前再次檢查最近 run，降低人工觸發或 push 與排程同時到達的機率。此預檢不是原子鎖；兩個正式 workflow 仍共用 `rankings-production`、`cancel-in-progress: false`，確保競爭時不會同時寫入正式資料或中斷前一輪。
5. GitHub 原生 `schedule` 已從新版 workflow 移除，避免它在 Worker 判定忙碌時仍自行建立 pending run。`push main` 與人工 dispatch 保留，人工操作仍可能進入 GitHub 的等待佇列。

30 分鐘是空閒時的觸發目標，不是每 30 分鐘完成更新的承諾。使用者已指定忙碌時不建立新任務，因此超過一小時的正常更新不會被新排程取代。

## 設定與憑證

一般設定在 `workers/rankings-scheduler/wrangler.jsonc`，秘密只存在 Cloudflare Worker secret：

`compatibility_date` 目前固定為 `2026-12-03`。首次部署時台灣已是 2026-12-04，但 Cloudflare 的 UTC 日期仍為 12/03，因此平台拒絕 `2026-12-04`；調整時不能直接以本機日期填入平台尚未接受的未來日期。此欄位控制執行環境相容行為，不改變 Cron 的 UTC 時區，也不需要每天更新。

GitHub 請求使用 `redirect: "manual"`，收到 3xx 時由既有非成功回應處理停止，不跟隨 `Location`，避免將憑證轉送。此相容性日期尚未預設支援 `redirect: "error"`，直接使用會在送出請求前失敗；不能只以 Node.js mock 測試推定 Workers 執行環境也支援。[Workers Request 相容性說明](https://developers.cloudflare.com/workers/runtime-apis/request/)

| 名稱 | 預設值／用途 |
| --- | --- |
| `GITHUB_REPOSITORY` | `Kantai235/Final-Fantasy-XIV-Ranking-for-TC` |
| `GITHUB_WORKFLOW` | `update_rankings.yml` |
| `GITHUB_REF` | `main`；正式更新及緊急部署的 job 均只允許此分支。 |
| `TARGET_INTERVAL_MINUTES` | `30`；調整時也須同步公開狀態與使用者說明。 |
| `ENABLED` | `false`；啟用時以部署參數明確覆寫為 `true`。 |
| `GITHUB_ACTIONS_TOKEN` | 專用 fine-grained PAT，只選此 repo 並授予 Actions read/write。不要重用 Data repo 發布用的 `GIT_PAT`。 |

Worker 使用 `scheduler_source=cloudflare` 及 `scheduler_tick=<UTC ISO 時間>` 呼叫 workflow。run-name 為 `更新排行榜資料・Cloudflare・<UTC ISO 時間>`，用於 POST 回應遺失後確認是否已建立 run；人工觸發保持 `scheduler_source=manual`，tick 可留空。

`workers_dev=false`、`preview_urls=false`，程式也沒有 HTTP `fetch` handler。這支 Worker 不綁主站網域或路由，訪客瀏覽排行榜不會呼叫排程器。不需 KV、D1、R2 或 Durable Objects。

## 本機驗證

Worker 是獨立 npm 子專案，使用 Node.js 22.12+；建議與 GitHub Actions 一樣使用 Node.js 24。主站的 `package-lock.json` 不包含 Worker 工具鏈。

```bash
npm --prefix workers/rankings-scheduler ci
npm --prefix workers/rankings-scheduler run types
npm --prefix workers/rankings-scheduler run check
npm --prefix workers/rankings-scheduler run deploy:dry-run
npm run test:report-status
```

`check` 執行 TypeScript 與模擬 GitHub 回應的測試；`deploy:dry-run` 只打包，不上傳 Worker。公開狀態測試在系統暫存目錄建立小型 fixture，不讀寫正式 `data/` 或 `public/data/`。以上指令不會觸發正式 workflow，也不需要啟動開發伺服器。

只檢查公開排程契約及 FAQ 提示時，可單獨執行 `npm run test:scheduler-status`。

## 首次啟用順序

1. 完成本機驗證並備妥限定 repo 的 GitHub PAT。登入 Cloudflare 後確認正確帳號及 Workers Free 的剩餘額度；既有 CDN token 不代表有 Workers 部署權限。
2. 若 Worker 尚未建立，在子專案內先準備被 Git 排除的秘密檔，再部署停用版本。Wrangler 會檢查 `secrets.required`；全新的 Worker 尚不能先用 `secret put` 設值，因此首次部署須以 `--secrets-file` 同時提供 secret。不要把 token 放入命令列、版控、日誌或對話。

   ```bash
   cd workers/rankings-scheduler
   npx wrangler login
   npx wrangler whoami
   cp .dev.vars.example .dev.vars
   ```

   用編輯器將專用 PAT 填入 `.dev.vars` 後執行：

   ```bash
   npm run deploy -- --secrets-file .dev.vars
   ```

   成功後可移除本機 `.dev.vars`；值已存在 Cloudflare secret。日後輪替使用 `npx wrangler secret put GITHUB_ACTIONS_TOKEN` 的隱藏輸入提示。範本中的空字串不是可用憑證，不可直接以範本啟用。

   若已建立停用的 `ffxiv-rankings-scheduler`，可跳過上述首次建立步驟，直接到 Cloudflare Dashboard 的 **Workers & Pages → ffxiv-rankings-scheduler → Settings → Variables and Secrets → Add**，選擇 **Secret**，名稱填入 `GITHUB_ACTIONS_TOKEN`、值填入專用 PAT，再按 **Deploy**。確認 `ENABLED` 仍為 `false`，接著依第 3、4 步檢查 repo 狀態並啟用；新增 secret 本身不代表排程已啟用。[官方 Dashboard 設定流程](https://developers.cloudflare.com/workers/configuration/secrets/#via-the-dashboard)

3. 確認 repo 沒有執行中或卡住的排隊任務後，才發布新的 GitHub workflow 與配套程式碼。切換共用 concurrency group 時，舊版正在執行的 run 仍使用舊群組；不要在它尚未完成時推送切換，以免新舊群組同時發布。**不要先移除線上的原生 cron，卻尚未準備好 Worker 與 secret。**

   若希望切換後第一輪由 Cloudflare 觸發，可在確認空閒後暫時停用 `update_rankings.yml`，讀回 `state=disabled_manually` 並再次檢查整個 repo 的未完成任務，再推送主分支。核對遠端 commit 後立即重新啟用，確認 `state=active` 才進入第 4 步。推送失敗也必須重新啟用 workflow，不能讓原有自動更新永久停擺。停用期間不能假設已排入的事件會被清除；若出現其他正常任務，應等待完成，不能為了驗證取消它。[GitHub 停用與啟用說明](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows)
4. 主分支已包含新的 inputs、run-name 與互斥設定後，啟用 Worker：

   ```bash
   npm run deploy -- --var ENABLED:true
   ```

5. Cron 設定在 Cloudflare 傳播可能需要最多 15 分鐘。查看 Workers Logs，確認每 5 分鐘有結果；若目前有任務，預期是 `active_run`。空閒且達時間條件後，再核對 GitHub 上相同 tick 的 Cloudflare run。不得為了驗證而取消正常執行中的工作。
6. 核對 Workers 的真實 CPU 指標，再觀察排隊與成功發布情況。Mock 測試及打包大小不能證明實際 CPU 已低於免費上限，也不能證明整輪資料已發布。

設定檔刻意保持停用預設，因此往後正式更新 Worker 時同樣須帶 `--var ENABLED:true`；一般 `npm run deploy` 會回到停用狀態。若要暫停排程，執行 `npm run deploy -- --var ENABLED:false`，已建立的 GitHub run 不會因此取消，仍可使用 GitHub 人工更新。

## 失敗、重試與日誌

- GET 遇到暫時性連線錯誤或 5xx 最多重試一次；限流的短等待會遵守回應標頭，長等待停止本輪，交由後續定時檢查重新判斷。401、一般 403、404、不可信 JSON 或超大回應均不 dispatch。
- POST 每輪最多送一次。逾時或 5xx 不能證明 GitHub 未收件，因此改查相同 tick；無法確認時記錄 `dispatch_unconfirmed`，不在同輪盲目重送。
- 每次 API 有逾時，回應大小有上限，整輪有時間預算；過舊的 tick 不追補。這些界線避免長時間等待使相鄰檢查重疊。
- `disabled`：尚未啟用；`idle_recent`：最近已啟動；`active_run`：有任務尚未完成；`dispatched`：已收到成功回應或找到相同 tick；`dispatch_unconfirmed`：送出結果待確認；`api_error`：權限、設定或 API 回應有誤。
- `run_overdue` 與長時間 `active_run` 以警示層級記錄。長時間執行可能是正常抓取，不會自動取消；目前只提供 Workers Logs，不會自行寄信或傳送外部訊息。
- 日誌不記錄 token、原始 API body 或 request headers，只記錄固定事件代碼、run ID、時間及安全的 HTTP 狀態。

若舊任務一直是 `queued`，即使沒有 job 仍會阻擋新觸發，不能以日期門檻偷偷略過。先查明狀態；正常取消失敗可嘗試 GitHub 官方 force-cancel。兩者都拒絕時，須確認 job／artifact 並經維護者同意後才刪除空的執行紀錄；不可批次取消其他任務。

## 額度與費用

每 5 分鐘一次約為每日 288 次 Worker invocation，31 天約 8,928 次。依 2026-12-04 查核的官方資料，Workers Free 為每帳號每日 100,000 次、每次 10 ms CPU、每次最多 50 個對外 subrequest、每帳號 5 條 Cron。網路等待不計入 CPU，JSON 解析則會計入；使用 Free 內建上限，不宣告只適用付費方案的自訂 `limits.cpu_ms`。[Workers 限制](https://developers.cloudflare.com/workers/platform/limits/)、[Wrangler limits](https://developers.cloudflare.com/workers/wrangler/configuration/#limits)

一般空閒檢查最多 6 個 GET；到期觸發通常為 8 個 GET 加 1 個 POST，POST 結果不明時再多一次 GET。有限 GET 重試也計入子請求，但不另外增加 Worker invocation 計費；每日執行次數約占免費額度 0.288%。帳號其他 Workers 仍共用額度。符合免費限制時預估新增費用為 US$0，不需為此預先升級。[Workers 價格](https://developers.cloudflare.com/workers/platform/pricing/)

Workers Logs 自 2026-12-01 改用 Observability 額度，Free 為帳號共用每日 0.5 GB 寫入、保存 7 天；排程只保留簡短結果。超限停止收新日誌，不代表 workflow 沒有執行。[Observability 價格](https://developers.cloudflare.com/observability/pricing/)
