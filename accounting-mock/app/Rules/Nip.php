<?php

namespace App\Rules;

use Closure;
use Illuminate\Contracts\Validation\ValidationRule;

/**
 * Polish tax id (NIP): ten digits as the FA(3) `TNrNIP` pattern allows, with a valid
 * check digit (weights 6, 5, 7, 2, 3, 4, 5, 6, 7; sum mod 11).
 */
final class Nip implements ValidationRule
{
    private const PATTERN = '/^[1-9]((\d[1-9])|([1-9]\d))\d{7}\z/';

    private const WEIGHTS = [6, 5, 7, 2, 3, 4, 5, 6, 7];

    public function validate(string $attribute, mixed $value, Closure $fail): void
    {
        if (! is_string($value) || ! self::isValid($value)) {
            $fail('The :attribute is not a valid NIP.');
        }
    }

    public static function isValid(string $nip): bool
    {
        if (! preg_match(self::PATTERN, $nip)) {
            return false;
        }

        $sum = 0;
        foreach (self::WEIGHTS as $index => $weight) {
            $sum += $weight * (int) $nip[$index];
        }

        return $sum % 11 === (int) $nip[9];
    }
}
