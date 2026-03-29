"""
Users API
=========
RESTful service demonstrating:
  - Full CRUD with correct HTTP semantics (201 Created, 204 No Content, 404, 409)
  - Pagination and multi-field filtering
  - Pydantic v2 input validation (including EmailStr, regex-constrained enums)
  - SQLAlchemy ORM with PostgreSQL
  - Prometheus metrics via prometheus-fastapi-instrumentator
  - Structured logging with request context
  - OpenAPI/Swagger docs at /docs and /redoc
"""
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel, EmailStr, Field
from pydantic_settings import BaseSettings
from sqlalchemy import Column, DateTime, Integer, String, Text, create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# ── Configuration ──────────────────────────────────────────────────────────────

class Settings(BaseSettings):
    database_url: str = "postgresql://apiuser:changeme@postgres:5432/apidb"
    api_version: str = "1.0.0"

    class Config:
        env_file = ".env"
        env_prefix = "USERS_"


settings = Settings()

# ── Logging ────────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
)
logger = logging.getLogger("users-api")

# ── Database ───────────────────────────────────────────────────────────────────

engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=5)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    email = Column(String(200), unique=True, nullable=False, index=True)
    role = Column(String(50), default="viewer", nullable=False)
    department = Column(String(100), nullable=True)
    bio = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Startup / Shutdown ─────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if db.query(User).count() == 0:
            seed = [
                User(name="Alice Admin", email="alice@example.com", role="admin", department="Engineering", bio="Platform lead"),
                User(name="Bob Editor", email="bob@example.com", role="editor", department="Marketing", bio="Content manager"),
                User(name="Carol Viewer", email="carol@example.com", role="viewer", department="Sales", bio="Account executive"),
                User(name="Dan Dev", email="dan@example.com", role="editor", department="Engineering", bio="Backend engineer"),
                User(name="Eve Analyst", email="eve@example.com", role="viewer", department="Data", bio="Data analyst"),
            ]
            db.add_all(seed)
            db.commit()
            logger.info("Seeded %d initial users", len(seed))
    finally:
        db.close()
    logger.info("Users API v%s ready", settings.api_version)
    yield
    logger.info("Users API shutting down")


# ── Pydantic Schemas ───────────────────────────────────────────────────────────

class UserCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, examples=["Alice Smith"])
    email: EmailStr = Field(..., examples=["alice@example.com"])
    role: str = Field(default="viewer", pattern="^(admin|editor|viewer)$", examples=["viewer"])
    department: Optional[str] = Field(default=None, max_length=100, examples=["Engineering"])
    bio: Optional[str] = Field(default=None, max_length=500)


class UserUpdate(BaseModel):
    """All fields optional — only provided fields are updated (PATCH semantics)."""
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    role: Optional[str] = Field(default=None, pattern="^(admin|editor|viewer)$")
    department: Optional[str] = Field(default=None, max_length=100)
    bio: Optional[str] = Field(default=None, max_length=500)


class UserResponse(BaseModel):
    id: int
    name: str
    email: str
    role: str
    department: Optional[str]
    bio: Optional[str]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class PaginatedUsers(BaseModel):
    total: int
    page: int
    page_size: int
    pages: int
    items: list[UserResponse]


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    database: str


# ── App ────────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Users API",
    version=settings.api_version,
    description="""
## Users API

Manages user accounts for the homelab platform.

### Key concepts demonstrated
- **Correct HTTP status codes**: `201 Created`, `204 No Content`, `404 Not Found`, `409 Conflict`
- **Pagination**: `page` + `page_size` query params, `total` + `pages` in response
- **Filtering**: filter by `role` or `department` on list endpoint
- **Partial updates**: `PUT /users/{id}` only modifies provided fields
- **Input validation**: email format, role enum, field length limits

### Authentication (via Kong Gateway)
Add header `x-api-key: demo-api-key-abc123` when calling through Kong on port 8000.
Direct access on port 18001 bypasses Kong (useful for debugging).
    """,
    lifespan=lifespan,
)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# Prometheus: exposes /metrics endpoint on this service's port.
# Scraped directly by Prometheus, bypassing Kong.
Instrumentator().instrument(app).expose(app, include_in_schema=False)


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.get("/health", response_model=HealthResponse, tags=["Health"])
def health_check(db: Session = Depends(get_db)):
    """Liveness + readiness check. Tests database connectivity."""
    try:
        db.execute(text("SELECT 1"))
        db_status = "healthy"
    except Exception as exc:
        logger.error("Database health check failed: %s", exc)
        db_status = "unhealthy"

    overall = "healthy" if db_status == "healthy" else "degraded"
    return {"status": overall, "service": "users-api", "version": settings.api_version, "database": db_status}


