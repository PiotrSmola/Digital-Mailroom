<?php

namespace Tests\Unit;

use App\Rules\Nip;
use App\Support\Format;
use PHPUnit\Framework\Attributes\TestWith;
use PHPUnit\Framework\TestCase;

final class NipTest extends TestCase
{
    #[TestWith(['5832741092'])]
    #[TestWith(['3779358054'])]
    #[TestWith(['7897881342'])]
    public function test_valid_nips_pass(string $nip): void
    {
        $this->assertTrue(Nip::isValid($nip));
    }

    #[TestWith(['5832741093'])]
    #[TestWith(['583274109'])]
    #[TestWith(['583-274-10-92'])]
    #[TestWith(['0832741092'])]
    #[TestWith(['1002741095'])]
    public function test_invalid_nips_fail(string $nip): void
    {
        $this->assertFalse(Nip::isValid($nip));
    }

    public function test_identifiers_are_grouped_for_reading(): void
    {
        $this->assertSame('583-274-10-92', Format::nip('5832741092'));
        $this->assertSame('61 1090 1014 0000 0712 1981 2874', Format::bankAccount('61109010140000071219812874'));
        $this->assertSame('PL123', Format::nip('PL123'));
        $this->assertSame('—', Format::bankAccount(null));
    }
}
