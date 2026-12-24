import { useSystemStore } from "@/stores/useSystemStore";

export class HttpApiError extends Error {
  code: string;
  status: number;
  detail: Record<string, unknown>;

  constructor(status: number, code: string, message: string, detail: Record<string, unknown> = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

function resolveUrl(path: string): string {
  const base = useSystemStore.getState().restBaseUrl.trim().replace(/\/+$/, "");
  return `${base}${path}`;
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  timeoutMs: number = 20_000
): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(resolveUrl(path), {
      ...options,
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        ...(options.headers ?? {}),
      },
    });
    const text = await resp.text();
    const json = text ? (JSON.parse(text) as Record<string, unknown>) : {};
    if (!resp.ok) {
      throw new HttpApiError(
        resp.status,
        String(json.code ?? `HTTP_${resp.status}`),
        String(json.message ?? resp.statusText ?? "请求失败"),
        (json.detail as Record<string, unknown>) ?? {}
      );
    }
    return json as T;
  } catch (err) {
    if (err instanceof HttpApiError) throw err;
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new HttpApiError(408, "TIMEOUT", "请求超时，请检查后端网关是否启动");
    }
    throw new HttpApiError(
      0,
      "NETWORK_ERROR",
      err instanceof Error ? err.message : "网络连接失败"
    );
  } finally {
    window.clearTimeout(timer);
  }
}
