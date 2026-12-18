/**
 * Small shared formatting helpers (hoisted here so components stop
 * keeping their own diverging copies).
 */

/** Format an ISO timestamp as a local time string. */
export function formatTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString()
  } catch {
    return iso
  }
}

/** Format an ISO timestamp as a local date-time string (null → "—"). */
export function formatDateTime(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleString()
}

/** "https://example.com/job/123" → "example.com" (fallback: raw url). */
export function shortUrl(url: string): string {
  try {
    return new URL(url).hostname
  } catch {
    return url
  }
}
