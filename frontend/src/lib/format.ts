// Locale-aware formatting of contract values with Intl. Amounts arrive as decimal strings
// ("1234.50") and are formatted digit by digit: the integer part through BigInt (exact
// at any size), the fraction copied as given. Nothing passes through a float.
import type { Language } from './i18n';

const DECIMAL = /^(-?)(\d+)(?:\.(\d+))?$/;
const TIME_ZONE = 'Europe/Warsaw';

/** BCP 47 locale of a panel language (Polish digits and dates for `pl`). */
export function localeOf(language: Language): string {
  return language === 'pl' ? 'pl-PL' : 'en-GB';
}

interface DecimalParts {
  negative: boolean;
  integer: bigint;
  fraction: string;
}

function parseDecimal(value: string): DecimalParts | null {
  const match = DECIMAL.exec(value.trim());
  if (!match) return null;
  const [, sign = '', integer = '0', fraction = ''] = match;
  const negative = sign === '-' && /[1-9]/.test(integer + fraction);
  return { negative, integer: BigInt(integer), fraction };
}

interface DecimalOptions {
  /** Pad the fraction to at least this many digits (amounts: 2). */
  minimumFractionDigits?: number;
  /** ISO 4217 code: format as money in that currency (`1 234,50 zł`, `PLN 1,234.50`). */
  currency?: string;
}

/**
 * Formats a contract decimal string exactly: grouping, decimal separator, minus sign and
 * currency come from Intl, the digits from the string. Returns the input unchanged when
 * it is not a decimal string (never throws on odd data).
 */
export function formatDecimal(value: string, language: Language, options: DecimalOptions = {}): string {
  const parts = parseDecimal(value);
  if (!parts) return value;
  const locale = localeOf(language);
  const fraction = parts.fraction.padEnd(options.minimumFractionDigits ?? 0, '0');
  // The locale's own grouping rule (Polish leaves 4-digit numbers ungrouped: 1234,50).
  const integer = new Intl.NumberFormat(locale).format(parts.integer);

  // A template with the locale's layout: sign, currency, separators and their order.
  const template = new Intl.NumberFormat(locale, {
    ...(options.currency ? { style: 'currency', currency: options.currency } : {}),
    minimumFractionDigits: fraction ? 1 : 0,
    maximumFractionDigits: fraction ? 1 : 0,
  }).formatToParts(parts.negative ? -1.5 : 1.5);

  let out = '';
  let integerWritten = false;
  for (const part of template) {
    switch (part.type) {
      case 'integer':
        if (!integerWritten) out += integer;
        integerWritten = true;
        break;
      case 'group':
        break;
      case 'fraction':
        out += fraction;
        break;
      default:
        out += part.value;
    }
  }
  return out;
}

/** Money amount with 2 decimals; `currency` defaults to PLN (the contract's v1 currency). */
export function formatAmount(value: string, language: Language, currency = 'PLN'): string {
  return formatDecimal(value, language, { minimumFractionDigits: 2, currency });
}

/**
 * A calendar date (`YYYY-MM-DD`), shown as the day itself, independent of time zones. An
 * impossible date (`2026-02-30`, `2026-13-01`) is returned unchanged, never rolled over.
 */
export function formatDate(value: string, language: Language): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return value;
  const [, year, month, day] = match.map(Number) as [number, number, number, number];
  const date = new Date(Date.UTC(year, month - 1, day));
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) return value;
  return new Intl.DateTimeFormat(localeOf(language), {
    timeZone: 'UTC',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  }).format(date);
}

/** An instant (RFC 3339), shown in Europe/Warsaw, the organisation's business time. */
export function formatDateTime(value: string, language: Language): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(localeOf(language), {
    timeZone: TIME_ZONE,
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date);
}

/**
 * The calendar day of an instant in Europe/Warsaw (`YYYY-MM-DD`), for "same day as"
 * comparisons that must agree with what formatDateTime shows (not the UTC date).
 */
export function warsawDay(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat('en-CA', { timeZone: TIME_ZONE, year: 'numeric', month: '2-digit', day: '2-digit' }).format(date);
}

/** Only the time of an instant (Europe/Warsaw), e.g. for today's entries. */
export function formatTime(value: string, language: Language): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(localeOf(language), {
    timeZone: TIME_ZONE,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  }).format(date);
}

/** A file size: `36,5 kB`, `1,2 MB` (decimal units, as file managers show them). */
export function formatBytes(bytes: number, language: Language): string {
  const units = ['byte', 'kilobyte', 'megabyte', 'gigabyte'] as const;
  const digits = (unit: number) => (unit === 0 ? 0 : 1);
  // The unit follows the value as shown (rounded): 999 999 B is "1 MB", never "1000 kB".
  const shown = (value: number, unit: number) => Math.round(value * 10 ** digits(unit)) / 10 ** digits(unit);
  let value = bytes;
  let unit = 0;
  while (shown(value, unit) >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return new Intl.NumberFormat(localeOf(language), {
    style: 'unit',
    unit: units[unit],
    unitDisplay: 'short',
    maximumFractionDigits: digits(unit),
  }).format(value);
}

/** A duration in milliseconds: `850 ms`, `2,9 s`, `2 min 5 s`. */
export function formatDuration(ms: number, language: Language): string {
  const locale = localeOf(language);
  const unit = (value: number, name: 'millisecond' | 'second' | 'minute', digits = 0) =>
    new Intl.NumberFormat(locale, {
      style: 'unit',
      unit: name,
      unitDisplay: 'short',
      maximumFractionDigits: digits,
    }).format(value);
  // Rounded before the unit is chosen and the minutes are split off: 59 960 ms is "1 min"
  // and 119 600 ms "2 min", never "60 s" or "1 min 60 s".
  if (Math.round(ms) < 1000) return unit(Math.round(ms), 'millisecond');
  const tenths = Math.round(ms / 100);
  if (tenths < 600) return unit(tenths / 10, 'second', 1);
  const total = Math.round(ms / 1000);
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return seconds ? `${unit(minutes, 'minute')} ${unit(seconds, 'second')}` : unit(minutes, 'minute');
}

/** A count out of a total as a percentage (`41/45` -> `91%`); null without a total. */
export function formatRatio(count: number, total: number, language: Language): string | null {
  if (total <= 0) return null;
  return new Intl.NumberFormat(localeOf(language), { style: 'percent', maximumFractionDigits: 1 }).format(
    count / total,
  );
}

/** A whole number with the locale's grouping. */
export function formatCount(value: number, language: Language): string {
  return new Intl.NumberFormat(localeOf(language)).format(value);
}
