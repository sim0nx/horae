import { useI18n } from 'vue-i18n'

const UNITS = ['B', 'KiB', 'MiB', 'GiB', 'TiB']

/** Human-readable size with binary units (1536 → "1.5 KiB"). */
export function formatBytes(value: number): string {
  let size = value
  let unit = 0
  while (size >= 1024 && unit < UNITS.length - 1) {
    size /= 1024
    unit += 1
  }
  return `${unit === 0 ? String(size) : size.toFixed(size < 10 ? 1 : 0)} ${UNITS[unit] ?? ''}`
}

const pad = (value: number): string => String(value).padStart(2, '0')

/** ISO 8601 calendar date in local time: `2026-11-21`. */
export function isoDate(value: Date): string {
  return `${String(value.getFullYear())}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`
}

/** ISO 8601 date and 24-hour time in local time: `2026-11-21 14:05`. Never AM/PM, whatever the browser locale. */
export function isoDateTime(value: Date): string {
  return `${isoDate(value)} ${pad(value.getHours())}:${pad(value.getMinutes())}`
}

/** Date and number formatting helpers (dates are always ISO 8601 with a 24-hour clock). */
export function useFormat() {
  const { n, t } = useI18n()

  function dateTime(value: string | null | undefined): string {
    return value ? isoDateTime(new Date(value)) : t('common.never')
  }

  function date(value: string | null | undefined): string {
    return value ? isoDate(new Date(value)) : t('common.never')
  }

  return { dateTime, date, bytes: formatBytes, number: (value: number) => n(value) }
}

/** `Anna Weber` as `AW`, `anna@example.org` as `A`. */
export function initialsOf(name: string): string {
  const words = name
    .replace(/@.*$/, '')
    .split(/[\s.,_-]+/)
    .filter(Boolean)
  const letters = words.length > 1 ? [words[0], words[words.length - 1]] : words
  return letters.map((word) => Array.from(word ?? '')[0]?.toUpperCase() ?? '').join('') || '?'
}
