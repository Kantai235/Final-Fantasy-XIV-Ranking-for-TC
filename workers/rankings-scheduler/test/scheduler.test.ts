import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { URL as NodeURL } from "node:url";
import test from "node:test";
import worker, { runScheduler, type LogRecord, type SchedulerDependencies } from "../src/index";

const NOW = Date.parse("2026-12-04T04:00:00Z");
const TICK = new Date(NOW).toISOString();
const TOKEN = "僅供模擬且不得出現在日誌的測試值";
const ENV: Env = {
  GITHUB_REPOSITORY: "Kantai235/Final-Fantasy-XIV-Ranking-for-TC",
  GITHUB_WORKFLOW: "update_rankings.yml",
  GITHUB_REF: "main",
  TARGET_INTERVAL_MINUTES: "30",
  ENABLED: "true",
  GITHUB_ACTIONS_TOKEN: TOKEN,
};

function run(status = "completed", ageMinutes = 40, id = 123) {
  return {
    id,
    status,
    event: "schedule",
    created_at: new Date(NOW - ageMinutes * 60_000).toISOString(),
    display_title: "更新排行榜資料",
  };
}

function runsResponse(runs: unknown[], totalCount = runs.length): Response {
  return Response.json({ total_count: totalCount, workflow_runs: runs });
}

type Override = (url: URL, init: RequestInit, requestNumber: number) => Response | Promise<Response> | undefined;

function harness(override?: Override) {
  let now = NOW;
  const requests: Array<{ url: URL; init: RequestInit }> = [];
  const logs: Array<{ level: string; record: LogRecord }> = [];
  const sleeps: number[] = [];
  const dependencies: SchedulerDependencies = {
    now: () => now,
    sleep: async milliseconds => {
      sleeps.push(milliseconds);
      now += milliseconds;
    },
    log: (level, record) => { logs.push({ level, record }); },
    fetch: async (urlText, init) => {
      const url = new URL(urlText);
      requests.push({ url, init });
      const response = await override?.(url, init, requests.length);
      if (response) return response;
      if (init.method === "POST") return Response.json({ workflow_run_id: 456 });
      if (url.searchParams.has("status")) return runsResponse([]);
      if (url.pathname.endsWith("/runs")) return runsResponse([run()]);
      return Response.json({ state: "active" });
    },
  };
  return {
    dependencies, requests, logs, sleeps,
    execute: (env = ENV, tick = NOW) => runScheduler(tick, env, dependencies),
    posts: () => requests.filter(request => request.init.method === "POST"),
    events: () => logs.map(log => log.record.event),
  };
}

test("預設停用不查 GitHub，也不需要實際憑證", async () => {
  const h = harness();
  await h.execute({ ...ENV, ENABLED: "false", GITHUB_ACTIONS_TOKEN: "" });
  assert.equal(h.requests.length, 0);
  assert.deepEqual(h.events(), ["disabled"]);
});

test("閒置且超過三十分鐘才送出一次帶 UTC tick 的 dispatch", async () => {
  const h = harness();
  await h.execute();
  assert.equal(h.posts().length, 1);
  const post = h.posts()[0];
  assert.ok(post);
  assert.equal(post.url.pathname, "/repos/Kantai235/Final-Fantasy-XIV-Ranking-for-TC/actions/workflows/update_rankings.yml/dispatches");
  assert.equal(typeof post.init.body, "string");
  assert.deepEqual(JSON.parse(String(post.init.body)), {
    ref: "main", inputs: { scheduler_source: "cloudflare", scheduler_tick: TICK },
  });
  const activeQueries = h.requests.filter(request => request.url.searchParams.has("status"));
  assert.equal(activeQueries.length, 5);
  for (const { url } of activeQueries) {
    assert.equal(url.pathname, "/repos/Kantai235/Final-Fantasy-XIV-Ranking-for-TC/actions/runs");
    assert.equal(url.searchParams.get("per_page"), "1");
    assert.equal(url.searchParams.get("exclude_pull_requests"), "true");
    assert.equal(url.searchParams.has("branch"), false);
    assert.equal(url.searchParams.has("created"), false);
  }
  assert.equal(h.requests.filter(request => request.url.searchParams.get("per_page") === "5").length, 2);
  // 此相容性日期尚未支援 redirect:error；所有 GET 與最後的 POST 都必須
  // 明確使用 manual，讓 Workers 可送出請求，又不把憑證帶往 Location。
  assert.ok(h.requests.some(request => request.init.method === "GET"));
  for (const request of h.requests) assert.equal(request.init.redirect, "manual");
  assert.deepEqual(h.events(), ["dispatched"]);
  assert.equal(h.logs.at(-1)?.record.run_id, 456);
});

