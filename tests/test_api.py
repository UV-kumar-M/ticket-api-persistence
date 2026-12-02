"""Integration tests for the Ticket API against an isolated SQLite database.

Every test runs against a fresh database created under pytest's ``tmp_path``.
``app.database.get_db`` is overridden with a session bound to that engine, so
the real ``tickets.db`` file is never opened or mutated.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

import app.seed as seed_module
from alembic import command
from app.database import Base, get_db
from app.main import app
from app.models import Comment, Ticket, User

PROBLEM_PREFIX = "https://example.com/problems"
PROBLEM_MEDIA_TYPE = "application/problem+json"


# ---------------------------------------------------------------------------
# Assertion and payload helpers
# ---------------------------------------------------------------------------


def assert_utc_datetime(value: str) -> datetime:
    """Parse a JSON timestamp and assert it carries an explicit UTC offset."""
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None, f"{value!r} has no explicit UTC offset"
    assert parsed.utcoffset() == timedelta(0), f"{value!r} is not UTC"
    return parsed


def assert_problem_details(
    response,
    *,
    status_code: int,
    problem_type: str,
    instance: str,
    title: str | None = None,
    detail_contains: str | None = None,
) -> dict:
    """Assert that a response is a well-formed RFC 7807 Problem Details body."""
    assert response.status_code == status_code, response.text
    assert response.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)

    problem = response.json()
    assert set(problem) >= {"type", "title", "status", "detail", "instance"}
    assert problem["type"] == f"{PROBLEM_PREFIX}/{problem_type}"
    assert problem["status"] == status_code
    assert problem["instance"] == instance

    if title is not None:
        assert problem["title"] == title
    if detail_contains is not None:
        assert detail_contains in problem["detail"]
    return problem


def assert_validation_problem(response, *, instance: str) -> dict:
    """Assert a 422 Problem Details response with a non-empty errors array."""
    problem = assert_problem_details(
        response,
        status_code=422,
        problem_type="validation-error",
        instance=instance,
        title="Validation Error",
    )

    errors = problem["errors"]
    assert isinstance(errors, list)
    assert errors
    for error in errors:
        assert set(error) == {"field", "message", "type"}
    return problem


def create_user(
    client: TestClient,
    *,
    name: str = "Ada Example",
    email: str = "ada@example.com",
    role: str = "requester",
) -> dict:
    """Create a user through the API and return the response body."""
    response = client.post(
        "/users",
        json={"name": name, "email": email, "role": role},
    )
    assert response.status_code == 201, response.text
    return response.json()


def create_ticket(client: TestClient, reporter_id: int, **overrides) -> dict:
    """Create a ticket through the API and return the response body."""
    payload = {
        "title": "Cannot reset password",
        "description": "The reset link in the email expires immediately.",
        "reporter_id": reporter_id,
    }
    payload.update(overrides)
    response = client.post("/tickets", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def create_comment(
    client: TestClient,
    ticket_id: int,
    author_id: int,
    *,
    body: str = "I can reproduce this consistently.",
) -> dict:
    """Create a comment through the API and return the response body."""
    response = client.post(
        f"/tickets/{ticket_id}/comments",
        json={"author_id": author_id, "body": body},
    )
    assert response.status_code == 201, response.text
    return response.json()


# ---------------------------------------------------------------------------
# Isolated database and client fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def test_engine(tmp_path: Path) -> Engine:
    """Create a disposable file-backed SQLite engine with foreign keys enabled."""
    database_path = tmp_path / "test_tickets.db"
    engine = create_engine(
        f"sqlite+pysqlite:///{database_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)

    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1

    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def session_factory(test_engine: Engine) -> sessionmaker[Session]:
    """Bind a session factory to the isolated test engine."""
    return sessionmaker(bind=test_engine, autocommit=False, autoflush=False)


@pytest.fixture()
def client(session_factory: sessionmaker[Session]) -> TestClient:
    """Return a TestClient whose database dependency points at the test engine."""

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture()
def ticket_set(client: TestClient) -> list[dict]:
    """Create a deterministic mix of tickets for pagination and filter tests."""
    reporter = create_user(client)
    specs = [
        ("First open ticket", "open", "high"),
        ("Second open ticket", "open", "low"),
        ("Third in-progress ticket", "in_progress", "high"),
        ("Fourth resolved ticket", "resolved", "medium"),
        ("Fifth closed ticket", "closed", "low"),
    ]

    tickets = []
    for title, status, priority in specs:
        tickets.append(
            create_ticket(
                client,
                reporter["id"],
                title=title,
                description=f"Description for {title}.",
                status=status,
                priority=priority,
            )
        )
    return tickets


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


def test_health(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


def test_create_user_returns_201_and_lowercases_email(client: TestClient) -> None:
    response = client.post(
        "/users",
        json={
            "name": "Ada Example",
            "email": "  Ada@Example.COM  ",
            "role": "agent",
        },
    )

    assert response.status_code == 201
    user = response.json()
    assert user["id"] == 1
    assert user["name"] == "Ada Example"
    assert user["email"] == "ada@example.com"
    assert user["role"] == "agent"
    assert_utc_datetime(user["created_at"])


def test_create_user_duplicate_email_returns_409_problem_details(
    client: TestClient,
) -> None:
    create_user(client, email="ada@example.com")

    response = client.post(
        "/users",
        json={"name": "Ada Again", "email": "ADA@EXAMPLE.COM"},
    )

    problem = assert_problem_details(
        response,
        status_code=409,
        problem_type="email-conflict",
        instance="/users",
        title="Email Conflict",
        detail_contains="ada@example.com",
    )
    assert problem["detail"] == (
        "A user with email 'ada@example.com' already exists."
    )


def test_create_user_invalid_payload_returns_422_with_errors(
    client: TestClient,
) -> None:
    response = client.post(
        "/users",
        json={"name": "A", "email": "not-an-email"},
    )

    problem = assert_validation_problem(response, instance="/users")
    fields = {error["field"] for error in problem["errors"]}
    assert {"name", "email"} <= fields


def test_list_users_pagination_reports_total_before_slicing(
    client: TestClient,
) -> None:
    users = [
        create_user(
            client,
            name=f"User {index}",
            email=f"user{index}@example.com",
        )
        for index in range(1, 6)
    ]

    response = client.get("/users")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 5
    assert body["limit"] == 10
    assert body["offset"] == 0
    assert [item["id"] for item in body["items"]] == [
        user["id"] for user in users
    ]

    response = client.get("/users", params={"limit": 2, "offset": 1})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 5
    assert body["limit"] == 2
    assert body["offset"] == 1
    assert [item["id"] for item in body["items"]] == [
        users[1]["id"],
        users[2]["id"],
    ]


def test_list_users_invalid_pagination_returns_422(client: TestClient) -> None:
    response = client.get("/users", params={"limit": 0, "offset": -1})

    problem = assert_validation_problem(response, instance="/users")
    fields = {error["field"] for error in problem["errors"]}
    assert {"limit", "offset"} <= fields


# ---------------------------------------------------------------------------
# Tickets: create
# ---------------------------------------------------------------------------


def test_create_ticket_returns_201_with_defaults(client: TestClient) -> None:
    reporter = create_user(client)

    response = client.post(
        "/tickets",
        json={
            "title": "Cannot reset password",
            "description": "The reset link in the email expires immediately.",
            "reporter_id": reporter["id"],
        },
    )

    assert response.status_code == 201
    ticket = response.json()
    assert ticket["title"] == "Cannot reset password"
    assert ticket["description"] == (
        "The reset link in the email expires immediately."
    )
    assert ticket["status"] == "open"
    assert ticket["priority"] == "medium"
    assert ticket["reporter_id"] == reporter["id"]
    assert_utc_datetime(ticket["created_at"])
    assert_utc_datetime(ticket["updated_at"])


def test_create_ticket_accepts_explicit_status_and_priority(
    client: TestClient,
) -> None:
    reporter = create_user(client)

    ticket = create_ticket(
        client,
        reporter["id"],
        title="Urgent production outage",
        status="in_progress",
        priority="critical",
    )

    assert ticket["status"] == "in_progress"
    assert ticket["priority"] == "critical"


def test_create_ticket_missing_reporter_returns_404_problem_details(
    client: TestClient,
) -> None:
    response = client.post(
        "/tickets",
        json={
            "title": "Cannot reset password",
            "description": "The reset link in the email expires immediately.",
            "reporter_id": 99999,
        },
    )

    assert_problem_details(
        response,
        status_code=404,
        problem_type="user-not-found",
        instance="/tickets",
        title="User Not Found",
        detail_contains="User with id 99999 does not exist.",
    )


def test_create_ticket_invalid_payload_returns_422_with_errors(
    client: TestClient,
) -> None:
    response = client.post(
        "/tickets",
        json={
            "title": "ab",
            "description": "",
            "status": "unknown",
            "priority": "urgent",
            "reporter_id": 0,
        },
    )

    problem = assert_validation_problem(response, instance="/tickets")
    fields = {error["field"] for error in problem["errors"]}
    assert {"title", "description", "status", "priority", "reporter_id"} <= fields


# ---------------------------------------------------------------------------
# Tickets: list, pagination, and filtering
# ---------------------------------------------------------------------------


def test_list_tickets_pagination_reports_total_before_slicing(
    client: TestClient,
    ticket_set: list[dict],
) -> None:
    response = client.get("/tickets", params={"limit": 2, "offset": 1})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 5
    assert body["limit"] == 2
    assert body["offset"] == 1
    assert [item["id"] for item in body["items"]] == [
        ticket_set[1]["id"],
        ticket_set[2]["id"],
    ]


def test_list_tickets_filters_by_status(
    client: TestClient,
    ticket_set: list[dict],
) -> None:
    response = client.get("/tickets", params={"status": "open"})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert [item["id"] for item in body["items"]] == [
        ticket_set[0]["id"],
        ticket_set[1]["id"],
    ]
    assert {item["status"] for item in body["items"]} == {"open"}

    paged = client.get(
        "/tickets",
        params={"status": "open", "limit": 1, "offset": 1},
    )
    assert paged.status_code == 200
    paged_body = paged.json()
    assert paged_body["total"] == 2
    assert [item["id"] for item in paged_body["items"]] == [ticket_set[1]["id"]]


def test_list_tickets_filters_by_priority(
    client: TestClient,
    ticket_set: list[dict],
) -> None:
    response = client.get("/tickets", params={"priority": "high"})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert [item["id"] for item in body["items"]] == [
        ticket_set[0]["id"],
        ticket_set[2]["id"],
    ]
    assert {item["priority"] for item in body["items"]} == {"high"}


def test_list_tickets_combines_status_and_priority_filters(
    client: TestClient,
    ticket_set: list[dict],
) -> None:
    response = client.get(
        "/tickets",
        params={"status": "open", "priority": "high"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [ticket_set[0]["id"]]
    assert body["items"][0]["status"] == "open"
    assert body["items"][0]["priority"] == "high"


def test_list_tickets_rejects_invalid_filter_values(client: TestClient) -> None:
    response = client.get(
        "/tickets",
        params={"status": "unknown", "priority": "urgent"},
    )

    problem = assert_validation_problem(response, instance="/tickets")
    fields = {error["field"] for error in problem["errors"]}
    assert {"status", "priority"} <= fields


# ---------------------------------------------------------------------------
# Tickets: detail
# ---------------------------------------------------------------------------


def test_get_ticket_detail_includes_reporter_and_ordered_comments(
    client: TestClient,
) -> None:
    reporter = create_user(client, name="Ada Example", email="ada@example.com")
    author = create_user(
        client,
        name="Grace Example",
        email="grace@example.com",
        role="agent",
    )
    ticket = create_ticket(client, reporter["id"])

    first = create_comment(
        client,
        ticket["id"],
        author["id"],
        body="First comment",
    )
    second = create_comment(
        client,
        ticket["id"],
        reporter["id"],
        body="Second comment",
    )
    third = create_comment(
        client,
        ticket["id"],
        author["id"],
        body="Third comment",
    )

    response = client.get(f"/tickets/{ticket['id']}")

    assert response.status_code == 200
    detail = response.json()
    assert detail["id"] == ticket["id"]
    assert detail["reporter"]["id"] == reporter["id"]
    assert detail["reporter"]["email"] == "ada@example.com"
    assert detail["reporter"]["role"] == "requester"
    assert [comment["id"] for comment in detail["comments"]] == [
        first["id"],
        second["id"],
        third["id"],
    ]
    assert [comment["body"] for comment in detail["comments"]] == [
        "First comment",
        "Second comment",
        "Third comment",
    ]


def test_get_ticket_missing_returns_404_problem_details(client: TestClient) -> None:
    response = client.get("/tickets/99999")

    assert_problem_details(
        response,
        status_code=404,
        problem_type="ticket-not-found",
        instance="/tickets/99999",
        title="Ticket Not Found",
        detail_contains="Ticket with id 99999 does not exist.",
    )


# ---------------------------------------------------------------------------
# Tickets: partial update
# ---------------------------------------------------------------------------


def test_patch_ticket_preserves_untouched_fields(client: TestClient) -> None:
    reporter = create_user(client)
    ticket = create_ticket(
        client,
        reporter["id"],
        title="Original title",
        description="Original description.",
        status="open",
        priority="low",
    )

    response = client.patch(
        f"/tickets/{ticket['id']}",
        json={"priority": "critical"},
    )

    assert response.status_code == 200
    updated = response.json()
    assert updated["priority"] == "critical"
    assert updated["title"] == ticket["title"]
    assert updated["description"] == ticket["description"]
    assert updated["status"] == ticket["status"]
    assert updated["reporter_id"] == ticket["reporter_id"]
    assert updated["created_at"] == ticket["created_at"]
    assert assert_utc_datetime(updated["updated_at"]) >= assert_utc_datetime(
        ticket["updated_at"]
    )

    second = client.patch(
        f"/tickets/{ticket['id']}",
        json={"status": "resolved"},
    )
    assert second.status_code == 200
    second_body = second.json()
    assert second_body["status"] == "resolved"
    assert second_body["priority"] == "critical"
    assert second_body["title"] == ticket["title"]
    assert second_body["description"] == ticket["description"]


def test_patch_ticket_missing_returns_404_problem_details(
    client: TestClient,
) -> None:
    response = client.patch("/tickets/99999", json={"status": "closed"})

    assert_problem_details(
        response,
        status_code=404,
        problem_type="ticket-not-found",
        instance="/tickets/99999",
        title="Ticket Not Found",
    )


def test_patch_ticket_invalid_payload_returns_422_with_errors(
    client: TestClient,
) -> None:
    reporter = create_user(client)
    ticket = create_ticket(client, reporter["id"])

    response = client.patch(
        f"/tickets/{ticket['id']}",
        json={"title": "ab", "status": "unknown"},
    )

    problem = assert_validation_problem(
        response,
        instance=f"/tickets/{ticket['id']}",
    )
    fields = {error["field"] for error in problem["errors"]}
    assert {"title", "status"} <= fields


# ---------------------------------------------------------------------------
# Comments
# ---------------------------------------------------------------------------


def test_create_comment_returns_201(client: TestClient) -> None:
    reporter = create_user(client)
    author = create_user(
        client,
        name="Grace Example",
        email="grace@example.com",
        role="agent",
    )
    ticket = create_ticket(client, reporter["id"])

    response = client.post(
        f"/tickets/{ticket['id']}/comments",
        json={"author_id": author["id"], "body": "Thanks for the report."},
    )

    assert response.status_code == 201
    comment = response.json()
    assert comment["ticket_id"] == ticket["id"]
    assert comment["author_id"] == author["id"]
    assert comment["body"] == "Thanks for the report."
    assert_utc_datetime(comment["created_at"])


def test_create_comment_missing_ticket_returns_404_problem_details(
    client: TestClient,
) -> None:
    author = create_user(client)

    response = client.post(
        "/tickets/99999/comments",
        json={"author_id": author["id"], "body": "Comment on nothing."},
    )

    assert_problem_details(
        response,
        status_code=404,
        problem_type="ticket-not-found",
        instance="/tickets/99999/comments",
        title="Ticket Not Found",
        detail_contains="Ticket with id 99999 does not exist.",
    )


def test_create_comment_missing_author_returns_404_problem_details(
    client: TestClient,
) -> None:
    reporter = create_user(client)
    ticket = create_ticket(client, reporter["id"])

    response = client.post(
        f"/tickets/{ticket['id']}/comments",
        json={"author_id": 99999, "body": "Who wrote this?"},
    )

    assert_problem_details(
        response,
        status_code=404,
        problem_type="user-not-found",
        instance=f"/tickets/{ticket['id']}/comments",
        title="User Not Found",
        detail_contains="User with id 99999 does not exist.",
    )


def test_create_comment_empty_body_returns_422_with_errors(
    client: TestClient,
) -> None:
    reporter = create_user(client)
    ticket = create_ticket(client, reporter["id"])

    response = client.post(
        f"/tickets/{ticket['id']}/comments",
        json={"author_id": reporter["id"], "body": ""},
    )

    problem = assert_validation_problem(
        response,
        instance=f"/tickets/{ticket['id']}/comments",
    )
    fields = {error["field"] for error in problem["errors"]}
    assert "body" in fields


def test_list_comments_pagination_reports_total_before_slicing(
    client: TestClient,
) -> None:
    reporter = create_user(client)
    ticket = create_ticket(client, reporter["id"])
    comments = [
        create_comment(
            client,
            ticket["id"],
            reporter["id"],
            body=f"Comment {index}",
        )
        for index in range(1, 5)
    ]

    response = client.get(f"/tickets/{ticket['id']}/comments")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 4
    assert body["limit"] == 10
    assert body["offset"] == 0
    assert [item["id"] for item in body["items"]] == [
        comment["id"] for comment in comments
    ]

    response = client.get(
        f"/tickets/{ticket['id']}/comments",
        params={"limit": 2, "offset": 1},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 4
    assert body["limit"] == 2
    assert body["offset"] == 1
    assert [item["id"] for item in body["items"]] == [
        comments[1]["id"],
        comments[2]["id"],
    ]


def test_list_comments_missing_ticket_returns_404_problem_details(
    client: TestClient,
) -> None:
    response = client.get("/tickets/99999/comments")

    assert_problem_details(
        response,
        status_code=404,
        problem_type="ticket-not-found",
        instance="/tickets/99999/comments",
        title="Ticket Not Found",
        detail_contains="Ticket with id 99999 does not exist.",
    )


# ---------------------------------------------------------------------------
# Tickets: delete and cascade
# ---------------------------------------------------------------------------


def test_delete_ticket_returns_empty_204_and_cascades_comments(
    client: TestClient,
    session_factory: sessionmaker[Session],
) -> None:
    reporter = create_user(client)
    author = create_user(
        client,
        name="Grace Example",
        email="grace@example.com",
        role="agent",
    )
    ticket = create_ticket(client, reporter["id"])
    for index in range(1, 4):
        create_comment(
            client,
            ticket["id"],
            author["id"],
            body=f"Comment {index}",
        )

    with session_factory() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(Comment)
                .where(Comment.ticket_id == ticket["id"])
            )
            == 3
        )

    response = client.delete(f"/tickets/{ticket['id']}")

    assert response.status_code == 204
    assert response.content == b""

    with session_factory() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(Comment)
                .where(Comment.ticket_id == ticket["id"])
            )
            == 0
        )
        assert db.get(Ticket, ticket["id"]) is None

    assert client.get(f"/tickets/{ticket['id']}").status_code == 404
    assert client.get(f"/tickets/{ticket['id']}/comments").status_code == 404

    missing = client.delete(f"/tickets/{ticket['id']}")
    assert_problem_details(
        missing,
        status_code=404,
        problem_type="ticket-not-found",
        instance=f"/tickets/{ticket['id']}",
        title="Ticket Not Found",
    )


# ---------------------------------------------------------------------------
# Timestamp serialization
# ---------------------------------------------------------------------------


def test_response_timestamps_include_explicit_utc_offset(
    client: TestClient,
) -> None:
    reporter = create_user(client)
    ticket = create_ticket(client, reporter["id"])
    comment = create_comment(client, ticket["id"], reporter["id"])

    users_response = client.get("/users")
    tickets_response = client.get("/tickets")
    detail_response = client.get(f"/tickets/{ticket['id']}")
    comments_response = client.get(f"/tickets/{ticket['id']}/comments")
    patch_response = client.patch(
        f"/tickets/{ticket['id']}",
        json={"status": "resolved"},
    )
    for response in (
        users_response,
        tickets_response,
        detail_response,
        comments_response,
        patch_response,
    ):
        assert response.status_code == 200, response.text

    users = users_response.json()
    tickets = tickets_response.json()
    detail = detail_response.json()
    comments = comments_response.json()
    patched = patch_response.json()

    assert_utc_datetime(reporter["created_at"])
    assert_utc_datetime(users["items"][0]["created_at"])

    for ticket_body in (ticket, tickets["items"][0], detail, patched):
        assert_utc_datetime(ticket_body["created_at"])
        assert_utc_datetime(ticket_body["updated_at"])

    assert_utc_datetime(comment["created_at"])
    assert_utc_datetime(comments["items"][0]["created_at"])
    assert_utc_datetime(detail["comments"][0]["created_at"])
    assert_utc_datetime(detail["reporter"]["created_at"])


# ---------------------------------------------------------------------------
# Alembic migrations
# ---------------------------------------------------------------------------


def test_alembic_migrations_create_expected_tables(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    alembic_config = Config(str(project_root / "alembic.ini"))
    database_path = tmp_path / "migration_smoke.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    alembic_config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(alembic_config, "head")

    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            table_names = set(inspect(connection).get_table_names())
    finally:
        engine.dispose()

    assert {"users", "tickets", "comments"} <= table_names


# ---------------------------------------------------------------------------
# Seed idempotency
# ---------------------------------------------------------------------------


def test_seed_is_idempotent(
    client: TestClient,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Point the seeder at the isolated test engine before it opens any session.
    monkeypatch.setattr(seed_module, "SessionLocal", session_factory)

    first_run = seed_module.seed()
    assert first_run == {"users": 4, "tickets": 8, "comments": 6}

    second_run = seed_module.seed()
    assert second_run == {"users": 0, "tickets": 0, "comments": 0}

    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(User)) == 4
        assert db.scalar(select(func.count()).select_from(Ticket)) == 8
        assert db.scalar(select(func.count()).select_from(Comment)) == 6

    users = client.get("/users", params={"limit": 100}).json()
    assert users["total"] == 4

    tickets = client.get("/tickets", params={"limit": 100}).json()
    assert tickets["total"] == 8
