const REQUEST_TIMEOUT = 15000;

export function readJson<T>(key: string): T | null {
  try {
    return JSON.parse(localStorage.getItem(key) || "null") as T | null;
  } catch {
    return null;
  }
}

export function writeJson(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch { /* private mode or quota */ }
}

export async function api<T>(path: string, options: RequestInit = {}, timeout = REQUEST_TIMEOUT): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    let response: Response;
    try {
      const signal = options.signal ? AbortSignal.any([controller.signal, options.signal]) : controller.signal;
      response = await fetch(path, { ...options, signal });
    } catch (error) {
      throw new Error((error as Error).name === "AbortError" ? "行情服务响应超时" : "无法连接行情服务，请检查连接后重试");
    }
    let value: unknown;
    try {
      value = await response.json();
    } catch {
      throw new Error("行情服务返回了无法解析的数据");
    }
    if (!response.ok) {
      const message = (value as { error?: unknown } | null)?.error;
      throw new Error(typeof message === "string" ? message : `请求失败（${response.status}）`);
    }
    return value as T;
  } finally {
    clearTimeout(timer);
  }
}