test("dispatch 保留舊版 204 相容，200 回應無效時只查核而不重送", async () => {
  const legacy = harness((_url, init) => init.method === "POST" ? new Response(null, { status: 204 }) : undefined);
  await legacy.execute();
  assert.deepEqual(legacy.events(), ["dispatched"]);

  for (const body of ["null", '{"workflow_run_id":"456"}', "{" + TOKEN, '"' + "x".repeat(100_000) + '"']) {
    const h = harness((_url, init) => init.method === "POST" ? new Response(body) : undefined);
    await h.execute();
    assert.equal(h.posts().length, 1);
    assert.deepEqual(h.events(), ["dispatch_unconfirmed"]);
    assert.equal(h.logs.at(-1)?.record.error_code, "dispatch_response_invalid");
    assert.equal(JSON.stringify(h.logs).includes(TOKEN), false);
  }
});

test("三十分鐘內即使上一輪失敗或取消，也不密集重觸發", async () => {
  const h = harness(url => url.pathname.includes("/workflows/") && url.pathname.endsWith("/runs")
    ? runsResponse([{ ...run("completed", 29), conclusion: "cancelled" }]) : undefined);
  await h.execute();
  assert.equal(h.posts().length, 0);
  assert.deepEqual(h.events(), ["idle_recent"]);
});

test("正好三十分鐘且無 active 工作可以觸發", async () => {
  const h = harness(url => url.pathname.includes("/workflows/") && url.pathname.endsWith("/runs")
    ? runsResponse([run("completed", 30)]) : undefined);
  await h.execute();
  assert.equal(h.posts().length, 1);
});

for (const status of ["in_progress", "queued", "waiting", "pending", "requested"]) {
  test(`repo 中 ${status} 工作一律阻擋，包括非常舊的殘留工作`, async () => {
    const oldRun = { ...run(status, 86 * 24 * 60, 34748717831), name: "其他或緊急部署工作流程", head_branch: "different-branch" };
    const h = harness(url => url.searchParams.get("status") === status ? runsResponse([oldRun]) : undefined);
    await h.execute();
    assert.equal(h.posts().length, 0);
    assert.deepEqual(h.events(), ["active_run"]);
    assert.equal(h.logs[0]?.level, "warn");
    assert.equal(h.logs[0]?.record.run_id, 34748717831);
    assert.equal(h.logs[0]?.record.run_created_at_iso, oldRun.created_at);
    assert.equal(h.logs[0]?.record.overdue, true);
  });
}

test("最近五筆已完成不會遮住更舊的 queued", async () => {
  const h = harness(url => {
    if (url.pathname.includes("/workflows/") && url.pathname.endsWith("/runs")) {
      return runsResponse(Array.from({ length: 5 }, (_, index) => run("completed", index + 1, index + 10)), 100);
    }
    if (url.searchParams.get("status") === "queued") return runsResponse([run("queued", 100_000)]);
    return undefined;
  });
  await h.execute();
  assert.equal(h.posts().length, 0);
  assert.deepEqual(h.events(), ["active_run"]);
});

test("最近紀錄出現未知非 completed 狀態時採保守阻擋", async () => {
  const h = harness(url => url.pathname.endsWith("/runs") ? runsResponse([run("new_pending_state")]) : undefined);
  await h.execute();
  assert.equal(h.requests.length, 1);
  assert.deepEqual(h.events(), ["active_run"]);
});

