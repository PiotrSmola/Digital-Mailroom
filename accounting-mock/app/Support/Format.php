<?php

namespace App\Support;

/** Display formats of Polish identifiers. Anything unexpected is shown unchanged. */
final class Format
{
    /** "5832741092" -> "583-274-10-92" */
    public static function nip(?string $nip): string
    {
        if ($nip === null) {
            return Money::NONE;
        }
        if (! preg_match('/^(\d{3})(\d{3})(\d{2})(\d{2})\z/', $nip, $parts)) {
            return $nip;
        }

        return "{$parts[1]}-{$parts[2]}-{$parts[3]}-{$parts[4]}";
    }

    /** NRB "61109010140000071219812874" -> "61 1090 1014 0000 0712 1981 2874" */
    public static function bankAccount(?string $account): string
    {
        if ($account === null) {
            return Money::NONE;
        }
        if (! preg_match('/^\d{26}\z/', $account)) {
            return $account;
        }

        return substr($account, 0, 2).' '.implode(' ', str_split(substr($account, 2), 4));
    }
}
