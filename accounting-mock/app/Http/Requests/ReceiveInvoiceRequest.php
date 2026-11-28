<?php

namespace App\Http\Requests;

use App\Enums\PaymentForm;
use App\Enums\VatRate;
use App\Http\Middleware\VerifyWebhookSignature;
use App\Rules\Nip;
use Carbon\CarbonImmutable;
use Illuminate\Contracts\Validation\Validator;
use Illuminate\Foundation\Http\FormRequest;
use Illuminate\Http\Exceptions\HttpResponseException;
use Illuminate\Support\Str;
use Illuminate\Validation\Rule;

/**
 * The body of the invoice webhook (docs/webhook.md, "Body"). The patterns are the
 * ones of `InvoiceInput` in docs/api/openapi.yaml. Unknown fields are ignored.
 */
final class ReceiveInvoiceRequest extends FormRequest
{
    private const TEXT = '/^\S(.*\S)?\z/u';

    private const MONEY = '/^-?(0|[1-9][0-9]{0,15})(\.[0-9]{1,2})?\z/';

    private const UNIT_PRICE = '/^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?\z/';

    private const QUANTITY = '/^([1-9][0-9]{0,15}(\.[0-9]{1,6})?|0\.([1-9][0-9]{0,5}|0[1-9][0-9]{0,4}|00[1-9][0-9]{0,3}|000[1-9][0-9]{0,2}|0000[1-9][0-9]?|00000[1-9]))\z/';

    private const DATE_TIME = '/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})\z/';

    private const BANK_ACCOUNT = '/^[0-9]{26}\z/';

    /** @return array<string, mixed> */
    public function rules(): array
    {
        return [
            'event' => ['required', 'string', Rule::in(['invoice.approved'])],
            'documentId' => ['required', 'string', 'uuid'],
            'receivedAt' => ['required', ...$this->dateTime()],
            'approvedAt' => ['required', ...$this->dateTime()],
            'approvedBy' => ['nullable', 'string', 'max:320', 'email'],

            'invoice' => ['required', 'array'],
            'invoice.number' => ['required', ...$this->text(256)],
            'invoice.issueDate' => ['required', 'date_format:Y-m-d'],
            'invoice.saleDate' => ['required', 'date_format:Y-m-d'],
            'invoice.placeOfIssue' => ['nullable', ...$this->text(256)],
            'invoice.currency' => ['sometimes', 'string', Rule::in(['PLN'])],
            ...$this->party('invoice.seller'),
            ...$this->party('invoice.buyer'),

            'invoice.lines' => ['required', 'list', 'min:1', 'max:1000'],
            'invoice.lines.*' => ['array'],
            'invoice.lines.*.position' => ['required', 'integer:strict', 'min:1', 'distinct'],
            'invoice.lines.*.name' => ['required', ...$this->text(512)],
            'invoice.lines.*.unit' => ['nullable', ...$this->text(256)],
            'invoice.lines.*.quantity' => ['nullable', 'string', 'regex:'.self::QUANTITY],
            'invoice.lines.*.unitNetPrice' => ['nullable', 'string', 'regex:'.self::UNIT_PRICE],
            'invoice.lines.*.netValue' => ['required', ...$this->money()],
            'invoice.lines.*.vatRate' => ['required', 'string', Rule::enum(VatRate::class)],

            'invoice.rateTotals' => ['required', 'list', 'min:1', 'max:5'],
            'invoice.rateTotals.*' => ['array'],
            'invoice.rateTotals.*.rate' => ['required', 'string', Rule::enum(VatRate::class), 'distinct'],
            'invoice.rateTotals.*.net' => ['required', ...$this->money()],
            'invoice.rateTotals.*.vat' => ['required', ...$this->money()],

            'invoice.totalNet' => ['required', ...$this->money()],
            'invoice.totalVat' => ['required', ...$this->money()],
            'invoice.totalGross' => ['required', ...$this->money()],

            'invoice.payment' => ['present', 'array'],
            'invoice.payment.dueDate' => ['nullable', 'date_format:Y-m-d'],
            'invoice.payment.form' => ['nullable', 'string', Rule::enum(PaymentForm::class)],
            'invoice.payment.bankAccount' => ['nullable', 'string', 'regex:'.self::BANK_ACCOUNT],
            'invoice.payment.paid' => ['sometimes', 'boolean:strict'],
            'invoice.payment.paymentDate' => ['nullable', 'date_format:Y-m-d'],
            'invoice.exemptionBasis' => ['nullable', ...$this->text(256)],
        ];
    }

    /** The verified X-Mailroom-Delivery id (lowercase). */
    public function deliveryId(): string
    {
        return $this->attributes->get(VerifyWebhookSignature::DELIVERY_ID);
    }

    /** The verified X-Mailroom-Timestamp. */
    public function signedAt(): CarbonImmutable
    {
        return $this->attributes->get(VerifyWebhookSignature::SIGNED_AT);
    }

    /** A body that is not a JSON document fails as a whole, before the field rules. */
    protected function prepareForValidation(): void
    {
        if (! $this->isJson() || ! json_validate($this->getContent())) {
            $this->respondInvalid([['path' => '', 'type' => 'malformed_json']]);
        }
    }

    /**
     * 422 in the API's error shape: field paths with 0-based indexes in brackets and the
     * name of the failed rule (`required`, `regex`, `nip`, ...).
     */
    protected function failedValidation(Validator $validator): never
    {
        $errors = [];
        foreach ($validator->failed() as $field => $rules) {
            foreach (array_keys($rules) as $rule) {
                $errors[] = ['path' => $this->bracketPath($field), 'type' => Str::snake(class_basename($rule))];
            }
        }

        $this->respondInvalid($errors);
    }

    /** @param  list<array{path: string, type: string}>  $errors */
    private function respondInvalid(array $errors): never
    {
        throw new HttpResponseException(response()->json([
            'code' => 'invalid_payload',
            'details' => ['errors' => $errors],
        ], 422));
    }

    /** "invoice.lines.0.netValue" -> "invoice.lines[0].netValue" */
    private function bracketPath(string $field): string
    {
        return preg_replace('/\.(\d+)(?=\.|$)/', '[$1]', $field);
    }

    /** @return array<string, mixed> */
    private function party(string $prefix): array
    {
        return [
            $prefix => ['required', 'array'],
            "{$prefix}.name" => ['required', ...$this->text(512)],
            "{$prefix}.nip" => ['required', 'string', new Nip],
            "{$prefix}.addressLine1" => ['required', ...$this->text(512)],
            "{$prefix}.addressLine2" => ['nullable', ...$this->text(512)],
            "{$prefix}.countryCode" => ['sometimes', 'string', 'regex:/^[A-Z]{2}\z/'],
        ];
    }

    /** @return list<string> */
    private function text(int $maxLength): array
    {
        return ['string', "max:{$maxLength}", 'regex:'.self::TEXT];
    }

    /** @return list<string> */
    private function money(): array
    {
        return ['string', 'regex:'.self::MONEY];
    }

    /** @return list<string> */
    private function dateTime(): array
    {
        return ['string', 'regex:'.self::DATE_TIME, 'date'];
    }
}