test("最後重查若看到新完成或執行中的工作就不 POST", async () => {
  for (const status of ["completed", "queued", "in_progress"]) {
    let recentCount = 0;
    const h = harness(url => {
      if (!url.pathname.includes("/workflows/") || !url.pathname.endsWith("/runs")) return undefined;
      recentCount += 1;
      return runsResponse([run(recentCount === 1 ? "completed" : status, recentCount === 1 ? 40 : 0)]);
    });
    await h.execute();
    assert.equal(h.posts().length, 0);
    assert.equal(h.events().at(-1), status === "completed" ? "idle_recent" : "active_run");
  }
});

test("GET 暫時性錯誤只重試一次，成功後才可繼續", async () => {
  const h = harness((_url, _init, number) => number === 1 ? new Response(null, { status: 503 }) : undefined);
  await h.execute();
  assert.deepEqual(h.sleeps, [1000]);
  assert.equal(h.posts().length, 1);
});

test("GET 網路錯誤有限重試，不輸出原始錯誤內容", async () => {
  const h = harness(() => { throw new Error(TOKEN); });
  await h.execute();
  assert.equal(h.requests.length, 2);
  assert.equal(h.posts().length, 0);
  assert.equal(h.logs[0]?.record.error_code, "network_error");
  assert.equal(JSON.stringify(h.logs).includes(TOKEN), false);
});

test("Retry-After 與額度重設時間取較晚者，不提早重試", async () => {
  const h = harness((_url, _init, number) => number === 1 ? new Response(null, {
    status: 429,
    headers: { "retry-after": "2", "x-ratelimit-reset": String(NOW / 1000 + 4) },
  }) : undefined);
  await h.execute();
  assert.deepEqual(h.sleeps, [4000]);
  assert.equal(h.posts().length, 1);
});

test("長限流等待交給下一輪，未知限流時間也不盲目重試", async () => {
  for (const headers of [{ "retry-after": "120" }, {}]) {
    const h = harness(() => new Response(null, { status: 429, headers }));
    await h.execute();
    assert.equal(h.requests.length, 1);
    assert.equal(h.posts().length, 0);
    assert.deepEqual(h.sleeps, []);
    assert.equal(h.logs[0]?.record.error_code, "rate_limited");
  }
});

test("成功回應耗盡額度時不再查詢；503 Retry-After 也不能提早重試", async () => {
  const exhausted = harness(() => new Response(JSON.stringify({ total_count: 0, workflow_runs: [] }), {
    headers: { "x-ratelimit-remaining": "0" },
  }));
  await exhausted.execute();
  assert.equal(exhausted.requests.length, 1);
  assert.equal(exhausted.posts().length, 0);
  assert.equal(exhausted.logs.at(-1)?.record.error_code, "rate_limited");

  const unavailable = harness(() => new Response(null, { status: 503, headers: { "retry-after": "120" } }));
  await unavailable.execute();
  assert.equal(unavailable.requests.length, 1);
  assert.deepEqual(unavailable.sleeps, []);
});

test("403 的額度耗盡訊號會受限流保護，權限不足不重試", async () => {
  for (const headers of [{ "x-ratelimit-remaining": "0", "x-ratelimit-reset": String(NOW / 1000 + 120) }, {}]) {
    const h = harness(() => new Response(TOKEN, { status: 403, headers }));
    await h.execute();
    assert.equal(h.requests.length, 1);
    assert.equal(h.posts().length, 0);
    assert.equal(JSON.stringify(h.logs).includes(TOKEN), false);
  }
});

test("POST 5xx 結果不明只查核，不重送 POST", async () => {
  const h = harness((_url, init) => init.method === "POST" ? new Response(TOKEN, { status: 502 }) : undefined);
  await h.execute();
  assert.equal(h.posts().length, 1);
  assert.deepEqual(h.sleeps, []);
  assert.deepEqual(h.events(), ["dispatch_unconfirmed"]);
  assert.equal(JSON.stringify(h.logs).includes(TOKEN), false);
});

test("POST timeout 後找到完全相同 UTC tick，記錄已確認而不重送", async () => {
  let posted = false;
  const h = harness((url, init) => {
    if (init.method === "POST") {
      posted = true;
      throw new DOMException(TOKEN, "TimeoutError");
    }
    if (posted && url.pathname.endsWith("/runs")) {
      return runsResponse([{
        ...run("queued", 0), event: "workflow_dispatch", display_title: `更新排行榜資料・Cloudflare・${TICK}`,
      }]);
    }
    return undefined;
  });
  await h.execute();
  assert.equal(h.posts().length, 1);
  assert.equal(h.logs.at(-1)?.record.event, "dispatched");
  assert.equal(h.logs.at(-1)?.record.confirmed_after_error, true);
});

