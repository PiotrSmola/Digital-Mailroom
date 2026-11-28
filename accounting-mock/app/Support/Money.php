<?php

namespace App\Support;

use InvalidArgumentException;

/**
 * Exact conversions between decimal strings ("1234.50") and minor units (123450 grosze),
 * and Polish formatting. No floats anywhere, so no rounding surprises.
 */
final class Money
{
    private const DECIMAL = '/^(-?)(0|[1-9][0-9]*)(?:\.([0-9]+))?\z/';

    /** Non-breaking space: Polish thousands separator and the gap before "zł". */
    private const SPACE = "\u{00A0}";

    /** Shown in place of a missing value. */
    public const NONE = '—';

    public static function toMinor(string $amount): int
    {
        if (! preg_match(self::DECIMAL, $amount, $parts) || strlen($parts[3] ?? '') > 2 || strlen($parts[2]) > 16) {
            throw new InvalidArgumentException("Not a money amount: '{$amount}'.");
        }

        $minor = (int) ($parts[2].str_pad($parts[3] ?? '', 2, '0'));

        return $parts[1] === '-' ? -$minor : $minor;
    }

    public static function fromMinor(int $minor): string
    {
        $digits = str_pad((string) abs($minor), 3, '0', STR_PAD_LEFT);

        return ($minor < 0 ? '-' : '').substr($digits, 0, -2).'.'.substr($digits, -2);
    }

    /** "1234.5" -> "1 234,50 zł" (with non-breaking spaces); null -> "—". */
    public static function format(?string $amount): string
    {
        if ($amount === null) {
            return self::NONE;
        }

        return self::formatDecimal(self::fromMinor(self::toMinor($amount))).self::SPACE.'zł';
    }

    /** "1234.125" -> "1 234,125": groups of three, decimal comma, digits kept as given. */
    public static function formatDecimal(?string $number): string
    {
        if ($number === null) {
            return self::NONE;
        }
        if (! preg_match(self::DECIMAL, $number, $parts)) {
            throw new InvalidArgumentException("Not a decimal number: '{$number}'.");
        }

        $integer = preg_replace('/\B(?=(\d{3})+\z)/', self::SPACE, $parts[2]);
        $fraction = isset($parts[3]) ? ','.$parts[3] : '';

        return ($parts[1] === '-' ? '−' : '').$integer.$fraction;
    }
}
