# FFLogs Report 狀態查詢 Apps Script

這個 Apps Script Web App 是排行榜前端以外的受保護小後端：

- 使用 FFLogs OAuth Client Credentials 向 FFLogs GraphQL API 查詢單一 report。
- 回答「目前 FFLogs API 是否可讀取這份 report」。
- 當 report 已 Public 且可讀時，可把 report code 寫入 Google Sheet 待收錄名單；若本站已收錄的 report 明確變為不可公開，也可寫入公開狀態重新排查。
- 不判斷是否應收錄排行榜，因為收錄仍必須由 `scripts/fetch_fflogs.py` 檢查繁中服玩家、支援副本、通關 fight 與 FFLogs 匯出完整度。

## 建立 Apps Script 專案

1. 開啟 [Google Apps Script](https://script.google.com/)。
2. 建立新專案，命名為 `FFXIV TC FFLogs Report Status`。
3. 將本目錄的 `Code.gs` 貼到 Apps Script 編輯器中的 `Code.gs`。
4. 在左側「專案設定」勾選「在編輯器中顯示 appsscript.json 資訊清單檔」。
5. 將本目錄的 `appsscript.json` 貼到 Apps Script 的 `appsscript.json`。

## 設定 FFLogs 憑證

在 Apps Script 編輯器中新增一個一次性設定函式，填入 FFLogs OAuth client id 與 secret 後執行一次：

```javascript
function setupSecretsOnce() {
  PropertiesService.getScriptProperties().setProperties({
    FFLOGS_CLIENT_ID: "填入 FFLogs client id",
    FFLOGS_CLIENT_SECRET: "填入 FFLogs client secret",
    FFLOGS_QUEUE_SPREADSHEET_ID: "填入 Google Sheet ID",
    FFLOGS_QUEUE_SHEET_NAME: "pending",
  });
}
```

執行完成後，立刻刪除 `setupSecretsOnce()` 函式，避免憑證留在程式碼中。這些值會存在 Apps Script 的 Script Properties，不會被 Web App 回傳給使用者。

`FFLOGS_QUEUE_SPREADSHEET_ID` 是 Google Sheet 網址中 `/d/` 和 `/edit` 之間的 ID。`FFLOGS_QUEUE_SHEET_NAME` 可省略，預設是 `pending`。

## 建立待收錄 Google Sheet

建立一份 Google Sheet，並把 Apps Script 執行者帳號設為可編輯。Apps Script 第一次寫入時會建立 `pending` 工作表欄位；之後每次寫入都會校正 A:N 的標題順序，但不改寫歷史資料列，避免手動誤改標題後把 `request_count` 寫入 `last_message`：

| 欄位 | 用途 |
| --- | --- |
| `submitted_at_iso` | 第一次送出的時間。 |
| `updated_at_iso` | 最近一次送出或要求重查的時間。 |
| `report_code` | FFLogs report code，workflow 會讀這欄。 |
| `report_url` | FFLogs report URL。 |
| `requested_action` | `queue_missing`、`retry_existing`，或僅限已收錄且不可公開 report 的 `review_existing_visibility`。 |
| `site_status` | 前端當下判斷的站內狀態，例如 `missing`、`found`、`fight_missing`。 |
| `fight_text` | 使用者網址指定的 fight。 |
| `fflogs_access` / `visibility` / `archive_accessible` | Apps Script 送出時重新確認的 FFLogs 狀態。 |
| `status` | workflow 會讀取 `queued`、`pending` 或 `retry`；收尾後依結果標記為 `done`、`hidden`、`review_required_data_integrity`、`not_eligible_no_clear` 或 `not_eligible_no_traditional_chinese_players`。 |
| `request_count` | 同一 report 重複送出的次數。 |
| `last_message` | 給站務看的最近處理摘要。 |
| `source` | 來源，目前主站使用 `faq`。 |

若不想讓某筆繼續被 workflow 讀取，可手動把 `status` 改成 `done`、`ignored` 或其它非 `queued/pending/retry` 的值。正式 workflow 也會在收尾時把已收錄、已 hidden、等待完整性複核、無通關或無繁中服玩家的列改為對應終止狀態，不會刪除列。

## 部署 Web App

1. 點選「部署」>「新增部署作業」。
2. 類型選「網頁應用程式」。
3. `執行身分` 選「我」。
4. `誰可以存取` 選「所有人」。
5. 部署後複製 `/exec` 結尾的 Web App URL。

`/dev` URL 只適合站務測試，正式前端應使用 `/exec` URL。

更新 `Code.gs` 後，必須在 Apps Script 選擇「部署」>「管理部署作業」>「編輯」，建立新版本並重新部署既有 Web App；否則正式 `/exec` 仍會執行舊版邏輯。

## 手動測試

瀏覽器直接開啟：

```text
https://script.google.com/macros/s/你的部署ID/exec?report=FFLOGS_REPORT_CODE
```

若要用命令列測試，Apps Script Content Service 會轉址到 `script.googleusercontent.com`，所以 `curl` 需要加 `-L`：

```bash
curl -L "https://script.google.com/macros/s/你的部署ID/exec?report=FFLOGS_REPORT_CODE"
```

成功時會回傳類似：

```json
{
  "ok": true,
  "script_version": "fflogs-report-status-v4",
  "report_code": "FFLOGS_REPORT_CODE",
  "fflogs_access": "accessible",
  "visibility": "public",
  "archive_accessible": true,
  "message": "FFLogs API 目前可讀取這份 report。是否收錄仍需等待排行榜資料管線確認繁中服玩家、支援副本與通關 fight。"
}
```

## 前端 JSON 查詢

主站以匿名 `fetch` 讀取 JSON，`credentials: "omit"` 不傳送 Google 登入 Cookie；`redirect: "follow"` 會跟隨 Content Service 到 `script.googleusercontent.com` 的轉址。部署仍須允許「所有人」存取，且以擁有者身分執行，不依賴訪客的 Google 登入狀態。

```javascript
const response = await fetch("https://script.google.com/macros/s/你的部署ID/exec?report=FFLOGS_REPORT_CODE", {
  credentials: "omit",
  redirect: "follow",
  headers: { Accept: "application/json" },
});
const result = await response.json();
```

主站實作集中在 `src/utils/reportStatus.js`，以 45 秒作為單次操作的總時間預算，涵蓋轉址、本文下載與重試；查詢遇到連線失敗或 HTTP 500／502／503／504 時，等待 1 秒後最多重試一次。轉址目的地 `script.googleusercontent.com` 曾出現約 32 秒後回傳 404、下一次恢復的情況，因此該主機的 404 也可重試一次，且每次附上不同查詢參數以重新取得轉址；`/exec` 本身的 404、HTTP 429 與後端已回傳的錯誤不自動重試。收到 HTML、損壞的 JSON 或不相符的 report code 時立即回報回應異常，不再等到逾時。

`action=enqueue` 可能已寫入 Sheet，因此不自動重試。連線失敗或逾時只代表尚未確認送達，不能宣稱申請未寫入；前端會提示不要連續送出。更換 report、清除或離開常見問題頁時會取消瀏覽器請求並隔離舊回應，但取消不能撤回已送達的申請。

既有 v4 Web App 已支援 JSON，本次前端傳輸修正只需重新建置及部署主站，不必更新 Apps Script。`npm run test:report-status` 使用模擬回應驗證上述行為，不讀取正式玩家資料，也不寫入 Sheet。

官方背景：[Content Service 轉址](https://developers.google.com/apps-script/guides/content#redirects)、[Apps Script 多帳號登入限制](https://developers.google.com/apps-script/guides/support/troubleshooting#issues_with_multiple_google_accounts)。這些限制是改用匿名請求的設計依據，不代表每次逾時都能歸因於 Google 登入狀態。

## 舊版 JSONP 相容測試

後端仍保留 JSONP，供舊版前端相容；新前端不再建立全域回呼或載入遠端 script。

```html
<script>
  window.handleFflogsStatus = (payload) => {
    console.log(payload);
  };
</script>
<script src="https://script.google.com/macros/s/你的部署ID/exec?report=FFLOGS_REPORT_CODE&callback=handleFflogsStatus"></script>
```

公開查詢與送單共用同一 Web App。若前端索引已顯示 report 收錄、但 FFLogs 明確不可公開，前端也可用 `request_type=review_existing_visibility` 送出公開狀態重新排查；Apps Script 不直接隱藏資料，只把 report code 交給 workflow 後續確認。回傳內容不能包含 FFLogs OAuth token、client secret、Apps Script 設定值或站務用內部狀態。

## 串接主站常見問題頁

主站常見問題頁的 FFLogs 檢查工具會讀取 `VITE_FFLOGS_REPORT_STATUS_WEB_APP_URL`，以匿名 JSON 請求呼叫這個 `/exec` URL。若沒有另外設定，前端會使用目前版控內的預設 Apps Script URL。

```env
VITE_FFLOGS_REPORT_STATUS_WEB_APP_URL=https://script.google.com/macros/s/你的部署ID/exec
```

這個 URL 是公開 endpoint，不是 FFLogs OAuth secret；一般狀態查詢不寫入資料，只有 `action=enqueue` 且通過 Public／可讀或既有紀錄可見度複核條件時，才會更新待處理 Sheet。若之後在 Apps Script 重新建立部署、換了部署 ID，更新此環境變數後重新建置前端即可。

## 回傳狀態

| 欄位 | 說明 |
| --- | --- |
| `fflogs_access=accessible` | FFLogs API 目前可讀取 report。 |
| `fflogs_access=private_or_deleted` | FFLogs API 無法讀取 report；常見原因是 Private、已刪除、不存在或沒有權限。 |
| `fflogs_access=archived_inaccessible` | FFLogs 找到 report，但封存狀態不可存取。 |
| `error_code=rate_limited` | FFLogs OAuth 或 GraphQL API 回傳 429。 |
| `error_code=temporary_error` | FFLogs 或 Apps Script 暫時性錯誤。 |
| `error_code=server_config_error` | Apps Script 憑證未設定或 FFLogs OAuth 設定錯誤。 |
| `error_code=queue_write_error` | Google Sheet 寫入失敗；檢查 `FFLOGS_QUEUE_SPREADSHEET_ID`、Apps Script 是否已重新授權 Sheets 權限，以及 Web App 是否以 `Execute as: Me` 部署。 |
| `error_code=invalid_report_code` | 使用者輸入的 report code 或網址格式不合法。 |

`accessible` 只代表 FFLogs API 可讀，不代表已收錄排行榜。排行榜資料仍會等 GitHub Actions 執行 `fetch_fflogs.py` 時處理。

## Workflow 讀取待收錄名單

GitHub Actions 使用 `scripts/read_fflogs_refresh_queue.mjs` 讀取 `pending` 工作表的 `queued`／`pending`／`retry` 列，依 `requested_action` 分成兩條路徑：

- `review_existing_visibility` 寫入 `FFLOGS_VISIBILITY_REVIEW_REPORT_CODES`，由 Python 在一般掃描前做輕量可見度查詢，再執行例行巡檢；不再混入完整重抓名單。
- `queue_missing`、`retry_existing` 與人工額外指定的代碼寫入 `FFLOGS_RETRY_REPORT_CODES`，維持完整重抓 report。兩類的聯集去重後共用名額，預設 50；同代碼同時有兩種明確要求時，保留兩種動作但只占一份名額。

指定的可見度重查成功後，Python 會在 `data/state.json.report_visibility_checks[code]` 保存 `status=public|hidden`、`checked_at` 毫秒時間與 `checked_at_iso`，時間採該次查詢開始時刻。只有 Public 且可讀才算 `public`；Private、Unlisted、明確不存在、無權限或封存不可存取才算 `hidden`。暫時性、未知可見度及其他未知錯誤不更新成功時間。Public 查詢不自動清除既有隱藏；若公開索引仍未命中，申請維持待處理並交由站務確認。Apps Script 查詢結果與 Sheet 參數本身不能直接隱藏網站資料。

workflow 重建索引後再結案。`review_existing_visibility` 必須同時具備本次送單後的成功結果及相符索引：`hidden` 加 hidden 索引才標為 `hidden`；`public` 加純公開索引才標為 `done`。只命中舊公開索引、來源分片或 no-clear／無繁中服玩家 checkpoint 時，這類申請維持待處理。`retry_existing` 則需要新的 `saved` checkpoint，才能依公開來源標為 `done`，或因歷史完整性判定標為 `review_required_data_integrity`。`queue_missing` 保留由公開索引、`source_reports` 與公開 report 分片確認收錄的既有語意。

未命中公開或完整性來源的一般新收錄／完整重抓，若有本次送單後的無通關或無繁中服玩家 checkpoint，仍可標為 `not_eligible_no_clear` 或 `not_eligible_no_traditional_chinese_players`。`retry_existing` 已有來源卻沒有新 `saved` 時維持待處理，避免先掃到的其他副本用新 no-clear 提前結案。送單時間優先使用 `updated_at_iso`，缺值才退回 `submitted_at_iso`；公開狀態重查與完整重抓缺少可解析時間時不結案。在 workflow 執行途中再次送單，必須等到更晚的新處理結果，不能用較早完成的成功紀錄或舊索引提前關閉。資料管線的近期 no-clear 重試規則不受影響。

`npm run test:fflogs-refresh-queue` 以純測試資料驗證名單分類、共用上限、送單後查詢證據與結案結果，不讀寫正式 Sheet。需要設定：

- Repository Variable `FFLOGS_REFRESH_QUEUE_SPREADSHEET_ID`
- Repository Variable `FFLOGS_REFRESH_QUEUE_SHEET_NAME`，預設 `pending`
- Repository Variable `FFLOGS_REFRESH_QUEUE_MAX_CODES`，預設 `50`，為兩類代碼聯集去重後的共同上限
- Repository Variable `FFLOGS_REFRESH_QUEUE_COMPLETE_MAX_ROWS`，預設 `500`
- Repository Variable `FFLOGS_REFRESH_QUEUE_COMPLETE_INCLUDE_HIDDEN`，預設 `false`；不影響公開狀態重查必須核對純公開索引的條件
- Repository Secret `GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON`，或 `GOOGLE_SHEETS_CLIENT_EMAIL` + `GOOGLE_SHEETS_PRIVATE_KEY`

Service account 必須被分享為該 Google Sheet 的編輯者，因為 workflow 需要回寫已收錄或不符合收錄條件的終止狀態。前端不會接觸 service account 或 Sheet API 憑證。
