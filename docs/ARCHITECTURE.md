# Digital Mailroom architecture

The app receives invoices, course participant requests and customer e-mails for a fictional
training centre. The pipeline stores every file, extracts structured fields, runs validation and
routes the document. Reviewers can check the source and rule findings before making a decision.

```mermaid
flowchart LR
    Panel[React review panel] --> Gateway[Nginx]
    Gateway --> API[FastAPI and Strawberry]
    API --> DB[(PostgreSQL)]
    API --> Files[(Document volume)]
    DB --> Relay[Outbox relay]
    Relay --> Queue[RabbitMQ]
    Queue --> IO[Text, validation and export worker]
    Queue --> LLM[Classification and extraction worker]
    IO --> DB
    LLM --> DB
    IO --> Files
    LLM --> Files
    LLM --> Model[LM Studio or Ollama]
    IO --> Accounting[Laravel accounting receiver]
    Queue --> API
    API -->|WebSocket| Gateway
```

## Intake and processing

Intake hashes the file while streaming it to disk, detects its format and writes the document and
first outbox message in one PostgreSQL transaction. A repeated file returns its existing ID.
The outbox relay publishes stage messages and status events to RabbitMQ. Workers guard updates
with the document version and expected status. Retry queues delay transient failures. A rejected
or exhausted stage records the reason so a reviewer can decide whether to retry.

`text` reads the visible PDF layer or uses Tesseract for scans. Native PDF and image work runs in
separate processes with a deadline. The content type lets the pipeline classify KSeF and e-mail
directly. KSeF extraction uses the bundled FA(3) schema and XML mapping. Other inputs use the
configured model and a type-specific JSON schema. The fake provider answers from the sample manifest.

The validation stage applies rules and records evidence for individual fields. A finding can send
the document to `NEEDS_REVIEW`. Clean documents can move to `APPROVED`. The review API keeps both
extracted and corrected data, along with the reviewer, decision and findings.

## Review and accounting

Session authentication and department scope apply to REST, GraphQL and WebSocket. REST performs
actions and handles downloads. GraphQL supplies inbox, details and statistics. WebSocket events
notify the panel to refresh its queries after a document changes.

Invoice approval queues an export message in the same transaction. The webhook uses an HMAC over
the delivery metadata and raw body. The accounting receiver verifies the signature and uses the
delivery ID to avoid duplicate processing. Accounting reviewers and admins can export approved
invoices for a received-date range as CSV or XML. Other document types end at approval.

- [API contract](api/README.md)
- [Pipeline and queue behavior](../backend/src/digital_mailroom/pipeline/README.md)
- [Webhook contract](webhook.md)
- [Evaluation runner](../backend/src/digital_mailroom/tools/eval/README.md)
