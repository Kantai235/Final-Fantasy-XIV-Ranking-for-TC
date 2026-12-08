import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import {
  buildHeaderRepairRanges,
  buildHiddenReportSet,
  buildIndexedReportSet,
  buildMalformedMessageRepairRanges,
  buildReportStatusesByCode,
  buildReportVisibilityChecksByCode,
  buildUpdateRanges,
  canonicalizeQueueHeaders,
} from "./complete_fflogs_refresh_queue.mjs";
import { rowsToObjects as readQueueRows, selectQueuedReportRequests } from "./read_fflogs_refresh_queue.mjs";

const TEMP_PREFIX = "fflogs-refresh-queue-";
const SHEET_NAME = "pending";
const NOW_ISO = "2026-07-16T10:00:00.000Z";
const REQUESTED_AT_ISO = "2026-07-16T09:00:00.000Z";
const FRESH_PROCESSED_AT = Date.parse("2026-07-16T09:30:00.000Z");
const STALE_PROCESSED_AT = Date.parse("2026-07-16T08:30:00.000Z");

async function writeJson(filePath, value) {
  await mkdir(path.dirname(filePath), { recursive: true });
  await writeFile(filePath, `${JSON.stringify(value)}\n`, "utf8");
}

function updateValue(updates, cell) {
  const update = updates.find((item) => item.range === `'${SHEET_NAME}'!${cell}`);
  return update?.values?.[0]?.[0];
}

function testQueueSelection() {
  const rows = readQueueRows([
    ["report_code", "status", "requested_action"],
    ["Visibility123", "queued", "review_existing_visibility"],
    ["Visibility123", "retry", "review_existing_visibility"],
    ["NewReport123", "pending", "queue_missing"],
    ["FullRetry123", "retry", "retry_existing"],
    ["Finished123", "done", "review_existing_visibility"],
    ["HiddenDone123", "hidden", "review_existing_visibility"],
    ["bad/code", "queued", "queue_missing"],
    ["a:LaterReview123", "queued", " REVIEW_EXISTING_VISIBILITY "],
  ]);
  const selected = selectQueuedReportRequests(rows, 4, ["ExtraCode123", "ExtraCode123"]);
  assert.deepEqual(selected.codes, ["ExtraCode123", "Visibility123", "NewReport123", "FullRetry123"]);
  assert.deepEqual(selected.retryReportCodes, ["ExtraCode123", "NewReport123", "FullRetry123"]);
  assert.deepEqual(selected.visibilityReviewReportCodes, ["Visibility123"], "公開狀態重查不得混入一般完整深查名單");

  const allSelected = selectQueuedReportRequests(rows, 50);
  assert.deepEqual(allSelected.visibilityReviewReportCodes, ["Visibility123", "LaterReview123"]);
  assert.deepEqual(allSelected.retryReportCodes, ["NewReport123", "FullRetry123"]);
  assert.deepEqual(selectQueuedReportRequests(rows, 1, ["Visibility123"]), {
    codes: ["Visibility123"],
    retryReportCodes: ["Visibility123"],
    visibilityReviewReportCodes: ["Visibility123"],
  }, "同代碼的人工完整重抓與可見度重查應保留兩種明確要求，但只計一份名額");

  const manyRows = Array.from({ length: 60 }, (_value, index) => ({
    report_code: `ReportCode${String(index).padStart(3, "0")}`,
    status: "queued",
    requested_action: index % 2 ? "review_existing_visibility" : "queue_missing",
  })).flatMap((row) => [row, { ...row }]);
  const limited = selectQueuedReportRequests(manyRows);
  assert.equal(limited.codes.length, 50, "預設上限必須在兩類聯集去重後計算");
  assert.equal(limited.retryReportCodes.length, 25);
  assert.equal(limited.visibilityReviewReportCodes.length, 25);
  assert.equal(limited.codes.at(-1), "ReportCode049", "重複 Sheet 列不得提早耗盡額度");
}

function testImportsHaveNoSideEffects() {
  for (const script of ["read_fflogs_refresh_queue.mjs", "complete_fflogs_refresh_queue.mjs"]) {
    const result = spawnSync(process.execPath, ["--input-type=module", "-e", `await import(${JSON.stringify(new URL(script, import.meta.url).href)});`], {
      encoding: "utf8",
      // 若匯入誤執行 main，這份刻意無效的測試設定會立即失敗，不會連線正式 Sheet。
      env: { ...process.env, GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON: "無效的測試 JSON" },
    });
    assert.equal(result.status, 0, `${script} 匯入不得執行主程式：${result.stderr}`);
    assert.equal(result.stdout, "", `${script} 匯入不應產生工作流程輸出`);
  }
}

