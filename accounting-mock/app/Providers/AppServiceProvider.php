<?php

namespace App\Providers;

use App\Support\Money;
use Carbon\CarbonImmutable;
use Illuminate\Database\Eloquent\Model;
use Illuminate\Pagination\Paginator;
use Illuminate\Support\Facades\Blade;
use Illuminate\Support\Facades\Date;
use Illuminate\Support\ServiceProvider;

class AppServiceProvider extends ServiceProvider
{
    public function boot(): void
    {
        Date::use(CarbonImmutable::class);
        Model::shouldBeStrict(! $this->app->isProduction());
        Paginator::defaultView('partials.pagination');

        $this->registerFormattingDirectives();
    }

    // Polish formatting in the views; a null value prints "—".
    //   money('1234.50')   1 234,50 zł       decimal('2.5')     2,5
    //   date($date)        18.11.2026        datetime($time)    18.11.2026, 09:15 (display zone)
    //   nip('5832741092')  583-274-10-92     account($nrb)      61 1090 1014 0000 ...
    private function registerFormattingDirectives(): void
    {
        $none = var_export(Money::NONE, true);

        Blade::directive('money', fn (string $value) => "<?php echo e(\\App\\Support\\Money::format({$value})); ?>");
        Blade::directive('decimal', fn (string $value) => "<?php echo e(\\App\\Support\\Money::formatDecimal({$value})); ?>");
        Blade::directive('nip', fn (string $value) => "<?php echo e(\\App\\Support\\Format::nip({$value})); ?>");
        Blade::directive('account', fn (string $value) => "<?php echo e(\\App\\Support\\Format::bankAccount({$value})); ?>");
        Blade::directive('date', fn (string $value) => "<?php echo e(({$value})?->format('d.m.Y') ?? {$none}); ?>");
        Blade::directive('datetime', fn (string $value) => "<?php echo e(({$value})?->timezone(config('accounting.display_timezone'))->format('d.m.Y, H:i') ?? {$none}); ?>");
    }
}
