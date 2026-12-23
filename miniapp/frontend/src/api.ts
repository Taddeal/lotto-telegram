declare global {
  interface Window {
    Telegram?: {
      WebApp?: {
        initData: string;
        ready: () => void;
        expand: () => void;
        requestContact?: (callback?: (accepted: boolean) => void) => void;
        HapticFeedback?: {
          impactOccurred?: (style: "light" | "medium" | "heavy") => void;
        };
      };
    };
  }
}

export class ApiError extends Error {
  status: number;
  payload: Record<string, unknown>;

  constructor(status: number, message: string, payload: Record<string, unknown> = {}) {
    super(message);
    this.status = status;
    this.payload = payload;
  }
}

export function getInitData(): string {
  return window.Telegram?.WebApp?.initData || "";
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const headers = new Headers(options.headers || {});
  const initData = getInitData();
  if (initData) {
    headers.set("X-Telegram-Init-Data", initData);
  }
  const devId = localStorage.getItem("dev_tg_id");
  if (!initData && devId) {
    headers.set("X-Dev-Telegram-Id", devId);
  }
  if (!(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(path, { ...options, headers });
  const text = await res.text();
  let data: Record<string, unknown> = {};
  try {
    data = text ? (JSON.parse(text) as Record<string, unknown>) : {};
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    throw new ApiError(
      res.status,
      String(data.detail || `Request failed (${res.status})`),
      data
    );
  }
  return data as T;
}

export async function apiFetchBlob(path: string): Promise<Blob> {
  const headers = new Headers();
  const initData = getInitData();
  if (initData) {
    headers.set("X-Telegram-Init-Data", initData);
  }
  const devId = localStorage.getItem("dev_tg_id");
  if (!initData && devId) {
    headers.set("X-Dev-Telegram-Id", devId);
  }

  const res = await fetch(path, { headers });
  if (!res.ok) {
    let detail = `Failed to load file (${res.status})`;
    try {
      const json = (await res.json()) as { detail?: string };
      if (json.detail) detail = json.detail;
    } catch {
      // ignore non-JSON error body
    }
    throw new ApiError(res.status, detail);
  }
  return res.blob();
}
