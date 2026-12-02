"""Idempotent synthetic data seeder for the Ticket API."""

from __future__ import annotations

from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import Comment, Ticket, User


class UserSeed(TypedDict):
    """Synthetic user fixture."""

    name: str
    email: str
    role: str


class TicketSeed(TypedDict):
    """Synthetic ticket fixture."""

    title: str
    description: str
    status: str
    priority: str
    reporter_email: str


class CommentSeed(TypedDict):
    """Synthetic comment fixture."""

    ticket_title: str
    author_email: str
    body: str


USERS: list[UserSeed] = [
    {"name": "Ada Example", "email": "ada@example.com", "role": "requester"},
    {"name": "Grace Example", "email": "grace@example.com", "role": "agent"},
    {"name": "Alan Example", "email": "alan@example.com", "role": "agent"},
    {"name": "Linus Example", "email": "linus@example.com", "role": "requester"},
]

TICKETS: list[TicketSeed] = [
    {
        "title": "Cannot reset password",
        "description": "The reset link in the email expires immediately.",
        "status": "open",
        "priority": "critical",
        "reporter_email": "ada@example.com",
    },
    {
        "title": "Invoice PDF is blank",
        "description": "Downloaded invoices are blank on the second page.",
        "status": "in_progress",
        "priority": "high",
        "reporter_email": "ada@example.com",
    },
    {
        "title": "Feature request: dark mode",
        "description": "Please add a dark theme to the account settings page.",
        "status": "open",
        "priority": "low",
        "reporter_email": "grace@example.com",
    },
    {
        "title": "Login page times out",
        "description": "The login page spins forever behind the corporate proxy.",
        "status": "resolved",
        "priority": "medium",
        "reporter_email": "alan@example.com",
    },
    {
        "title": "Duplicate email notifications",
        "description": "Every ticket update sends two nearly identical emails.",
        "status": "closed",
        "priority": "low",
        "reporter_email": "linus@example.com",
    },
    {
        "title": "Export fails for large datasets",
        "description": "CSV export fails when the result exceeds 50,000 rows.",
        "status": "in_progress",
        "priority": "critical",
        "reporter_email": "linus@example.com",
    },
    {
        "title": "Typo on settings page",
        "description": "The billing section header reads 'Biling' instead of 'Billing'.",
        "status": "resolved",
        "priority": "low",
        "reporter_email": "ada@example.com",
    },
    {
        "title": "Mobile app crashes on launch",
        "description": "The Android app closes immediately after the splash screen.",
        "status": "open",
        "priority": "high",
        "reporter_email": "grace@example.com",
    },
]

COMMENTS: list[CommentSeed] = [
    {
        "ticket_title": "Cannot reset password",
        "author_email": "grace@example.com",
        "body": "Thanks for reporting this. Could you confirm which email provider you use?",
    },
    {
        "ticket_title": "Cannot reset password",
        "author_email": "ada@example.com",
        "body": "It is a corporate Exchange account with link scanning enabled.",
    },
    {
        "ticket_title": "Invoice PDF is blank",
        "author_email": "alan@example.com",
        "body": "I can reproduce this with invoices that have more than one page.",
    },
    {
        "ticket_title": "Feature request: dark mode",
        "author_email": "grace@example.com",
        "body": "Adding this to the backlog for the next design review.",
    },
    {
        "ticket_title": "Export fails for large datasets",
        "author_email": "linus@example.com",
        "body": "The failure appears to happen while streaming the response.",
    },
    {
        "ticket_title": "Mobile app crashes on launch",
        "author_email": "alan@example.com",
        "body": "The crash logs point to a missing configuration value.",
    },
]


def _get_or_create_user(db: Session, spec: UserSeed) -> tuple[User, bool]:
    """Return the seeded user, creating it only when it is absent."""
    user = db.scalar(select(User).where(User.email == spec["email"]))
    if user is not None:
        return user, False

    user = User(name=spec["name"], email=spec["email"], role=spec["role"])
    db.add(user)
    db.flush()
    return user, True


def _get_or_create_ticket(
    db: Session, spec: TicketSeed, reporter: User
) -> tuple[Ticket, bool]:
    """Return the seeded ticket, creating it only when it is absent."""
    ticket = db.scalar(
        select(Ticket).where(
            Ticket.title == spec["title"],
            Ticket.reporter_id == reporter.id,
        )
    )
    if ticket is not None:
        return ticket, False

    ticket = Ticket(
        title=spec["title"],
        description=spec["description"],
        status=spec["status"],
        priority=spec["priority"],
        reporter_id=reporter.id,
    )
    db.add(ticket)
    db.flush()
    return ticket, True


def _get_or_create_comment(
    db: Session, spec: CommentSeed, ticket: Ticket, author: User
) -> tuple[Comment, bool]:
    """Return the seeded comment, creating it only when it is absent."""
    comment = db.scalar(
        select(Comment).where(
            Comment.ticket_id == ticket.id,
            Comment.author_id == author.id,
            Comment.body == spec["body"],
        )
    )
    if comment is not None:
        return comment, False

    comment = Comment(
        ticket_id=ticket.id,
        author_id=author.id,
        body=spec["body"],
    )
    db.add(comment)
    db.flush()
    return comment, True


def seed() -> dict[str, int]:
    """Populate synthetic data and return per-entity creation counts."""
    counts = {"users": 0, "tickets": 0, "comments": 0}

    with SessionLocal() as db:
        users: dict[str, User] = {}
        for user_spec in USERS:
            user, created = _get_or_create_user(db, user_spec)
            users[user_spec["email"]] = user
            counts["users"] += int(created)

        tickets: dict[str, Ticket] = {}
        for ticket_spec in TICKETS:
            reporter = users[ticket_spec["reporter_email"]]
            ticket, created = _get_or_create_ticket(db, ticket_spec, reporter)
            tickets[ticket_spec["title"]] = ticket
            counts["tickets"] += int(created)

        for comment_spec in COMMENTS:
            ticket = tickets[comment_spec["ticket_title"]]
            author = users[comment_spec["author_email"]]
            _, created = _get_or_create_comment(
                db, comment_spec, ticket, author
            )
            counts["comments"] += int(created)

        db.commit()

    return counts


def main() -> None:
    """Run the seeder and report what was created."""
    counts = seed()
    print(
        "Seed complete: "
        f"{counts['users']} users, {counts['tickets']} tickets, and "
        f"{counts['comments']} comments created."
    )


if __name__ == "__main__":
    main()
