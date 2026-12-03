const MINUTE_MS = 60_000;
const RESPONSE_LIMIT_BYTES = 96 * 1024;
const REQUEST_TIMEOUT_MS = 6_000;
const INVOCATION_LIMIT_MS = 90_000;
const ACTIVE_STATUSES = ["in_progress", "queued", "waiting", "pending", "requested"] as const;

type LogValue = string | number | boolean | null;
export type LogRecord = Record<string, LogValue> & { event: string; scheduler_tick: string };

export interface SchedulerDependencies {
  fetch: (url: string, init: RequestInit) => Promise<Response>;
  now: () => number;
  sleep: (milliseconds: number) => Promise<void>;
  log: (level: "info" | "warn" | "error", record: LogRecord) => void;
}

interface Config {
  repository: string;
  workflow: string;
  ref: string;
  intervalMs: number;
  token: string;
}

interface WorkflowRun {
  id: number;
  status: string;
  event: string;
  createdAt: number;
  displayTitle: string;
}

type ErrorCode = "invalid_config" | "missing_token" | "invalid_tick" | "deadline"
  | "network_error" | "http_error" | "rate_limited" | "oversized_response"
  | "invalid_json" | "invalid_schema" | "workflow_inactive" | "dispatch_response_invalid";

// 錯誤只保存我們定義的代碼與 HTTP 數字。不可把 GitHub 原始 body、header、
// request 或 fetch 錯誤文字寫進日誌，避免憑證或外部內容混入 Workers Logs。
class SchedulerError extends Error {
  constructor(readonly code: ErrorCode, readonly httpStatus?: number) {
    super(code);
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function parseConfig(env: Env): Config {
  if (
    env.ENABLED !== "true"
    || !/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(env.GITHUB_REPOSITORY ?? "")
    || !/^[A-Za-z0-9_-]+\.ya?ml$/.test(env.GITHUB_WORKFLOW ?? "")
    || !/^[A-Za-z0-9_./-]+$/.test(env.GITHUB_REF ?? "")
    || env.GITHUB_REF.includes("..")
    || !/^\d+$/.test(env.TARGET_INTERVAL_MINUTES ?? "")
  ) {
    throw new SchedulerError("invalid_config");
  }
  const minutes = Number(env.TARGET_INTERVAL_MINUTES);
  if (!Number.isSafeInteger(minutes) || minutes < 5 || minutes > 60) {
    throw new SchedulerError("invalid_config");
  }
  if (typeof env.GITHUB_ACTIONS_TOKEN !== "string" || !env.GITHUB_ACTIONS_TOKEN.trim()) {
    throw new SchedulerError("missing_token");
  }
  return {
    repository: env.GITHUB_REPOSITORY,
    workflow: env.GITHUB_WORKFLOW,
    ref: env.GITHUB_REF,
    intervalMs: minutes * MINUTE_MS,
    token: env.GITHUB_ACTIONS_TOKEN.trim(),
  };
}

async function discardBody(response: Response): Promise<void> {
  try {
    await response.body?.cancel();
  } catch {
    // 連線已中止時不用二次回報；原始 API 狀態仍由呼叫端處理。
  }
}

async function readBoundedJson(response: Response): Promise<unknown> {
  const advertisedLength = Number(response.headers.get("content-length") || 0);
  if (advertisedLength > RESPONSE_LIMIT_BYTES) {
    await discardBody(response);
    throw new SchedulerError("oversized_response");
  }
  if (!response.body) throw new SchedulerError("invalid_json");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let bytes = 0;
  let text = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > RESPONSE_LIMIT_BYTES) {
        await reader.cancel();
        throw new SchedulerError("oversized_response");
      }
      text += decoder.decode(value, { stream: true });
    }
    text += decoder.decode();
  } finally {
    reader.releaseLock();
  }
  try {
    return JSON.parse(text);
  } catch {
    throw new SchedulerError("invalid_json");
  }
}

