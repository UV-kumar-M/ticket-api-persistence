# SPEC.md — Ticket API with Persistence

## 1. Purpose
Provide a persistent REST API for creating and managing support tickets, tracking authors/reporters, and posting threaded comments with pagination, filtering, and standardized error responses.

## 2. Database Schema (SQLAlchemy 2.0 + Alembic)

### 2.1 `users`
| Column | Type | Constraints | Notes |
| --- | --- | --- | --- |
| `id` | `Integer` | Primary Key | Auto-increment |
| `name` | `String(100)` | `NOT NULL` | Min length 2 |
| `email` | `String(255)` | `UNIQUE`, `NOT NULL`, Indexed | Lowercased |
| `role` | `String(20)` | `NOT NULL`, default `"requester"` | `requester \| agent` |
| `created_at` | `DateTime(timezone=True)` | `NOT NULL` | UTC timestamp |

### 2.2 `tickets`
| Column | Type | Constraints | Notes |
| --- | --- | --- | --- |
| `id` | `Integer` | Primary Key | Auto-increment |
| `title` | `String(120)` | `NOT NULL` | Min length 3 |
| `description` | `String(2000)` | `NOT NULL` | Min length 1 |
| `status` | `String(20)` | `NOT NULL`, Indexed, default `"open"` | `open \| in_progress \| resolved \| closed` |
| `priority` | `String(20)` | `NOT NULL`, Indexed, default `"medium"` | `low \| medium \| high \| critical` |
| `reporter_id` | `Integer` | `FK -> users.id`, `NOT NULL`, Indexed | Ticket creator |
| `created_at` | `DateTime(timezone=True)` | `NOT NULL` | UTC timestamp |
| `updated_at` | `DateTime(timezone=True)` | `NOT NULL` | Updated on `PATCH` |

### 2.3 `comments`
| Column | Type | Constraints | Notes |
| --- | --- | --- | --- |
| `id` | `Integer` | Primary Key | Auto-increment |
| `ticket_id` | `Integer` | `FK -> tickets.id (ON DELETE CASCADE)`, `NOT NULL`, Indexed | Parent ticket |
| `author_id` | `Integer` | `FK -> users.id`, `NOT NULL` | Comment author |
| `body` | `String(1000)` | `NOT NULL` | Min length 1 |
| `created_at` | `DateTime(timezone=True)` | `NOT NULL` | UTC timestamp |

## 3. API Endpoints

### Health
- `GET /health` → `200 OK` `{ "status": "ok" }`

### Users
- `POST /users` → `201 Created`
  - Body: `{ name, email, role? }`
  - Errors: `409 Conflict` if `email` already exists; `422` on invalid input.
- `GET /users` → `200 OK`
  - Query: `limit` (int, 1–100, default `10`), `offset` (int, >= 0, default `0`)
  - Response: `{ items: UserResponse[], total: int, limit: int, offset: int }`

### Tickets
- `POST /tickets` → `201 Created`
  - Body: `{ title, description, priority?, status?, reporter_id }`
  - Errors: `404 Not Found` if `reporter_id` does not exist; `422` on invalid input.
- `GET /tickets` → `200 OK`
  - Query:
    - `status` (optional `TicketStatus`)
    - `priority` (optional `TicketPriority`)
    - `limit` (int, 1–100, default `10`)
    - `offset` (int, >= 0, default `0`)
  - Response: `{ items: TicketResponse[], total: int, limit: int, offset: int }`
  - Note: `total` must reflect the filtered count before `limit`/`offset` slicing.
- `GET /tickets/{ticket_id}` → `200 OK`
  - Response: `TicketDetailResponse` (ticket fields + `reporter` object + `comments` list ordered by `created_at` ascending).
  - Errors: `404 Not Found` if `ticket_id` does not exist.
- `PATCH /tickets/{ticket_id}` → `200 OK`
  - Body: optional `title`, `description`, `status`, `priority` (partial update via `exclude_unset=True`).
  - Errors: `404 Not Found` if `ticket_id` does not exist; `422` on invalid enum/length.
- `DELETE /tickets/{ticket_id}` → `204 No Content`
  - Deletes ticket (and cascades to its comments). Empty response body.
  - Errors: `404 Not Found` if `ticket_id` does not exist.

### Comments
- `POST /tickets/{ticket_id}/comments` → `201 Created`
  - Body: `{ author_id, body }`
  - Errors: `404 Not Found` if `ticket_id` or `author_id` does not exist; `422` on empty body.
- `GET /tickets/{ticket_id}/comments` → `200 OK`
  - Query: `limit` (int, 1–100, default `10`), `offset` (int, >= 0, default `0`)
  - Response: `{ items: CommentResponse[], total: int, limit: int, offset: int }`
  - Errors: `404 Not Found` if `ticket_id` does not exist.

## 4. Error Format (RFC 7807 / 9457)
All error responses return `Content-Type: application/problem+json`:
```json
{
  "type": "[https://example.com/problems/ticket-not-found](https://example.com/problems/ticket-not-found)",
  "title": "Ticket Not Found",
  "status": 404,
  "detail": "Ticket with id 999 does not exist.",
  "instance": "/tickets/999"
}

Validation errors (422) include an "errors" array ([{ "field", "message", "type" }]). Unhandled 500 errors return a generic Problem Details body with no stack trace.

## 5. Acceptance Criteria
1. `alembic upgrade head` applies cleanly on an empty SQLite database.
2. `python -m app.seed` populates synthetic users, tickets across multiple statuses/priorities, and comments idempotently.
3. `openapi.json` matches the live FastAPI routes and schemas.
4. `pytest -v` passes all integration tests (CRUD, pagination totals, `status`/`priority` filters, nested comments, cascade delete, 404/409/422 Problem Details) against an isolated test DB.
5. `ruff check .` passes with zero errors.