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

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT);
  try {
    let response: Response;
    try {
      response = await fetch(path, { ...options, signal: controller.signal });
    } catch (error) {
      throw new Error((error as Error).name === "AbortError" ? "行情服务响应超时" : "无法连接行情服务，请确认 dsh 正在运行");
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