function parseRuns(value: unknown, pageSize: number): WorkflowRun[] {
  if (!isObject(value) || !Number.isSafeInteger(value.total_count)
    || typeof value.total_count !== "number" || value.total_count < 0
    || !Array.isArray(value.workflow_runs) || value.workflow_runs.length > pageSize
    || value.total_count < value.workflow_runs.length
    || (value.total_count > 0 && value.workflow_runs.length === 0)) {
    throw new SchedulerError("invalid_schema");
  }
  return value.workflow_runs.map((run: unknown) => {
    if (!isObject(run) || typeof run.id !== "number" || !Number.isSafeInteger(run.id) || run.id <= 0
      || typeof run.status !== "string" || !/^[a-z_]{1,64}$/.test(run.status)
      || typeof run.event !== "string" || run.event.length > 64
      || typeof run.created_at !== "string" || run.created_at.length > 40
      || typeof run.display_title !== "string" || run.display_title.length > 1024) {
      throw new SchedulerError("invalid_schema");
    }
    const createdAt = Date.parse(run.created_at);
    if (!Number.isFinite(createdAt)) throw new SchedulerError("invalid_schema");
    return { id: run.id, status: run.status, event: run.event, createdAt, displayTitle: run.display_title };
  });
}

class GitHubClient {
  private readonly workflowUrl: string;
  private readonly repositoryUrl: string;

  constructor(
    private readonly config: Config,
    private readonly dependencies: SchedulerDependencies,
    private readonly deadline: number,
  ) {
    this.repositoryUrl = `https://api.github.com/repos/${config.repository}`;
    this.workflowUrl = `${this.repositoryUrl}/actions/workflows/${config.workflow}`;
  }

