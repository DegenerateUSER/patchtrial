const storageKey = "patchtrial.reviewer-session";
const tokenFormat = /^[A-Za-z0-9_-]{43}$/;
export const sessionExpired = "patchtrial:session-expired";
let tabToken: string | null = null;

export function browserToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    tabToken = window.sessionStorage.getItem(storageKey);
  } catch {
    // An isolated tab can still sign in when the browser disables storage.
  }
  return tabToken && tokenFormat.test(tabToken) ? tabToken : null;
}

function saveToken(token: string | null) {
  tabToken = token;
  try {
    if (token) window.sessionStorage.setItem(storageKey, token);
    else window.sessionStorage.removeItem(storageKey);
  } catch {
    // Keep the token in tab memory only when storage is unavailable.
  }
}

export async function browserFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const token = browserToken();
  if (!token) return fetch(path, init);
  if (!path.startsWith("/api/") || path.includes("\\")) throw new Error("Expected a local API path.");
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(path, { ...init, headers, credentials: "omit", mode: "same-origin", redirect: "error" });
  if (response.status === 401 && browserToken() === token) {
    saveToken(null);
    window.dispatchEvent(new Event(sessionExpired));
  }
  return response;
}

export async function checkBrowserSession(signal: AbortSignal) {
  const response = await browserFetch("/api/session", { cache: "no-store", credentials: "omit", signal });
  // Archived read-only previews predate the sign-in endpoint.
  if (response.status === 404) return { required: false, signedIn: false };
  if (!response.ok) throw new Error("The console could not check your sign-in.");
  const data = await response.json();
  if (typeof data.required !== "boolean" || typeof data.signed_in !== "boolean") {
    throw new Error("The console could not check your sign-in.");
  }
  return { required: data.required, signedIn: data.signed_in };
}

export async function startBrowserSession(name: string, password: string) {
  const response = await fetch("/api/session", {
    method: "POST", credentials: "omit", mode: "same-origin", redirect: "error", cache: "no-store",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, password }),
  });
  if (response.status === 401) throw new Error("Reviewer name or password is incorrect. Check your credentials and try again.");
  if (!response.ok) throw new Error("The console could not sign you in. Try again.");
  const { token } = await response.json();
  if (typeof token !== "string" || !tokenFormat.test(token)) throw new Error("The console could not sign you in. Try again.");
  saveToken(token);
}

export async function endBrowserSession() {
  const response = await browserFetch("/api/session/logout", { method: "POST", cache: "no-store" });
  if (!response.ok && response.status !== 401) throw new Error("Sign-out failed. Try again.");
  saveToken(null);
}
