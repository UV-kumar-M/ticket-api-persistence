"""FastAPI application implementing the Ticket API contract in ``SPEC.md``."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, FastAPI, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.database import get_db
from app.exceptions import (
    DuplicateEmailError,
    TicketNotFoundError,
    UserNotFoundError,
    duplicate_email_handler,
    http_exception_handler,
    ticket_not_found_handler,
    unhandled_exception_handler,
    user_not_found_handler,
    validation_exception_handler,
)
from app.models import Comment, Ticket, User, utc_now
from app.schemas import (
    CommentCreate,
    CommentListResponse,
    CommentResponse,
    HealthResponse,
    TicketCreate,
    TicketDetailResponse,
    TicketListResponse,
    TicketPatch,
    TicketPriority,
    TicketResponse,
    TicketStatus,
    UserCreate,
    UserListResponse,
    UserResponse,
)

app = FastAPI(
    title="Ticket API with Persistence",
    version="0.1.0",
    description=(
        "A persistent REST API for managing support tickets, users, and comments."
    ),
    servers=[{"url": "http://127.0.0.1:8000", "description": "Local development server"}],
    openapi_tags=[
        {"name": "Health", "description": "Service health checks."},
        {"name": "Users", "description": "Support ticket requesters and agents."},
        {"name": "Tickets", "description": "Support tickets and their lifecycle."},
        {"name": "Comments", "description": "Threaded comments on tickets."},
    ],
)

app.add_exception_handler(UserNotFoundError, user_not_found_handler)
app.add_exception_handler(DuplicateEmailError, duplicate_email_handler)
app.add_exception_handler(TicketNotFoundError, ticket_not_found_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)


@app.middleware("http")
async def catch_unhandled_exceptions(request: Request, call_next):
    """Guarantee a Problem Details body even for unexpected route failures."""
    try:
        return await call_next(request)
    except Exception as exc:  # noqa: BLE001 - converted to a generic 500 response
        return await unhandled_exception_handler(request, exc)


DbSession = Annotated[Session, Depends(get_db)]
TicketId = Annotated[int, Path(ge=1, description="Ticket primary key.")]
Limit = Annotated[int, Query(ge=1, le=100, description="Maximum number of items to return.")]
Offset = Annotated[
    int,
    Query(
        ge=0,
        description="Number of items to skip before collecting the result page.",
    ),
]
StatusFilter = Annotated[
    TicketStatus | None, Query(description="Filter tickets by status.")
]
PriorityFilter = Annotated[
    TicketPriority | None, Query(description="Filter tickets by priority.")
]


def _get_user_or_404(db: Session, user_id: int) -> User:
    """Return a user or raise ``UserNotFoundError``."""
    user = db.get(User, user_id)
    if user is None:
        raise UserNotFoundError(user_id)
    return user


def _get_ticket_or_404(db: Session, ticket_id: int) -> Ticket:
    """Return a ticket or raise ``TicketNotFoundError``."""
    ticket = db.get(Ticket, ticket_id)
    if ticket is None:
        raise TicketNotFoundError(ticket_id)
    return ticket


@app.get(
    "/health",
    response_model=HealthResponse,
    tags=["Health"],
    summary="Health check",
    description="Returns a simple liveness response.",
)
def get_health() -> HealthResponse:
    """Return a liveness response."""
    return HealthResponse()


@app.post(
    "/users",
    response_model=UserResponse,
    status_code=201,
    tags=["Users"],
    summary="Create a user",
    description=(
        "Creates a user. Emails are stored lowercased and must be unique "
        "across users."
    ),
)
def create_user(payload: UserCreate, db: DbSession) -> User:
    """Create a user, rejecting duplicate emails."""
    existing = db.scalar(select(User).where(User.email == payload.email))
    if existing is not None:
        raise DuplicateEmailError(payload.email)

    user = User(
        name=payload.name,
        email=payload.email,
        role=payload.role.value,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise DuplicateEmailError(payload.email) from exc
    db.refresh(user)
    return user


@app.get(
    "/users",
    response_model=UserListResponse,
    tags=["Users"],
    summary="List users",
    description="Returns a paginated list of users.",
)
def list_users(db: DbSession, limit: Limit = 10, offset: Offset = 0) -> UserListResponse:
    """Return a page of users along with the pre-pagination total."""
    total = db.scalar(select(func.count()).select_from(User)) or 0
    users = db.scalars(
        select(User).order_by(User.id).limit(limit).offset(offset)
    ).all()
    return UserListResponse(
        items=list(users),
        total=total,
        limit=limit,
        offset=offset,
    )


@app.post(
    "/tickets",
    response_model=TicketResponse,
    status_code=201,
    tags=["Tickets"],
    summary="Create a ticket",
    description=(
        "Creates a ticket for an existing reporter. `status` defaults to `open` "
        "and `priority` defaults to `medium` when omitted."
    ),
)
def create_ticket(payload: TicketCreate, db: DbSession) -> Ticket:
    """Create a ticket for an existing reporter."""
    _get_user_or_404(db, payload.reporter_id)

    ticket = Ticket(
        title=payload.title,
        description=payload.description,
        status=payload.status.value,
        priority=payload.priority.value,
        reporter_id=payload.reporter_id,
    )
    db.add(ticket)
    db.commit()
    db.refresh(ticket)
    return ticket


@app.get(
    "/tickets",
    response_model=TicketListResponse,
    tags=["Tickets"],
    summary="List tickets",
    description=(
        "Returns a paginated list of tickets, optionally filtered by status and "
        "priority. `total` reflects the filtered count before `limit`/`offset` "
        "are applied."
    ),
)
def list_tickets(
    db: DbSession,
    status: StatusFilter = None,
    priority: PriorityFilter = None,
    limit: Limit = 10,
    offset: Offset = 0,
) -> TicketListResponse:
    """Return a filtered page of tickets with the pre-pagination total."""
    conditions = []
    if status is not None:
        conditions.append(Ticket.status == status.value)
    if priority is not None:
        conditions.append(Ticket.priority == priority.value)

    total = (
        db.scalar(select(func.count()).select_from(Ticket).where(*conditions)) or 0
    )
    tickets = db.scalars(
        select(Ticket)
        .where(*conditions)
        .order_by(Ticket.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return TicketListResponse(
        items=list(tickets),
        total=total,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/tickets/{ticket_id}",
    response_model=TicketDetailResponse,
    tags=["Tickets"],
    summary="Get a ticket",
    description=(
        "Returns a ticket with its reporter and comments ordered by `created_at` "
        "ascending."
    ),
)
def get_ticket(ticket_id: TicketId, db: DbSession) -> TicketDetailResponse:
    """Return a single ticket with its reporter and comments."""
    ticket = _get_ticket_or_404(db, ticket_id)
    comments = db.scalars(
        select(Comment)
        .where(Comment.ticket_id == ticket.id)
        .order_by(Comment.created_at, Comment.id)
    ).all()
    return TicketDetailResponse(
        **TicketResponse.model_validate(ticket).model_dump(),
        reporter=UserResponse.model_validate(ticket.reporter),
        comments=[CommentResponse.model_validate(comment) for comment in comments],
    )


@app.patch(
    "/tickets/{ticket_id}",
    response_model=TicketResponse,
    tags=["Tickets"],
    summary="Update a ticket",
    description=(
        "Partially updates a ticket. Only fields present in the request body are "
        "applied; omitted fields are left unchanged. `updated_at` is refreshed."
    ),
)
def update_ticket(
    ticket_id: TicketId, payload: TicketPatch, db: DbSession
) -> Ticket:
    """Apply a partial update to an existing ticket."""
    ticket = _get_ticket_or_404(db, ticket_id)

    updates = payload.model_dump(exclude_unset=True, mode="json")
    for field_name, value in updates.items():
        setattr(ticket, field_name, value)
    ticket.updated_at = utc_now()

    db.add(ticket)
    db.commit()
    db.refresh(ticket)
    return ticket


@app.delete(
    "/tickets/{ticket_id}",
    status_code=204,
    tags=["Tickets"],
    summary="Delete a ticket",
    description=(
        "Deletes a ticket and cascades the deletion to its comments. Returns an "
        "empty body."
    ),
)
def delete_ticket(ticket_id: TicketId, db: DbSession) -> Response:
    """Delete a ticket and its comments."""
    ticket = _get_ticket_or_404(db, ticket_id)
    db.delete(ticket)
    db.commit()
    return Response(status_code=204)


@app.post(
    "/tickets/{ticket_id}/comments",
    response_model=CommentResponse,
    status_code=201,
    tags=["Comments"],
    summary="Create a comment",
    description=(
        "Adds a comment to an existing ticket on behalf of an existing author."
    ),
)
def create_comment(
    ticket_id: TicketId, payload: CommentCreate, db: DbSession
) -> Comment:
    """Create a comment on an existing ticket."""
    _get_ticket_or_404(db, ticket_id)
    _get_user_or_404(db, payload.author_id)

    comment = Comment(
        ticket_id=ticket_id,
        author_id=payload.author_id,
        body=payload.body,
    )
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return comment


@app.get(
    "/tickets/{ticket_id}/comments",
    response_model=CommentListResponse,
    tags=["Comments"],
    summary="List ticket comments",
    description=(
        "Returns a paginated list of a ticket's comments ordered by `created_at` "
        "ascending. `total` reflects the count before `limit`/`offset` are applied."
    ),
)
def list_comments(
    ticket_id: TicketId,
    db: DbSession,
    limit: Limit = 10,
    offset: Offset = 0,
) -> CommentListResponse:
    """Return a page of a ticket's comments with the pre-pagination total."""
    _get_ticket_or_404(db, ticket_id)

    total = (
        db.scalar(
            select(func.count())
            .select_from(Comment)
            .where(Comment.ticket_id == ticket_id)
        )
        or 0
    )
    comments = db.scalars(
        select(Comment)
        .where(Comment.ticket_id == ticket_id)
        .order_by(Comment.created_at, Comment.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return CommentListResponse(
        items=list(comments),
        total=total,
        limit=limit,
        offset=offset,
    )