function testFreshCompletionEvidence() {
  const fixtures = [
    { code: "ReviewHidden123", result: "hidden", index: "hidden", expected: "hidden" },
    { code: "ReviewPublic123", result: "public", index: "public", expected: "done" },
    { code: "ReviewStaleHidden123", result: "hidden", index: "hidden", stale: true },
    { code: "ReviewStalePublic123", result: "public", index: "public", stale: true },
    { code: "ReviewUnknown123", result: "unknown", index: "public" },
    { code: "ReviewFailed123", result: "failed", index: "public" },
    { code: "ReviewNoResult123", index: "public" },
    { code: "ReviewNoTime123", result: "hidden", index: "hidden", missingCheckTime: true },
    { code: "ReviewNoRequest123", result: "hidden", index: "hidden", missingRequestTime: true },
    { code: "ReviewNotBuilt123", result: "hidden", index: "public" },
    { code: "ReviewSourceOnly123", result: "public", index: "source" },
    { code: "ReviewHiddenSource123", result: "public", index: "hidden" },
    { code: "ReviewNoClear123", checkpoint: "skipped_no_clear" },
    { code: "ReviewNoPlayers123", checkpoint: "skipped_no_traditional_chinese_players" },
    { code: "ReviewIntegrity123", result: "public", index: "integrity" },
    { code: "ReviewLateRequest123", result: "public", index: "public", lateRequest: true },
    { code: "RetryFresh123", action: "retry_existing", checkpoint: "saved", index: "source", expected: "done" },
    { code: "RetryStale123", action: "retry_existing", checkpoint: "saved", index: "public", stale: true },
    { code: "RetryNotRun123", action: "retry_existing", index: "public" },
    { code: "RetryLateRequest123", action: "retry_existing", checkpoint: "saved", index: "public", lateRequest: true },
    { code: "RetryNoPlayers123", action: "retry_existing", checkpoint: "skipped_no_traditional_chinese_players", index: "public", oldSaved: true },
    { code: "RetryNoPlayerSource123", action: "retry_existing", checkpoint: "skipped_no_traditional_chinese_players", expected: "not_eligible_no_traditional_chinese_players" },
    { code: "RetryNoClear123", action: "retry_existing", checkpoint: "skipped_no_clear", expected: "not_eligible_no_clear" },
    { code: "RetryInaccessible123", action: "retry_existing", checkpoint: "skipped_inaccessible", index: "public" },
    { code: "QueueMissingOld123", action: "queue_missing", index: "source", expected: "done" },
  ];
  const state = { report_visibility_checks: {}, encounters: { fixture: { checked_reports: {}, processed_reports: {} } } };
  const rows = [];
  const indexedReportCodes = new Set();
  const hiddenReportCodes = new Set();
  const publicReportCodes = new Set();
  const integrityBlockedReportCodes = new Set();
  for (const [index, fixture] of fixtures.entries()) {
    const checkedAt = fixture.stale ? STALE_PROCESSED_AT : FRESH_PROCESSED_AT;
    rows.push({
      _row_number: index + 2,
      report_code: fixture.code,
      requested_action: fixture.action || "review_existing_visibility",
      submitted_at_iso: fixture.missingRequestTime ? "" : REQUESTED_AT_ISO,
      updated_at_iso: fixture.missingRequestTime ? "" : fixture.lateRequest ? NOW_ISO : REQUESTED_AT_ISO,
    });
    if (fixture.result) {
      state.report_visibility_checks[fixture.code] = {
        status: fixture.result,
        ...(fixture.missingCheckTime ? {} : index % 2
          ? { checked_at_iso: new Date(checkedAt).toISOString() }
          : { checked_at: checkedAt }),
      };
    }
    if (fixture.checkpoint) {
      state.encounters.fixture.checked_reports[fixture.code] = { status: fixture.checkpoint, processed_at: checkedAt };
    }
    if (fixture.oldSaved) {
      state.encounters.fixture.processed_reports[fixture.code] = { status: "saved", processed_at: STALE_PROCESSED_AT };
    }
    if (["source", "public", "hidden"].includes(fixture.index)) {
      // 模擬一般收尾集合納入來源，且 includeHidden=true 時也可能包含 hidden report。
      indexedReportCodes.add(fixture.code);
    }
    if (fixture.index === "public") publicReportCodes.add(fixture.code);
    if (fixture.index === "hidden") hiddenReportCodes.add(fixture.code);
    if (fixture.index === "integrity") integrityBlockedReportCodes.add(fixture.code);
  }
  const updates = buildUpdateRanges({
    headers: ["report_code", "requested_action", "status", "updated_at_iso", "last_message"],
    rows,
    sheetName: SHEET_NAME,
    nowIso: NOW_ISO,
    maxRows: 500,
    indexedReportCodes,
    hiddenReportCodes,
    publicReportCodes,
    integrityBlockedReportCodes,
    statusesByCode: buildReportStatusesByCode(state, rows.map((row) => row.report_code)),
    visibilityChecksByCode: buildReportVisibilityChecksByCode(state),
  });
  for (const [index, fixture] of fixtures.entries()) {
    assert.equal(updateValue(updates, `C${index + 2}`), fixture.expected, `${fixture.code} 必須依本次送單後的證據結案`);
    if (!fixture.expected) {
      assert.equal(updateValue(updates, `D${index + 2}`), undefined, `${fixture.code} 等待重查時不得改寫送單時間`);
    }
  }
  assert.match(updateValue(updates, "E3"), /重新確認 FFLogs 目前公開可讀/);
}

