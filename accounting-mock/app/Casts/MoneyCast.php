<?php

namespace App\Casts;

use App\Support\Money;
use Illuminate\Contracts\Database\Eloquent\CastsAttributes;
use Illuminate\Database\Eloquent\Model;

/**
 * Stores a money amount as an integer number of grosze and exposes it as a decimal
 * string ("1234.50"), the representation the webhook uses. SQLite has no exact decimal
 * type, so integers keep sums exact.
 *
 * @implements CastsAttributes<string|null, string|null>
 */
final class MoneyCast implements CastsAttributes
{
    public function get(Model $model, string $key, mixed $value, array $attributes): ?string
    {
        return $value === null ? null : Money::fromMinor((int) $value);
    }

    public function set(Model $model, string $key, mixed $value, array $attributes): ?int
    {
        return $value === null ? null : Money::toMinor((string) $value);
    }
}