@app.get(
    "/api/v1/users",
    response_model=PaginatedUsers,
    summary="List users",
    tags=["Users"],
)
def list_users(
    page: int = Query(default=1, ge=1, description="Page number (1-indexed)"),
    page_size: int = Query(default=20, ge=1, le=100, description="Results per page"),
    role: Optional[str] = Query(default=None, description="Filter by role: admin, editor, viewer"),
    department: Optional[str] = Query(default=None, description="Partial match on department name"),
    db: Session = Depends(get_db),
):
    """
    Returns a paginated list of users.

    Use `role` to filter by access level, `department` for a case-insensitive
    partial match (e.g. `department=eng` matches "Engineering").
    """
    query = db.query(User)
    if role:
        query = query.filter(User.role == role)
    if department:
        query = query.filter(User.department.ilike(f"%{department}%"))

    total = query.count()
    users = query.order_by(User.id).offset((page - 1) * page_size).limit(page_size).all()
    pages = max(1, -(-total // page_size))  # ceiling division

    return {"total": total, "page": page, "page_size": page_size, "pages": pages, "items": users}


@app.post(
    "/api/v1/users",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create user",
    tags=["Users"],
)
def create_user(body: UserCreate, db: Session = Depends(get_db)):
    """
    Creates a new user. Returns `409 Conflict` if the email is already registered.
    The `role` field accepts: `admin`, `editor`, `viewer` (default: `viewer`).
    """
    user = User(**body.model_dump())
    db.add(user)
    try:
        db.commit()
        db.refresh(user)
        logger.info("Created user id=%d email=%s", user.id, user.email)
        return user
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A user with email '{body.email}' already exists.",
        )


@app.get(
    "/api/v1/users/{user_id}",
    response_model=UserResponse,
    summary="Get user by ID",
    tags=["Users"],
)
def get_user(user_id: int, db: Session = Depends(get_db)):
    """Returns a single user. `404 Not Found` if the ID does not exist."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"User {user_id} not found.")
    return user


@app.put(
    "/api/v1/users/{user_id}",
    response_model=UserResponse,
    summary="Update user",
    tags=["Users"],
)
def update_user(user_id: int, body: UserUpdate, db: Session = Depends(get_db)):
    """
    Partially updates a user — only fields present in the request body are changed.
    Email cannot be changed after creation (use DELETE + POST).
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"User {user_id} not found.")

    updates = body.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(user, field, value)
    user.updated_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(user)
    logger.info("Updated user id=%d fields=%s", user_id, list(updates.keys()))
    return user


@app.delete(
    "/api/v1/users/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete user",
    tags=["Users"],
)
def delete_user(user_id: int, db: Session = Depends(get_db)):
    """Deletes a user permanently. Returns `204 No Content` on success."""
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"User {user_id} not found.")
    db.delete(user)
    db.commit()
    logger.info("Deleted user id=%d", user_id)


@app.get(
    "/api/v1/users/search/by-email",
    response_model=UserResponse,
    summary="Find user by email",
    tags=["Users"],
)
def get_user_by_email(
    email: str = Query(..., description="Exact email address"),
    db: Session = Depends(get_db),
):
    """Exact email lookup. Useful for checking if an email is already registered."""
    user = db.query(User).filter(User.email == email).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No user with email '{email}'.")
    return user
