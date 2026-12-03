import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { promisify } from "node:util";
import { compileScript, parse } from "@vue/compiler-sfc";
import { createRenderer, nextTick } from "vue";
import { publicDataContracts, validateSchemaContract } from "../schemas/public_data_contracts.mjs";
import { 建立未收錄提示 } from "../src/utils/reportStatus.js";

const runNode = promisify(execFile);
const checkTime = new Date("2026-12-04T02:20:00.000Z");
const externalSchedule = Object.freeze({
  workflow_cron_utc: "",
  scheduler_source: "cloudflare",
  scheduler_cron_utc: "*/5 * * * *",
  scheduler_check_interval_minutes: 5,
  skip_when_busy: true,
  interval_minutes: 30,
});

test("外部排程區分每五分鐘檢查與半小時啟動目標，不猜測下次開始時間", () => {
  const hint = 建立未收錄提示({ schedule: externalSchedule }, checkTime);
  assert.equal(hint.next_run_at_iso, null);
  assert.equal(hint.schedule_label, "更新排程");
  assert.equal(hint.schedule_value, "每 5 分鐘檢查");
  assert.equal(hint.next_run_wait_text, "忙碌時等待目前更新完成");
  assert.match(hint.notes[0], /空閒時目標約每 30 分鐘啟動/);
  assert.match(hint.notes[0], /執行或排隊中的任務/);
  assert.match(hint.notes[0], /資料抓取、建置與發布完成/);
  assert.doesNotMatch(hint.notes[0], /下一輪約|每 5 分鐘更新/);
});

test("外部排程不使用舊 cron 或已發布戳記猜測下一輪", () => {
  const hint = 建立未收錄提示({
    updated_at_iso: "2026-12-03T01:00:00.000Z",
    schedule: { ...externalSchedule, workflow_cron_utc: "17,47 * * * *" },
  }, checkTime);
  assert.equal(hint.next_run_at_iso, null);
  assert.equal(hint.schedule_value, "每 5 分鐘檢查");
});

test("既有 v1 排程資料保留 cron 推算與原本倒數", () => {
  const hint = 建立未收錄提示({
    schedule: { workflow_cron_utc: "17,47 * * * *", interval_minutes: 30 },
  }, checkTime);
  assert.equal(hint.next_run_at_iso, "2026-12-04T02:47:00.000Z");
  assert.equal(hint.next_run_wait_text, "約 27 分鐘");
  assert.equal(hint.schedule_label, "下一輪排程");
  assert.equal(hint.schedule_value, null);
  assert.match(hint.notes[0], /每 30 分鐘排程/);
  assert.equal(建立未收錄提示({ schedule: { workflow_cron_utc: "*/30 * * * *" } }, checkTime)
    .next_run_at_iso, "2026-12-04T02:30:00.000Z");
});