function testExistingRetryAcrossEncounters() {
  const publicCode = "BahamutPublic123";
  const integrityCode = "BahamutIntegrity123";
  const codes = [publicCode, integrityCode];
  const state = {
    encounters: {
      savage_m1s: {
        checked_reports: Object.fromEntries(codes.map((code) => [code, {
          status: "skipped_no_clear", processed_at: FRESH_PROCESSED_AT,
        }])),
      },
      ultimate_bahamut: {
        checked_reports: Object.fromEntries(codes.map((code) => [code, {
          status: "saved", processed_at: STALE_PROCESSED_AT,
        }])),
      },
    },
  };
  const options = {
    headers: ["report_code", "requested_action", "status", "updated_at_iso", "last_message"],
    rows: codes.map((reportCode, index) => ({
      _row_number: index + 2,
      report_code: reportCode,
      requested_action: "retry_existing",
      updated_at_iso: REQUESTED_AT_ISO,
    })),
    sheetName: SHEET_NAME,
    nowIso: NOW_ISO,
    maxRows: 500,
    indexedReportCodes: new Set([publicCode]),
    integrityBlockedReportCodes: new Set([integrityCode]),
  };
  assert.deepEqual(buildUpdateRanges({
    ...options,
    statusesByCode: buildReportStatusesByCode(state, codes),
  }), [], "其他副本的新 no-clear 不得在真正來源副本尚未重抓時結束既有報告重查");

  for (const code of codes) {
    state.encounters.ultimate_bahamut.checked_reports[code].processed_at = FRESH_PROCESSED_AT + 1000;
  }
  const updates = buildUpdateRanges({
    ...options,
    statusesByCode: buildReportStatusesByCode(state, codes),
  });
  assert.equal(updateValue(updates, "C2"), "done", "真正來源副本重新保存後才能確認重抓完成");
  assert.equal(updateValue(updates, "C3"), "review_required_data_integrity", "重新保存後才交付既有完整性複核");
}