  private headers(): Record<string, string> {
    return {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${this.config.token}`,
      "X-GitHub-Api-Version": "2026-03-10",
      "User-Agent": "ffxiv-rankings-scheduler",
    };
  }

  private async request(url: string, method: "GET" | "POST", body?: string): Promise<unknown> {
    // GET 最多重試一次；POST 的結果可能已生效，因此此層永遠不重送 POST。
    for (let attempt = 0; attempt < (method === "GET" ? 2 : 1); attempt += 1) {
      const remaining = this.deadline - this.dependencies.now();
      if (remaining <= 0) throw new SchedulerError("deadline");
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), Math.min(REQUEST_TIMEOUT_MS, remaining));
      let retryDelay: number | null = null;
      try {
        const response = await this.dependencies.fetch(url, {
          method,
          headers: { ...this.headers(), ...(body ? { "Content-Type": "application/json" } : {}) },
          ...(body ? { body } : {}),
          signal: controller.signal,
          // 目前的 Workers 相容性日期尚未預設支援 redirect: "error"，會在
          // 請求送出前拋錯。manual 不追隨轉址；下方會將 3xx 當作失敗停止，
          // 因此仍不會把 GitHub 憑證送往重新導向目的地。
          redirect: "manual",
        });
        if (response.status === 200 && method === "GET") {
          // 成功回應也可能剛好耗盡額度；本輪停止後續查詢與 POST，不再碰下一次請求。
          if (response.headers.get("x-ratelimit-remaining") === "0") {
            await discardBody(response);
            throw new SchedulerError("rate_limited", response.status);
          }
          return await readBoundedJson(response);
        }
        if (response.status === 200 && method === "POST") {
          // 2026-03-10 API 會回傳 workflow_run_id。即使成功 body 損壞，dispatch
          // 仍可能已建立 run，必須走未確認處理而不是重送。
          try {
            return await readBoundedJson(response);
          } catch {
            throw new SchedulerError("dispatch_response_invalid", response.status);
          }
        }
        if (response.status === 204 && method === "POST") {
          await discardBody(response);
          return undefined;
        }

        const status = response.status;
        const retryAfter = response.headers.get("retry-after");
        const rateReset = response.headers.get("x-ratelimit-reset");
        const rateLimited = status === 429 || (status === 403
          && (response.headers.get("x-ratelimit-remaining") === "0" || retryAfter !== null));
        await discardBody(response);
        const error = new SchedulerError(rateLimited ? "rate_limited" : "http_error", status);
        if (method === "POST" || attempt > 0 || (!rateLimited && status < 500)) throw error;

        if (rateLimited || retryAfter !== null) {
          // 不在 Worker 內等到下一個額度窗，也不能把 Retry-After 截短後提早重試。
          // 短等待可重試一次；長等待交給下一個五分鐘 tick，避免 Cron invocation 重疊。
          const retryMs = retryAfter === null ? Number.NaN
            : /^\d+$/.test(retryAfter) ? Number(retryAfter) * 1000
              : Date.parse(retryAfter) - this.dependencies.now();
          const resetMs = rateReset === null ? Number.NaN
            : Number(rateReset) * 1000 - this.dependencies.now();
          const waitMs = Math.max(Number.isFinite(retryMs) ? retryMs : 0,
            Number.isFinite(resetMs) ? resetMs : 0);
          if ((!Number.isFinite(retryMs) && !Number.isFinite(resetMs)) || waitMs > 5000) throw error;
          retryDelay = Math.max(1000, waitMs);
        } else {
          retryDelay = 1000;
        }
      } catch (error) {
        if (error instanceof SchedulerError) throw error;
        if (method === "POST" || attempt > 0) throw new SchedulerError("network_error");
        retryDelay = 1000;
      } finally {
        clearTimeout(timeout);
      }
      if (retryDelay !== null) {
        if (this.dependencies.now() + retryDelay >= this.deadline) throw new SchedulerError("deadline");
        await this.dependencies.sleep(retryDelay);
      }
    }
    throw new SchedulerError("network_error");
  }

  async recentRuns(): Promise<WorkflowRun[]> {
    const query = new URLSearchParams({ branch: this.config.ref, per_page: "5", exclude_pull_requests: "true" });
    return parseRuns(await this.request(`${this.workflowUrl}/runs?${query}`, "GET"), 5);
  }

  async activeRun(): Promise<WorkflowRun | null> {
    // 只看最新幾筆會漏掉被較新完成紀錄遮住的舊工作。每種未完成狀態直接查一筆，
    // 也不加 branch／created 條件，確保緊急部署或其他同 repo 工作都會阻擋觸發。
    // 未知 status 若出現在任何回應，一樣由呼叫端以「尚未完成」保守處理。
    for (const status of ACTIVE_STATUSES) {
      const query = new URLSearchParams({ status, per_page: "1", exclude_pull_requests: "true" });
      const runs = parseRuns(await this.request(`${this.repositoryUrl}/actions/runs?${query}`, "GET"), 1);
      const run = runs[0];
      if (run) return run;
    }
    return null;
  }

  async requireActiveWorkflow(): Promise<void> {
    const value = await this.request(this.workflowUrl, "GET");
    if (!isObject(value) || typeof value.state !== "string") throw new SchedulerError("invalid_schema");
    if (value.state !== "active") throw new SchedulerError("workflow_inactive");
  }

  async dispatch(tick: string): Promise<number | null> {
    const value = await this.request(`${this.workflowUrl}/dispatches`, "POST", JSON.stringify({
      ref: this.config.ref,
      inputs: { scheduler_source: "cloudflare", scheduler_tick: tick },
    }));
    // 保留舊版 204 的相容路徑；新版只取驗證過的數字 ID，不紀錄或跟隨回傳 URL。
    if (value === undefined) return null;
    if (!isObject(value) || typeof value.workflow_run_id !== "number"
      || !Number.isSafeInteger(value.workflow_run_id) || value.workflow_run_id <= 0) {
      throw new SchedulerError("dispatch_response_invalid", 200);
    }
    return value.workflow_run_id;
  }
}

function latestRun(runs: WorkflowRun[]): WorkflowRun | null {
  return runs.reduce<WorkflowRun | null>((latest, run) =>
    latest === null || run.createdAt > latest.createdAt ? run : latest, null);
}

function errorFields(error: unknown): Record<string, LogValue> {
  return error instanceof SchedulerError
    ? { error_code: error.code, http_status: error.httpStatus ?? null }
    : { error_code: "unexpected_error", http_status: null };
}

export async function runScheduler(
  scheduledTime: number,
  env: Env,
  dependencies: SchedulerDependencies,
): Promise<void> {
  const startedAt = dependencies.now();
  const validTick = Number.isFinite(scheduledTime) && Number.isFinite(new Date(scheduledTime).getTime());
  const tick = validTick ? new Date(scheduledTime).toISOString() : "invalid";
  const log = (level: "info" | "warn" | "error", event: string, fields: Record<string, LogValue> = {}) =>
    dependencies.log(level, { event, scheduler_tick: tick, ...fields });

  if (env.ENABLED === "false") {
    log("info", "disabled");
    return;
  }

  try {
    const config = parseConfig(env);
    if (!validTick || scheduledTime > startedAt + MINUTE_MS) throw new SchedulerError("invalid_tick");
    // 延遲超過四分鐘的舊 tick 不追補，避免它與下一個五分鐘 tick 同時送出。
    if (startedAt - scheduledTime > 4 * MINUTE_MS) {
      log("warn", "stale_tick");
      return;
    }
    const client = new GitHubClient(config, dependencies, Math.min(
      startedAt + INVOCATION_LIMIT_MS, scheduledTime + 5 * MINUTE_MS - 1000,
    ));

    const logActive = (run: WorkflowRun): void => {
      const ageMinutes = Math.max(0, Math.floor((dependencies.now() - run.createdAt) / MINUTE_MS));
      log(ageMinutes >= 60 ? "warn" : "info", "active_run", {
        run_id: run.id,
        run_created_at_iso: new Date(run.createdAt).toISOString(),
        age_minutes: ageMinutes,
        overdue: ageMinutes >= 60,
      });
    };
    const stopForRecent = (runs: WorkflowRun[]): boolean => {
      const active = runs.find(run => run.status !== "completed");
      if (active) {
        logActive(active);
        return true;
      }
      const latest = latestRun(runs);
      if (latest && dependencies.now() - latest.createdAt < config.intervalMs) {
        log("info", "idle_recent", { run_id: latest.id });
        return true;
      }
      return false;
    };

    const recent = await client.recentRuns();
    // 即使最近已有新完成工作，仍查 repo-wide active，讓長時間卡住的舊工作能被監控。
    const active = recent.find(run => run.status !== "completed") ?? await client.activeRun();
    if (active) {
      logActive(active);
      return;
    }
    if (stopForRecent(recent)) return;
    const latest = latestRun(recent);
    const ageMinutes = latest ? Math.floor((dependencies.now() - latest.createdAt) / MINUTE_MS) : null;
    if (ageMinutes === null || ageMinutes >= 60) {
      log("warn", "run_overdue", { age_minutes: ageMinutes });
    }

    await client.requireActiveWorkflow();
    // GitHub 沒有原子的「沒有 active 就 dispatch」。最後再讀一次可縮短人工／push
    // 競爭窗口，但仍須由 workflow 共用 concurrency 保護實際資料寫入，不能宣稱 exactly-once。
    if (stopForRecent(await client.recentRuns())) return;
    try {
      const runId = await client.dispatch(tick);
      log("info", "dispatched", { run_id: runId });
    } catch (error) {
      const ambiguous = error instanceof SchedulerError && (error.code === "network_error"
        || error.code === "dispatch_response_invalid"
        || (error.code === "http_error" && (error.httpStatus ?? 0) >= 500));
      if (!ambiguous) throw error;
      // POST timeout／5xx 不代表 GitHub 沒收件。同一輪絕不重送，改以 run-name 中
      // 的 UTC tick 核對；尚未出現在 API 時只記錄未確認，等下一輪重新查執行狀態。
      try {
        const confirmed = (await client.recentRuns()).find(run => run.event === "workflow_dispatch"
          && run.displayTitle === `更新排行榜資料・Cloudflare・${tick}`);
        if (confirmed) {
          log("info", "dispatched", { run_id: confirmed.id, confirmed_after_error: true });
          return;
        }
      } catch {
        // 查核失敗仍不可重送；保留原始 POST 的安全錯誤代碼即可。
      }
      log("warn", "dispatch_unconfirmed", errorFields(error));
    }
  } catch (error) {
    log("error", "api_error", errorFields(error));
  }
}

const dependencies: SchedulerDependencies = {
  fetch: (url, init) => fetch(url, init),
  now: () => Date.now(),
  sleep: milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds)),
  log: (level, record) => console[level](JSON.stringify(record)),
};

// 不提供 fetch handler；workers.dev 與 preview URL 也在設定中關閉，只有 Cron 能執行。
export default {
  async scheduled(controller: ScheduledController, env: Env): Promise<void> {
    await runScheduler(controller.scheduledTime, env, dependencies);
  },
} satisfies ExportedHandler<Env>;