test("公開狀態建置在隔離 fixture 輸出新排程，且新舊快照皆符合 v1 契約", async (context) => {
  // 腳本從自身位置定位 data/，故在暫存目錄複製真實入口與寫檔工具。
  // 此測試不讀正式玩家資料、不 hydrate，也不改寫工作區的公開產物。
  const root = await mkdtemp(path.join(tmpdir(), "ffxiv-scheduler-status-"));
  context.after(() => rm(root, { recursive: true, force: true }));
  await Promise.all([
    mkdir(path.join(root, "scripts")),
    mkdir(path.join(root, "data")),
    mkdir(path.join(root, "public", "data"), { recursive: true }),
  ]);
  await Promise.all([
    ...["build_public_status_data.mjs", "write_file_with_retry.mjs"].map((file) =>
      copyFile(new URL(file, import.meta.url), path.join(root, "scripts", file))),
    writeFile(path.join(root, "data", "update_status.json"), JSON.stringify({
      updated_at_iso: "2026-12-04T01:00:00.000Z",
      event: "workflow_dispatch",
      run_id: "123",
      run_attempt: 1,
      branch: "main",
    })),
    writeFile(path.join(root, "public", "data", "global_stats.json"), JSON.stringify({
      rankings_updated_at_iso: "2026-12-04T00:50:00.000Z",
      total_character_count: 2,
      total_entry_count: 3,
    })),
  ]);
  await runNode(process.execPath, [path.join(root, "scripts", "build_public_status_data.mjs")]);
  const payload = JSON.parse(await readFile(path.join(root, "public", "data", "update_status.json"), "utf8"));
  assert.equal(payload.schema_version, 1);
  assert.equal(payload.updated_at_iso, "2026-12-04T01:00:00.000Z");
  assert.equal(payload.rankings_updated_at_iso, "2026-12-04T00:50:00.000Z");
  assert.equal(payload.total_character_count, 2);
  for (const [key, value] of Object.entries(externalSchedule)) assert.equal(payload.schedule[key], value);
  assert.deepEqual(validateSchemaContract(payload, publicDataContracts.publicUpdateStatusPayload, "更新狀態"), []);

  const legacy = structuredClone(payload);
  for (const key of ["scheduler_source", "scheduler_cron_utc", "scheduler_check_interval_minutes", "skip_when_busy"]) {
    delete legacy.schedule[key];
  }
  legacy.schedule.workflow_cron_utc = "17,47 * * * *";
  assert.deepEqual(validateSchemaContract(legacy, publicDataContracts.publicUpdateStatusPayload, "舊更新狀態"), []);

  payload.schedule.skip_when_busy = "true";
  assert.match(validateSchemaContract(payload, publicDataContracts.publicUpdateStatusPayload, "錯誤更新狀態").join("\n"), /skip_when_busy.*布林值/);
});

test("FAQ 摘要依新舊靜態狀態切換，不將檢查時間標成下一次更新", async (context) => {
  // 編譯真正的頁面 setup，直接驗證 computed 顯示資料；不啟動伺服器，
  // 不複製 Vue 的分支邏輯，也不呼叫 GitHub 或 FFLogs API。
  const fileUrl = new URL("../src/pages/ReportStatusPage.vue", import.meta.url);
  const { descriptor } = parse(await readFile(fileUrl, "utf8"));
  const compiled = compileScript(descriptor, { id: "scheduler-status-test" }).content;
  const source = compiled.replace(/from (["'])([^"']+)\1/g, (match, quote, specifier) => {
    const resolved = specifier.startsWith(".")
      ? new URL(`${specifier}.js`, fileUrl).href
      : import.meta.resolve(specifier);
    return `from ${JSON.stringify(resolved)}`;
  });
  const { default: page } = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);
  context.mock.method(globalThis, "fetch", async (url) => {
    assert.match(String(url), /^\/data\//);
    return Response.json(String(url).includes("update_status.json")
      ? { schedule: externalSchedule }
      : { reports: [] });
  });
  let state;
  const setup = page.setup;
  const renderer = createRenderer({
    createComment: () => ({}),
    insert() {},
    remove() {},
    parentNode: () => null,
    nextSibling: () => null,
  });
  const app = renderer.createApp({
    ...page,
    setup(props, setupContext) { state = setup(props, setupContext); return state; },
    render: () => null,
  });
  app.mount({});
  context.after(() => app.unmount());
  await state.載入Logs檢查資料();
  await nextTick();
  const summary = state.查詢摘要.value.find((item) => item.label === "更新排程");
  assert.equal(summary.value, "每 5 分鐘檢查");
  assert.equal(summary.secondary_value, "忙碌時等待目前更新完成");
  assert.equal(state.查詢摘要.value.some((item) => item.label === "下一輪排程"), false);
  state.更新狀態.value = { schedule: { workflow_cron_utc: "17,47 * * * *", interval_minutes: 30 } };
  await nextTick();
  assert.equal(state.查詢摘要.value.some((item) => item.label === "下一輪排程"), true);
});
