<?php

namespace Tests\Feature;

use App\Support\WebhookSignature;
use Illuminate\Foundation\Testing\RefreshDatabase;
use Illuminate\Support\Carbon;
use Illuminate\Testing\TestResponse;
use Tests\TestCase;

/**
 * The signature vector shared with the Python sender (tests/Fixtures/webhook-signature-v1.json):
 * pytest asserts that the sender produces exactly this body and signature; here the
 * receiver must accept it, and refuse it after any one-byte change.
 */
final class SharedSignatureFixtureTest extends TestCase
{
    use RefreshDatabase;

    /** @var array{secret: string, timestamp: string, deliveryId: string, body: string, signature: string} */
    private array $fixture;

    protected function setUp(): void
    {
        parent::setUp();

        $this->fixture = json_decode(
            (string) file_get_contents(base_path('tests/Fixtures/webhook-signature-v1.json')),
            true,
            flags: JSON_THROW_ON_ERROR,
        );
        config(['accounting.webhook.secret' => $this->fixture['secret']]);
        Carbon::setTestNow(Carbon::createFromTimestampUTC((int) $this->fixture['timestamp']));
    }

    protected function tearDown(): void
    {
        Carbon::setTestNow();

        parent::tearDown();
    }

    public function test_the_app_computes_the_shared_signature(): void
    {
        $this->assertSame(
            $this->fixture['signature'],
            WebhookSignature::header($this->fixture['timestamp'], $this->fixture['body'], $this->fixture['secret']),
        );
    }

    public function test_the_receiver_accepts_the_shared_vector(): void
    {
        $this->postSigned($this->fixture['body'])->assertCreated()->assertJsonPath('status', 'accepted');

        $this->assertDatabaseHas('invoices', [
            'document_id' => '5b2e9f40-1c7d-4e36-8a55-93d0c4b7e2f1',
            'place_of_issue' => 'Łódź',
            'seller_name' => 'Biuro „Serwis” Sp. z o.o.',
        ]);
    }

    public function test_the_receiver_refuses_a_one_byte_change(): void
    {
        $body = $this->fixture['body'];
        $at = strpos($body, '"totalGross":"1553.50"') + strlen('"totalGross":"1553.5');
        $changed = substr_replace($body, '1', $at, 1);
        $this->assertSame(strlen($body), strlen($changed));
        $this->assertNotSame($body, $changed);

        $this->postSigned($changed)->assertUnauthorized()->assertExactJson(['code' => 'signature_invalid']);

        $this->assertDatabaseCount('invoices', 0);
        $this->assertDatabaseCount('webhook_deliveries', 0);
    }

    private function postSigned(string $body): TestResponse
    {
        $headers = [
            'Content-Type' => 'application/json',
            'Accept' => 'application/json',
            'X-Mailroom-Delivery' => $this->fixture['deliveryId'],
            'X-Mailroom-Timestamp' => $this->fixture['timestamp'],
            'X-Mailroom-Signature' => $this->fixture['signature'],
        ];

        return $this->call('POST', '/api/invoices', server: $this->transformHeadersToServerVars($headers), content: $body);
    }
}
