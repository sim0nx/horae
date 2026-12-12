/**
 * A link from calendar or contact data, or null. Other clients and other people can store anything there, so only
 * web addresses become links (never `javascript:` and the like).
 */
export function safeLink(text: string): string | null {
  try {
    const url = new URL(text)
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : null
  } catch {
    return null
  }
}