test("POST 不明且查核也失敗時仍不重送，其他事件的相同標題不算確認", async () => {
  for (const failConfirmation of [true, false]) {
    let posted = false;
    const h = harness((url, init) => {
      if (init.method === "POST") { posted = true; return new Response(null, { status: 500 }); }
      if (posted && url.pathname.endsWith("/runs")) return failConfirmation
        ? new Response(null, { status: 503 })
        : runsResponse([{ ...run("queued", 0), display_title: `更新排行榜資料・Cloudflare・${TICK}` }]);
      return undefined;
    });
    await h.execute();
    assert.equal(h.posts().length, 1);
    assert.equal(h.events().at(-1), "dispatch_unconfirmed");
  }
});

test("POST 明確權限錯誤不重試且不偽裝成已觸發", async () => {
  const h = harness((_url, init) => init.method === "POST" ? new Response(TOKEN, { status: 401 }) : undefined);
  await h.execute();
  assert.equal(h.posts().length, 1);
  assert.equal(h.logs.at(-1)?.record.event, "api_error");
  assert.equal(h.logs.at(-1)?.record.http_status, 401);
});

test("設定錯誤與缺少 token 都在發出 request 前停止", async () => {
  for (const patch of [
    { ENABLED: "yes" }, { GITHUB_REPOSITORY: "owner/repo/extra" },
    { GITHUB_WORKFLOW: "../other.yml" }, { GITHUB_REF: "../main" },
    { TARGET_INTERVAL_MINUTES: "0" }, { TARGET_INTERVAL_MINUTES: "30oops" },
    { TARGET_INTERVAL_MINUTES: "61" }, { GITHUB_ACTIONS_TOKEN: " " },
  ]) {
    const h = harness();
    await h.execute({ ...ENV, ...patch });
    assert.equal(h.requests.length, 0);
    assert.equal(h.events()[0], "api_error");
  }
});

test("失效 token、停用 workflow 或無效 metadata 均不觸發", async () => {
  const unauthorized = harness(() => new Response(TOKEN, { status: 401 }));
  await unauthorized.execute();
  assert.equal(unauthorized.requests.length, 1);
  assert.equal(unauthorized.posts().length, 0);
  for (const state of ["disabled_inactivity", "disabled_manually", null]) {
    const h = harness(url => url.pathname.endsWith(".yml") ? Response.json({ state }) : undefined);
    await h.execute();
    assert.equal(h.posts().length, 0);
    assert.equal(h.logs.at(-1)?.record.error_code, state === null ? "invalid_schema" : "workflow_inactive");
  }
});

test("JSON 與 run schema 不可信時不可當成沒有工作", async () => {
  const malformed = [
    {}, { total_count: 1, workflow_runs: [] },
    { total_count: 0, workflow_runs: [run()] },
    { total_count: 1, workflow_runs: [{ ...run(), status: null }] },
    { total_count: 1, workflow_runs: [{ ...run(), created_at: "invalid" }] },
    { total_count: 1, workflow_runs: [{ ...run(), id: "123" }] },
  ];
  for (const payload of malformed) {
    const h = harness(() => Response.json(payload));
    await h.execute();
    assert.equal(h.posts().length, 0);
    assert.equal(h.logs.at(-1)?.record.error_code, "invalid_schema");
  }
  const invalidJson = harness(() => new Response("{" + TOKEN));
  await invalidJson.execute();
  assert.equal(invalidJson.logs.at(-1)?.record.error_code, "invalid_json");
  assert.equal(JSON.stringify(invalidJson.logs).includes(TOKEN), false);
});

test("active 查詢回應損壞也不能觸發", async () => {
  const h = harness(url => url.searchParams.get("status") === "waiting" ? Response.json({ unexpected: TOKEN }) : undefined);
  await h.execute();
  assert.equal(h.posts().length, 0);
  assert.equal(h.logs.at(-1)?.record.error_code, "invalid_schema");
});

