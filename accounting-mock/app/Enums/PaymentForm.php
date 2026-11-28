<?php

namespace App\Enums;

/** FA(3) `FormaPlatnosci` codes. */
enum PaymentForm: string
{
    case Cash = '1';
    case Card = '2';
    case Voucher = '3';
    case Cheque = '4';
    case Credit = '5';
    case Transfer = '6';
    case Mobile = '7';

    public function label(): string
    {
        return match ($this) {
            self::Cash => 'Gotówka',
            self::Card => 'Karta',
            self::Voucher => 'Bon',
            self::Cheque => 'Czek',
            self::Credit => 'Kredyt',
            self::Transfer => 'Przelew',
            self::Mobile => 'Płatność mobilna',
        };
    }
}
