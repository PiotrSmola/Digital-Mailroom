<?php

namespace Tests\Unit;

use App\Support\Money;
use InvalidArgumentException;
use PHPUnit\Framework\Attributes\DataProvider;
use PHPUnit\Framework\Attributes\TestWith;
use PHPUnit\Framework\TestCase;

final class MoneyTest extends TestCase
{
    private const NBSP = "\u{00A0}";

    #[TestWith(['0', 0])]
    #[TestWith(['0.5', 50])]
    #[TestWith(['1234.50', 123450])]
    #[TestWith(['-12.05', -1205])]
    #[TestWith(['9999999999999999.99', 999999999999999999])]
    public function test_amounts_convert_to_minor_units_and_back_exactly(string $amount, int $minor): void
    {
        $this->assertSame($minor, Money::toMinor($amount));
        $this->assertSame($minor, Money::toMinor(Money::fromMinor($minor)));
    }

    #[TestWith([5, '0.05'])]
    #[TestWith([-5, '-0.05'])]
    #[TestWith([123450, '1234.50'])]
    public function test_minor_units_print_with_two_decimals(int $minor, string $amount): void
    {
        $this->assertSame($amount, Money::fromMinor($minor));
    }

    /** @return array<string, array{string}> */
    public static function notAmounts(): array
    {
        return [
            'three decimals' => ['1.005'],
            'comma' => ['1,50'],
            'leading zero' => ['01.00'],
            'empty' => [''],
            'too many digits' => ['12345678901234567.00'],
        ];
    }

    #[DataProvider('notAmounts')]
    public function test_anything_else_is_refused(string $amount): void
    {
        $this->expectException(InvalidArgumentException::class);

        Money::toMinor($amount);
    }

    public function test_amounts_format_the_polish_way(): void
    {
        $this->assertSame('1'.self::NBSP.'234'.self::NBSP.'567,80'.self::NBSP.'zł', Money::format('1234567.8'));
        $this->assertSame('0,00'.self::NBSP.'zł', Money::format('0'));
        $this->assertSame('−15,00'.self::NBSP.'zł', Money::format('-15'));
        $this->assertSame('—', Money::format(null));
    }

    public function test_decimals_keep_their_digits(): void
    {
        $this->assertSame('2,5', Money::formatDecimal('2.5'));
        $this->assertSame('12'.self::NBSP.'000,125', Money::formatDecimal('12000.125'));
        $this->assertSame('29', Money::formatDecimal('29'));
    }
}