test("外部回應超過大小上限立即停止，不無限制讀取 body", async () => {
  for (const includeLength of [true, false]) {
    const h = harness(() => new Response("x".repeat(100_000), {
      headers: includeLength ? { "content-length": "100000" } : {},
    }));
    await h.execute();
    assert.equal(h.posts().length, 0);
    assert.equal(h.logs.at(-1)?.record.error_code, "oversized_response");
  }
});

test("超過一小時沒有 target run 會記錄警告，無歷史 run 也可首次觸發", async () => {
  for (const previous of [[run("completed", 65)], []]) {
    const h = harness(url => url.pathname.includes("/workflows/") && url.pathname.endsWith("/runs")
      ? runsResponse(previous) : undefined);
    await h.execute();
    assert.equal(h.posts().length, 1);
    assert.deepEqual(h.events(), ["run_overdue", "dispatched"]);
    assert.equal(h.logs[0]?.level, "warn");
  }
});

test("過舊或非法 tick 不追補，避免舊 invocation 與下一輪重疊", async () => {
  for (const tick of [NOW - 5 * 60_000, NOW + 5 * 60_000, Number.NaN]) {
    const h = harness();
    await h.execute(ENV, tick);
    assert.equal(h.requests.length, 0);
    assert.equal(h.posts().length, 0);
  }
});

test("GET 302 即使提供 Location 仍立即停止，不追隨也不 dispatch", async () => {
  const h = harness((_url, _init, number) => number === 1 ? new Response(TOKEN, {
    status: 302, headers: { location: "https://unexpected.example/" },
  }) : undefined);
  await h.execute();
  assert.equal(h.requests.length, 1);
  assert.equal(h.requests[0]?.init.method, "GET");
  assert.equal(h.requests[0]?.init.redirect, "manual");
  assert.equal(h.requests[0]?.url.hostname, "api.github.com");
  assert.equal(h.posts().length, 0);
  assert.deepEqual(h.sleeps, []);
  assert.deepEqual(h.events(), ["api_error"]);
  assert.equal(h.logs[0]?.record.error_code, "http_error");
  assert.equal(h.logs[0]?.record.http_status, 302);
  assert.equal(JSON.stringify(h.logs).includes(TOKEN), false);
});

test("POST 重新導向不追隨 Location、不重送且不宣稱觸發成功", async () => {
  for (const status of [302, 307, 308]) {
    const h = harness((_url, init) => init.method === "POST" ? new Response(TOKEN, {
      status, headers: { location: "https://unexpected.example/dispatches" },
    }) : undefined);
    await h.execute();
    assert.equal(h.posts().length, 1);
    assert.equal(h.requests.length, 9);
    assert.equal(h.requests.at(-1)?.init.method, "POST");
    for (const request of h.requests) {
      assert.equal(request.init.redirect, "manual");
      assert.equal(request.url.hostname, "api.github.com");
    }
    assert.deepEqual(h.sleeps, []);
    assert.deepEqual(h.events(), ["api_error"]);
    assert.equal(h.logs[0]?.record.error_code, "http_error");
    assert.equal(h.logs[0]?.record.http_status, status);
    assert.equal(JSON.stringify(h.logs).includes(TOKEN), false);
  }
});

test("只有 scheduled handler，不公開 HTTP 且不宣告 Free 不支援的付費 CPU 設定", () => {
  assert.deepEqual(Object.keys(worker), ["scheduled"]);
  const text = readFileSync(new NodeURL("../wrangler.jsonc", import.meta.url), "utf8");
  const config = JSON.parse(text.split("\n").filter(line => !line.trimStart().startsWith("//")).join("\n"));
  assert.equal(config.workers_dev, false);
  assert.equal(config.preview_urls, false);
  assert.equal(config.vars.ENABLED, "false");
  assert.equal(config.limits, undefined);
  assert.deepEqual(config.triggers.crons, ["*/5 * * * *"]);
  assert.equal(config.routes, undefined);
  assert.equal(config.kv_namespaces, undefined);
  assert.equal(config.durable_objects, undefined);
  assert.equal(config.d1_databases, undefined);
});