async function main() {
  testQueueSelection();
  testImportsHaveNoSideEffects();
  testFreshCompletionEvidence();
  testExistingRetryAcrossEncounters();
  const repositoryRoot = await mkdtemp(path.join(os.tmpdir(), TEMP_PREFIX));
  try {
    const rankingsDir = path.join(repositoryRoot, "data", "rankings");
    await writeJson(path.join(rankingsDir, "fixture.json"), {
      ranking_entries: [],
      report_shards: ["data/rankings/fixture.reports/000.json"],
    });
    await writeJson(path.join(rankingsDir, "fixture.reports", "000.json"), {
      ShardOnly123: {
        report_code: "ShardOnly123",
        fights: [{
          data_integrity: {
            calculation_version: 9,
            status: "valid",
            hidden_from_public: false,
          },
        }],
      },
      IntegrityBlocked123: {
        report_code: "IntegrityBlocked123",
        fights: [{
          data_integrity: {
            calculation_version: 9,
            status: "suspected",
            hidden_from_public: true,
          },
        }],
      },
      IntegrityV8Valid123: {
        report_code: "IntegrityV8Valid123",
        fights: [{
          data_integrity: {
            calculation_version: 8,
            status: "valid",
            hidden_from_public: false,
          },
        }],
      },
      IntegrityV8Failed123: {
        report_code: "IntegrityV8Failed123",
        fights: [{
          data_integrity: {
            calculation_version: 8,
            status: "suspected",
            hidden_from_public: true,
          },
        }],
      },
      IntegrityV10Valid123: {
        report_code: "IntegrityV10Valid123",
        fights: [{
          data_integrity: {
            calculation_version: 10,
            status: "valid",
            hidden_from_public: false,
          },
        }],
      },
      IntegrityV11Valid123: {
        report_code: "IntegrityV11Valid123",
        fights: [{
          data_integrity: {
            calculation_version: 11,
            status: "valid",
            hidden_from_public: false,
          },
        }],
      },
      IntegrityV12Valid123: {
        report_code: "IntegrityV12Valid123",
        fights: [{
          data_integrity: {
            calculation_version: 12,
            status: "not_applicable",
            hidden_from_public: false,
          },
        }],
      },
      IntegrityV13Valid123: {
        report_code: "IntegrityV13Valid123",
        fights: [{
          data_integrity: {
            calculation_version: 13,
            status: "valid",
            hidden_from_public: false,
          },
        }],
      },
      IntegrityV7Valid123: {
        report_code: "IntegrityV7Valid123",
        fights: [{
          data_integrity: {
            calculation_version: 7,
            status: "valid",
            hidden_from_public: false,
          },
        }],
      },
      IntegrityV14Valid123: {
        report_code: "IntegrityV14Valid123",
        fights: [{
          data_integrity: {
            calculation_version: 14,
            status: "valid",
            hidden_from_public: false,
          },
        }],
      },
      MissingIntegrity123: {
        report_code: "MissingIntegrity123",
        report_end_time_iso: "2026-07-29T00:00:00.000Z",
        fights: [{}],
      },
      LegacyNoIntegrity123: {
        report_code: "LegacyNoIntegrity123",
        report_end_time_iso: "2026-07-27T00:00:00.000Z",
        fights: [{}],
      },
      HiddenOnly123: {
        report_code: "HiddenOnly123",
        report_hidden: true,
        fights: [],
      },
    });

    const integrityBlockedReportCodes = new Set();
    const indexedReportCodes = await buildIndexedReportSet({
      statusIndexPath: path.join(repositoryRoot, "public", "data", "report_status_index.json"),
      hiddenStatusIndexPath: path.join(repositoryRoot, "public", "data", "all", "report_status_index.json"),
      sourceRankingsDir: rankingsDir,
      includeHidden: false,
      repositoryRoot,
      integrityBlockedReportCodes,
    });
    assert(indexedReportCodes.has("ShardOnly123"), "公開 report 分片必須能完成待收錄列");
    assert(!indexedReportCodes.has("HiddenOnly123"), "未啟用 hidden delta 時不得把隱藏 report 視為公開收錄");
    assert(!indexedReportCodes.has("IntegrityBlocked123"), "完整性隱藏 report 不得回覆為公開收錄");
    assert(integrityBlockedReportCodes.has("IntegrityBlocked123"), "完整性隱藏 report 必須進入站務複核集合");
    assert(indexedReportCodes.has("IntegrityV8Valid123"), "v8 已驗證正常的 report 應維持公開收錄");
    assert(!integrityBlockedReportCodes.has("IntegrityV8Valid123"), "v8 正常 report 不得誤列為站務複核");
    assert(!indexedReportCodes.has("IntegrityV8Failed123"), "v8 失敗 report 不得回覆為公開收錄");
    assert(integrityBlockedReportCodes.has("IntegrityV8Failed123"), "v8 失敗 report 必須等待新版複核");
    assert(indexedReportCodes.has("IntegrityV10Valid123"), "相容的 v10 正常 report 應維持公開收錄");
    assert(!integrityBlockedReportCodes.has("IntegrityV10Valid123"), "相容的 v10 正常 report 不得誤列為站務複核");
    assert(indexedReportCodes.has("IntegrityV11Valid123"), "相容的 v11 正常 report 應維持公開收錄");
    assert(!integrityBlockedReportCodes.has("IntegrityV11Valid123"), "相容的 v11 正常 report 不得誤列為站務複核");
    assert(indexedReportCodes.has("IntegrityV12Valid123"), "相容的 v12 not_applicable report 應維持公開收錄");
    assert(!integrityBlockedReportCodes.has("IntegrityV12Valid123"), "相容的 v12 not_applicable report 不得誤列為站務複核");
    assert(indexedReportCodes.has("IntegrityV13Valid123"), "目前 v13 正常 report 應維持公開收錄");
    assert(!integrityBlockedReportCodes.has("IntegrityV13Valid123"), "目前 v13 正常 report 不得誤列為站務複核");
    assert(!indexedReportCodes.has("IntegrityV7Valid123"), "歷史過舊判定不得因退役重新公開");
    assert(integrityBlockedReportCodes.has("IntegrityV7Valid123"), "歷史過舊判定仍須複核");
    assert(!indexedReportCodes.has("IntegrityV14Valid123"), "未知歷史版本不得因退役重新公開");
    assert(integrityBlockedReportCodes.has("IntegrityV14Valid123"), "未知歷史版本仍須複核");
    assert(indexedReportCodes.has("MissingIntegrity123"), "新 report 缺少完整性結果時應直接視為可收錄");
    assert(!integrityBlockedReportCodes.has("MissingIntegrity123"), "缺少完整性結果不應進入站務複核集合");
    assert(indexedReportCodes.has("LegacyNoIntegrity123"), "缺少完整性結果的歷史 report 仍應可公開建置");

    const hiddenStatusIndexPath = path.join(repositoryRoot, "public", "data", "all", "report_status_index.json");
    await writeJson(hiddenStatusIndexPath, {
      reports: [{ report_code: "HiddenOnly123" }],
    });
    const hiddenReportCodes = await buildHiddenReportSet({ hiddenStatusIndexPath });
    assert(hiddenReportCodes.has("HiddenOnly123"), "hidden delta 索引必須能結束公開狀態重新排查列");

    const statusesByCode = buildReportStatusesByCode({
      encounters: {
        savage_m1s: {
          checked_reports: {
            ShardOnly123: { status: "saved", processed_at: FRESH_PROCESSED_AT },
            IntegrityBlocked123: { status: "saved", processed_at: FRESH_PROCESSED_AT },
            NoClear123: { status: "skipped_no_clear", processed_at: FRESH_PROCESSED_AT },
            NoTcOnly123: { status: "skipped_no_traditional_chinese_players", processed_at: FRESH_PROCESSED_AT },
            StaleNoClear123: { status: "skipped_no_clear", processed_at: STALE_PROCESSED_AT },
            MissingProcessedAt123: { status: "skipped_no_clear" },
          },
          processed_reports: {
            NoTcOnly123: { status: "skipped_no_clear", processed_at_iso: "2026-07-16T09:30:00.000Z" },
          },
        },
      },
    }, [
      "ShardOnly123",
      "IntegrityBlocked123",
      "NoClear123",
      "NoTcOnly123",
      "Waiting123",
      "StaleNoClear123",
      "MissingProcessedAt123",
    ]);

    const updates = buildUpdateRanges({
      headers: ["report_code", "request_type", "status", "updated_at_iso", "last_message"],
      rows: [
        { _row_number: 2, report_code: "ShardOnly123", request_type: "retry_existing", updated_at_iso: REQUESTED_AT_ISO },
        { _row_number: 3, report_code: "IntegrityBlocked123", request_type: "retry_existing", updated_at_iso: REQUESTED_AT_ISO },
        { _row_number: 4, report_code: "NoClear123", request_type: "new", updated_at_iso: REQUESTED_AT_ISO },
        { _row_number: 5, report_code: "NoTcOnly123", request_type: "new", updated_at_iso: REQUESTED_AT_ISO },
        { _row_number: 6, report_code: "Waiting123", request_type: "new", updated_at_iso: REQUESTED_AT_ISO },
        { _row_number: 7, report_code: "StaleNoClear123", request_type: "new", updated_at_iso: REQUESTED_AT_ISO },
        { _row_number: 8, report_code: "MissingProcessedAt123", request_type: "new", updated_at_iso: REQUESTED_AT_ISO },
      ],
      sheetName: SHEET_NAME,
      nowIso: NOW_ISO,
      maxRows: 500,
      indexedReportCodes,
      statusesByCode,
      integrityBlockedReportCodes,
    });

    assert.equal(updateValue(updates, "C2"), "done");
    assert.match(updateValue(updates, "E2"), /公開資料已收錄/);
    assert.equal(updateValue(updates, "C3"), "review_required_data_integrity");
    assert.match(updateValue(updates, "E3"), /資料完整性規則暫時隱藏/);
    assert.equal(updateValue(updates, "C4"), "not_eligible_no_clear");
    assert.match(updateValue(updates, "E4"), /未找到本站支援副本的通關戰鬥/);
    assert.equal(updateValue(updates, "C5"), "not_eligible_no_traditional_chinese_players");
    assert.match(updateValue(updates, "E5"), /未發現繁中服玩家/);
    assert.equal(updateValue(updates, "C6"), undefined, "尚無終局結果的列必須保留 queued/pending/retry");
    assert.equal(updateValue(updates, "C7"), undefined, "早於本次送單的 no-clear checkpoint 不得結束新申請");
    assert.equal(updateValue(updates, "C8"), undefined, "無處理時間的舊 checkpoint 不得結束有送單時間的新申請");
    assert.equal(updates.length, 12, "四筆終局結果各應更新 status、時間與訊息");

    const visibilityReviewUpdates = buildUpdateRanges({
      headers: ["report_code", "requested_action", "status", "updated_at_iso", "last_message"],
      rows: [
        { _row_number: 6, report_code: "HiddenOnly123", requested_action: "review_existing_visibility", updated_at_iso: REQUESTED_AT_ISO },
        { _row_number: 7, report_code: "HiddenOnly123", requested_action: "queue_missing" },
      ],
      sheetName: SHEET_NAME,
      nowIso: NOW_ISO,
      maxRows: 500,
      indexedReportCodes,
      statusesByCode,
      hiddenReportCodes,
      visibilityChecksByCode: buildReportVisibilityChecksByCode({
        report_visibility_checks: { HiddenOnly123: { status: "hidden", checked_at: FRESH_PROCESSED_AT } },
      }),
    });
    assert.equal(updateValue(visibilityReviewUpdates, "C6"), "hidden");
    assert.match(updateValue(visibilityReviewUpdates, "E6"), /標記為 hidden/);
    assert.equal(updateValue(visibilityReviewUpdates, "C7"), undefined, "只有公開狀態重新排查可因 hidden delta 結束列");

    const malformedHeaders = [
      "submitted_at_iso",
      "updated_at_iso",
      "report_code",
      "report_url",
      "requested_action",
      "site_status",
      "fight_text",
      "fflogs_access",
      "visibility",
      "archive_accessible",
      "status",
      "request_count",
      "request_count",
      "source",
    ];
    const repairedHeaders = canonicalizeQueueHeaders(malformedHeaders);
    const headerUpdates = buildHeaderRepairRanges({ headers: malformedHeaders, sheetName: SHEET_NAME });
    assert.equal(repairedHeaders[12], "last_message", "重複 request_count 必須回復為 last_message");
    assert.equal(updateValue(headerUpdates, "M1"), "last_message", "workflow 必須修復錯置的訊息欄標題");
    assert.equal(headerUpdates.length, 1, "正確 schema 僅應修復錯置欄位");

    const messageUpdates = buildMalformedMessageRepairRanges({
      headers: repairedHeaders,
      rows: [
        {
          _row_number: 6,
          report_code: "ShardOnly123",
          requested_action: "queue_missing",
          status: "done",
          request_count: "1",
          last_message: "1",
        },
        {
          _row_number: 7,
          report_code: "ShardOnly123",
          requested_action: "retry_existing",
          status: "done",
          request_count: "1",
          last_message: "1",
        },
        {
          _row_number: 8,
          report_code: "ShardOnly123",
          requested_action: "queue_missing",
          status: "done",
          request_count: "1",
          last_message: "站務保留訊息",
        },
      ],
      sheetName: SHEET_NAME,
      indexedReportCodes,
      statusesByCode,
      hiddenReportCodes,
    });
    assert.equal(updateValue(messageUpdates, "M6"), "workflow 已確認公開資料收錄 report。");
    assert.equal(updateValue(messageUpdates, "M7"), "workflow 已送出整份 report 重掃，公開資料已收錄此 report。");
    assert.equal(updateValue(messageUpdates, "M8"), undefined, "非數字的既有訊息不得被覆寫");

    console.log("FFLogs 待收錄名單分類、送單後查詢證據與收尾測試通過。");
  } finally {
    await rm(repositoryRoot, { recursive: true, force: true });
  }
}

main().catch((error) => {
  console.error(error instanceof Error ? error.stack || error.message : error);
  process.exitCode = 1;
});
