# AGENTS.md — Ticket API with Persistence

## 1. Project Overview
A persistent, spec-driven REST API for managing support tickets, users, and comments, built with FastAPI, SQLAlchemy 2.0, and Alembic.

## 2. Tech Stack & Layout
- **Runtime**: Python 3.12+, FastAPI, Uvicorn, SQLAlchemy 2.0 (`DeclarativeBase`, `Mapped`, `mapped_column`), Alembic, SQLite (`sqlite:///./tickets.db`), Pydantic v2
- **Testing & Quality**: `pytest`, `httpx`, `ruff`
- **Directory Structure**:
  - `app/__init__.py`
  - `app/database.py` — SQLAlchemy engine, `SessionLocal`, `Base`, `get_db()` dependency
  - `app/models.py` — ORM models (`User`, `Ticket`, `Comment`)
  - `app/schemas.py` — Pydantic v2 request/response schemas, enums, pagination wrapper
  - `app/exceptions.py` — Domain exceptions + RFC 7807 `application/problem+json` handlers
  - `app/main.py` — FastAPI app, routes, exception handler registration
  - `app/seed.py` — Idempotent synthetic data seeder
  - `alembic/` — Migration environment (`render_as_batch=True` for SQLite) & versioned scripts
  - `tests/test_api.py` — Integration tests against an isolated test SQLite DB
  - `openapi.json` — Exported OpenAPI 3.1 contract matching `SPEC.md`
  - `README.md` — Setup, migration, seed, run, and test instructions

## 3. Commands (Windows `.venv`)
- **Run migrations**: `.\.venv\Scripts\python.exe -m alembic upgrade head`
- **Seed synthetic data**: `.\.venv\Scripts\python.exe -m app.seed`
- **Start dev server**: `.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload`
- **Export OpenAPI JSON**: `.\.venv\Scripts\python.exe -c "import json; from app.main import app; open('openapi.json', 'w').write(json.dumps(app.openapi(), indent=2))"`
- **Run integration tests**: `.\.venv\Scripts\python.exe -m pytest -v`
- **Lint & format check**: `.\.venv\Scripts\python.exe -m ruff check .`

## 4. Non-Negotiable Engineering Rules
1. **Spec-First**: `SPEC.md` and `openapi.json` are the contract. Do not add unrequested endpoints or rename fields without updating both.
2. **Zero SQL Injection**: Use SQLAlchemy 2.0 ORM (`select()`, `.where()`, `.limit()`, `.offset()`, `db.get()`) exclusively. Never build SQL strings with f-strings, `%`, or `+`.
3. **Migration Discipline**: Manage all schema changes with Alembic (`alembic revision --autogenerate` + `alembic upgrade head`). Never call `Base.metadata.create_all()` in `app/main.py`. Configure `render_as_batch=True` in `alembic/env.py` for SQLite compatibility.
4. **Consistent Problem Details Errors**: All 404, 409, 422, and 500 errors must return `application/problem+json` with `type`, `title`, `status`, `detail`, and `instance`. Never leak stack traces or internal SQL errors.
5. **Isolated Testing**: Integration tests must override `get_db` to use an isolated test database (e.g., `sqlite:///./test_tickets.db` or `tmp_path`) and clean up afterward—never mutate `tickets.db`.
6. **Synthetic Data Only**: `app/seed.py` must be idempotent (safe to re-run) and use clearly synthetic names/emails (`@example.com`).
7. **Minimal Dependencies**: Do not install extra packages outside `pyproject.toml` without explicit approval.