import { appendFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  parseServiceAccountJson,
  readEnv,
  readSheetValues,
  requestAccessToken,
  SHEETS_READONLY_SCOPE,
} from "./google_sheets_service_account.mjs";

const DEFAULT_SHEET_NAME = "pending";
const DEFAULT_RANGE_COLUMNS = "A:Z";
const DEFAULT_MAX_CODES = 50;
const REPORT_CODE_PATTERN = /^[A-Za-z0-9]{8,32}$/;
const QUEUED_STATUSES = new Set(["queued", "pending", "retry"]);

function splitReportCodes(value) {
  return String(value || "")
    .split(/[,\s]+/)
    .map((code) => code.trim().replace(/^a:/i, ""))
    .filter((code) => REPORT_CODE_PATTERN.test(code));
}

function normalizeHeader(value) {
  return String(value || "").trim().toLowerCase();
}

export function rowsToObjects(values) {
  if (!Array.isArray(values) || values.length < 2) {
    return [];
  }

  const headers = values[0].map(normalizeHeader);
  return values.slice(1).map((row, index) => {
    const item = { _row_number: index + 2 };
    headers.forEach((header, columnIndex) => {
      if (header) {
        item[header] = row[columnIndex] ?? "";
      }
    });
    return item;
  });
}

export function selectQueuedReportRequests(rows, maxCodes = DEFAULT_MAX_CODES, extraCodes = []) {
  const limit = Math.max(1, Number.parseInt(String(maxCodes), 10) || DEFAULT_MAX_CODES);
  const selected = new Map();
  function addRequest(value, visibilityReview) {
    const reportCode = String(value || "").trim().replace(/^a:/i, "");
    if (!REPORT_CODE_PATTERN.test(reportCode) || (!selected.has(reportCode) && selected.size >= limit)) {
      return;
    }
    const request = selected.get(reportCode) || { retry: false, visibilityReview: false };
    request[visibilityReview ? "visibilityReview" : "retry"] = true;
    selected.set(reportCode, request);
  }

  // 人工指定代碼維持完整重抓的優先序。兩種動作共用去重後的代碼額度，避免同一份
  // report 的重複申請吃掉整輪名額；若同時明確要求完整重抓與可見度確認，兩者都保留。
  for (const reportCode of extraCodes) {
    addRequest(reportCode, false);
  }
  for (const row of rows) {
    const status = normalizeHeader(row.status || "queued");
    if (!QUEUED_STATUSES.has(status)) {
      continue;
    }
    const action = normalizeHeader(row.requested_action || row.request_type);
    addRequest(row.report_code, action === "review_existing_visibility");
  }
  return {
    codes: Array.from(selected.keys()),
    retryReportCodes: Array.from(selected).filter(([, request]) => request.retry).map(([code]) => code),
    visibilityReviewReportCodes: Array.from(selected).filter(([, request]) => request.visibilityReview).map(([code]) => code),
  };
}

function writeGithubValue(filePath, name, value) {
  if (!filePath) {
    return;
  }
  appendFileSync(filePath, `${name}=${value}\n`, "utf8");
}

function writeStepSummary({ codes, retryReportCodes, visibilityReviewReportCodes, rowsRead, spreadsheetId, sheetName, skippedReason }) {
  const summaryPath = process.env.GITHUB_STEP_SUMMARY;
  if (!summaryPath) {
    return;
  }

  const lines = [
    "### FFLogs 待收錄名單",
    "",
    skippedReason
      ? `- 狀態：${skippedReason}`
      : `- 來源：Google Sheet \`${spreadsheetId}\` / \`${sheetName}\``,
    `- 讀取列數：${rowsRead}`,
    `- 本輪唯一 report code：${codes.length}`,
    `- 本輪完整重抓：${retryReportCodes.length}`,
    `- 本輪優先公開狀態重查：${visibilityReviewReportCodes.length}`,
  ];
  if (codes.length > 0) {
    lines.push(`- Report codes：${codes.slice(0, 20).join(", ")}${codes.length > 20 ? " ..." : ""}`);
  }
  appendFileSync(summaryPath, `${lines.join("\n")}\n`, "utf8");
}

async function main() {
  const spreadsheetId = readEnv("FFLOGS_REFRESH_QUEUE_SPREADSHEET_ID") || readEnv("FFLOGS_REFRESH_QUEUE_SPREADSHEET_ID_SECRET");
  const sheetName = readEnv("FFLOGS_REFRESH_QUEUE_SHEET_NAME", DEFAULT_SHEET_NAME);
  const columns = readEnv("FFLOGS_REFRESH_QUEUE_RANGE_COLUMNS", DEFAULT_RANGE_COLUMNS);
  const maxCodes = Math.max(1, Number.parseInt(readEnv("FFLOGS_REFRESH_QUEUE_MAX_CODES", String(DEFAULT_MAX_CODES)), 10) || DEFAULT_MAX_CODES);
  const extraCodes = splitReportCodes(readEnv("FFLOGS_REFRESH_QUEUE_EXTRA_REPORT_CODES"));
  const serviceAccount = parseServiceAccountJson();

  let rowsRead = 0;
  let queuedRows = [];
  let skippedReason = "";

  if (!spreadsheetId) {
    skippedReason = "未設定 FFLOGS_REFRESH_QUEUE_SPREADSHEET_ID，略過 Google Sheet 待收錄名單。";
  } else if (!serviceAccount.clientEmail || !serviceAccount.privateKey) {
    skippedReason = "未設定 Google Sheets service account，略過 Google Sheet 待收錄名單。";
  } else {
    const accessToken = await requestAccessToken(serviceAccount, SHEETS_READONLY_SCOPE);
    const values = await readSheetValues({ spreadsheetId, sheetName, columns, accessToken });
    const rows = rowsToObjects(values);
    rowsRead = rows.length;
    queuedRows = rows;
  }

  const requests = selectQueuedReportRequests(queuedRows, maxCodes, extraCodes);
  const { codes, retryReportCodes, visibilityReviewReportCodes } = requests;
  const joinedCodes = codes.join(",");
  writeGithubValue(process.env.GITHUB_ENV, "FFLOGS_RETRY_REPORT_CODES", retryReportCodes.join(","));
  writeGithubValue(process.env.GITHUB_ENV, "FFLOGS_VISIBILITY_REVIEW_REPORT_CODES", visibilityReviewReportCodes.join(","));
  writeGithubValue(process.env.GITHUB_OUTPUT, "report_codes", joinedCodes);
  writeGithubValue(process.env.GITHUB_OUTPUT, "report_count", String(codes.length));
  writeGithubValue(process.env.GITHUB_OUTPUT, "retry_report_codes", retryReportCodes.join(","));
  writeGithubValue(process.env.GITHUB_OUTPUT, "visibility_review_report_codes", visibilityReviewReportCodes.join(","));
  writeStepSummary({ ...requests, rowsRead, spreadsheetId, sheetName, skippedReason });

  if (skippedReason) {
    console.log(skippedReason);
  }
  console.log(`本輪 FFLogs 待收錄 report code：${codes.length > 0 ? joinedCodes : "無"}`);
  console.log(`完整重抓 ${retryReportCodes.length} 份；優先確認公開狀態 ${visibilityReviewReportCodes.length} 份。`);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((error) => {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  });
}
