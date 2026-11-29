// Only whether someone has signed in on this device: no account data is kept.
const RETURNING_KEY = "ledgerpilot-returning";

export function returningDevice(): boolean {
  try {
    return localStorage.getItem(RETURNING_KEY) === "1";
  } catch {
    return false;
  }
}

export function rememberReturningDevice(): void {
  try {
    localStorage.setItem(RETURNING_KEY, "1");
  } catch {
    // Storage unavailable: returning visitors simply see the landing page.
  }
}
