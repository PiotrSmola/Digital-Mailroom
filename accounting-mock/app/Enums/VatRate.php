<?php

namespace App\Enums;

/** FA(3) `P_12` codes the mailroom sends. */
enum VatRate: string
{
    case Standard = '23';
    case Reduced = '8';
    case SuperReduced = '5';
    case ZeroDomestic = '0 KR';
    case Exempt = 'zw';

    public function label(): string
    {
        return match ($this) {
            self::Standard => '23%',
            self::Reduced => '8%',
            self::SuperReduced => '5%',
            self::ZeroDomestic => '0%',
            self::Exempt => 'zw.',
        };
    }
}
