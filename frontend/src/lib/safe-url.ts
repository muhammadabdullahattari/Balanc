/**
 * Validate a server-supplied external URL before passing it to `href`,
 * `window.open`, `window.location.assign`, or `<iframe src>`.
 * Rejects `javascript:`, `data:`, `vbscript:`, and relative/malformed URLs.
 */
export function safeHttpsUrl(
  raw?: string | null,
  options?: { allowHttpLocalhost?: boolean },
): string | undefined {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) return undefined;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "https:") return parsed.toString();
    if (
      options?.allowHttpLocalhost &&
      parsed.protocol === "http:" &&
      (parsed.hostname === "localhost" || parsed.hostname === "127.0.0.1")
    ) {
      return parsed.toString();
    }
    return undefined;
  } catch {
    return undefined;
  }
}
