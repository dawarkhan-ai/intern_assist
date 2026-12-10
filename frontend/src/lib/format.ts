/**
 * Small shared formatting helpers.
 */

/** Format an ISO timestamp as a local time string. */
export function formatTime(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString()
  } catch {
    return iso
  }
}
