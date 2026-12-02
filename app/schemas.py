"""Pydantic v2 enums, request/response schemas, and pagination wrappers."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _ensure_utc(dt: datetime) -> datetime:
    """Attach UTC to naive datetimes so JSON responses carry an explicit offset."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


UTCDatetime = Annotated[datetime, AfterValidator(_ensure_utc)]


class UserRole(str, Enum):
    """Role assigned to a user."""

    REQUESTER = "requester"
    AGENT = "agent"


class TicketStatus(str, Enum):
    """Lifecycle status of a ticket."""

    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    CLOSED = "closed"


class TicketPriority(str, Enum):
    """Priority of a ticket."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class HealthResponse(BaseModel):
    """Liveness response returned by ``GET /health``."""

    status: Literal["ok"] = "ok"


class PaginatedResponse[T](BaseModel):
    """Generic pagination envelope used by all list endpoints."""

    items: list[T]
    total: Annotated[
        int, Field(ge=0, description="Total number of matching records.")
    ]
    limit: Annotated[int, Field(ge=1, le=100)]
    offset: Annotated[int, Field(ge=0)]


class UserCreate(BaseModel):
    """Payload for creating a user."""

    name: Annotated[str, Field(min_length=2, max_length=100, examples=["Ada Lovelace"])]
    email: Annotated[str, Field(max_length=255, examples=["ada@example.com"])]
    role: UserRole = UserRole.REQUESTER

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        """Lowercase and validate the email address."""
        normalized = value.strip().lower()
        if not _EMAIL_PATTERN.match(normalized):
            raise ValueError("value is not a valid email address")
        return normalized


class UserResponse(BaseModel):
    """A user as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    role: UserRole
    created_at: UTCDatetime


class TicketCreate(BaseModel):
    """Payload for creating a ticket."""

    title: Annotated[
        str, Field(min_length=3, max_length=120, examples=["Cannot reset my password"])
    ]
    description: Annotated[
        str,
        Field(
            min_length=1,
            max_length=2000,
            examples=["The reset link in the email expires immediately."],
        ),
    ]
    priority: TicketPriority = TicketPriority.MEDIUM
    status: TicketStatus = TicketStatus.OPEN
    reporter_id: Annotated[int, Field(ge=1, examples=[1])]


class TicketPatch(BaseModel):
    """Partial ticket update; only supplied fields are changed."""

    title: Annotated[str | None, Field(min_length=3, max_length=120)] = None
    description: Annotated[str | None, Field(min_length=1, max_length=2000)] = None
    status: TicketStatus | None = None
    priority: TicketPriority | None = None

    @model_validator(mode="after")
    def reject_explicit_nulls(self) -> TicketPatch:
        """Reject ``null`` for fields that cannot be null in the database."""
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"{field_name} may not be null")
        return self


class TicketResponse(BaseModel):
    """A ticket as returned by list and write endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: str
    status: TicketStatus
    priority: TicketPriority
    reporter_id: int
    created_at: UTCDatetime
    updated_at: UTCDatetime


class CommentCreate(BaseModel):
    """Payload for creating a comment on a ticket."""

    author_id: Annotated[int, Field(ge=1, examples=[2])]
    body: Annotated[
        str,
        Field(
            min_length=1,
            max_length=1000,
            examples=["I can reproduce this consistently."],
        ),
    ]


class CommentResponse(BaseModel):
    """A comment as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    ticket_id: int
    author_id: int
    body: str
    created_at: UTCDatetime


class TicketDetailResponse(TicketResponse):
    """A ticket plus its reporter and comments."""

    reporter: UserResponse
    comments: list[CommentResponse] = Field(
        description="Comments ordered by `created_at` ascending."
    )


class UserListResponse(PaginatedResponse[UserResponse]):
    """Paginated users."""


class TicketListResponse(PaginatedResponse[TicketResponse]):
    """Paginated tickets."""


class CommentListResponse(PaginatedResponse[CommentResponse]):
    """Paginated comments."""
