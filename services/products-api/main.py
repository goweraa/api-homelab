"""
Products API
============
RESTful service demonstrating:
  - CRUD with numeric field validation (price >= 0, stock >= 0)
  - Multi-field filtering and range queries (price_min / price_max)
  - Full-text search on name/description
  - Inventory management endpoint (adjust stock)
  - Proper use of Decimal for monetary values
  - Prometheus metrics, structured logging, OpenAPI docs
"""
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings
from sqlalchemy import (Boolean, Column, DateTime, Integer, Numeric, String,
                        Text, create_engine, text)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# ── Configuration ──────────────────────────────────────────────────────────────

class Settings(BaseSettings):
    database_url: str = "postgresql://apiuser:changeme@postgres:5432/apidb"
    api_version: str = "1.0.0"

    class Config:
        env_file = ".env"
        env_prefix = "PRODUCTS_"


settings = Settings()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s — %(message)s")
logger = logging.getLogger("products-api")

# ── Database ───────────────────────────────────────────────────────────────────

engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=5)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False, index=True)
    description = Column(Text, nullable=True)
    sku = Column(String(100), unique=True, nullable=False, index=True)
    category = Column(String(100), nullable=False, index=True)
    price = Column(Numeric(10, 2), nullable=False)
    stock = Column(Integer, default=0, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Startup ────────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if db.query(Product).count() == 0:
            seed = [
                Product(name="Raspberry Pi 5 (8GB)", sku="RPI5-8GB", category="SBC", price=Decimal("80.00"), stock=25, description="Latest Raspberry Pi single-board computer"),
                Product(name="NVMe SSD 1TB", sku="SSD-NVME-1TB", category="Storage", price=Decimal("79.99"), stock=50, description="M.2 2280 NVMe PCIe 4.0 SSD"),
                Product(name="10GbE Network Switch 8-port", sku="NET-10GBE-8P", category="Networking", price=Decimal("299.00"), stock=10, description="Managed 10 Gigabit Ethernet switch"),
                Product(name="32GB DDR5 RAM Kit", sku="RAM-DDR5-32G", category="Memory", price=Decimal("119.99"), stock=30, description="2x16GB DDR5-5600 DIMM kit"),
                Product(name="Proxmox VE Support Subscription", sku="PVE-SUB-1Y", category="Software", price=Decimal("149.00"), stock=999, description="1-year community support subscription"),
                Product(name="Structured Cabling Kit", sku="CAB-CAT6-KIT", category="Networking", price=Decimal("45.00"), stock=15, description="100x Cat6 patch cables + keystone jacks"),
                Product(name="Mini-ITX Server Case", sku="CASE-MITX-1U", category="Hardware", price=Decimal("89.99"), stock=8, is_active=True, description="1U rackmount mini-ITX enclosure"),
                Product(name="UPS 1500VA", sku="UPS-1500VA", category="Power", price=Decimal("189.00"), stock=5, description="Line-interactive UPS with USB monitoring"),
            ]
            db.add_all(seed)
            db.commit()
            logger.info("Seeded %d initial products", len(seed))
    finally:
        db.close()
    logger.info("Products API v%s ready", settings.api_version)
    yield


# ── Pydantic Schemas ───────────────────────────────────────────────────────────

class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200, examples=["Raspberry Pi 5"])
    description: Optional[str] = Field(default=None, max_length=1000)
    sku: str = Field(..., min_length=1, max_length=100, examples=["RPI5-8GB"])
    category: str = Field(..., min_length=1, max_length=100, examples=["SBC"])
    price: Decimal = Field(..., ge=0, decimal_places=2, examples=[80.00])
    stock: int = Field(default=0, ge=0, examples=[10])

    @field_validator("sku")
    @classmethod
    def sku_uppercase(cls, v: str) -> str:
        return v.upper().strip()


class ProductUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=1000)
    category: Optional[str] = Field(default=None, min_length=1, max_length=100)
    price: Optional[Decimal] = Field(default=None, ge=0, decimal_places=2)
    is_active: Optional[bool] = None


class StockAdjustment(BaseModel):
    delta: int = Field(..., description="Positive to add stock, negative to remove. Cannot make stock go below 0.")
    reason: Optional[str] = Field(default=None, max_length=200, examples=["Received new shipment"])


class ProductResponse(BaseModel):
    id: int
    name: str
    description: Optional[str]
    sku: str
    category: str
    price: Decimal
    stock: int
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class PaginatedProducts(BaseModel):
    total: int
    page: int
    page_size: int
    pages: int
    items: list[ProductResponse]


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    database: str


# ── App ────────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Products API",
    version=settings.api_version,
    description="""
## Products API

Manages the product catalogue for the homelab platform.

### Key concepts demonstrated
- **Numeric validation**: price must be ≥ 0, stock cannot go negative
- **Range filtering**: `price_min` / `price_max` query parameters
- **Category filtering**: filter by exact category name
- **Search**: `q` parameter does partial match on name and description
- **SKU normalisation**: SKUs are automatically uppercased and trimmed
- **Stock management**: dedicated `PATCH /products/{id}/stock` endpoint with delta + reason

### Authentication (via Kong Gateway)
Add header `x-api-key: demo-api-key-abc123` when calling through Kong on port 8000.
    """,
    lifespan=lifespan,
)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
Instrumentator().instrument(app).expose(app, include_in_schema=False)


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.get("/health", response_model=HealthResponse, tags=["Health"])
def health_check(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        db_status = "healthy"
    except Exception as exc:
        logger.error("DB health check failed: %s", exc)
        db_status = "unhealthy"
    return {"status": "healthy" if db_status == "healthy" else "degraded", "service": "products-api", "version": settings.api_version, "database": db_status}


@app.get("/api/v1/products", response_model=PaginatedProducts, summary="List products", tags=["Products"])
def list_products(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    category: Optional[str] = Query(default=None, description="Exact category match"),
    q: Optional[str] = Query(default=None, description="Search in name and description"),
    price_min: Optional[Decimal] = Query(default=None, ge=0, description="Minimum price filter"),
    price_max: Optional[Decimal] = Query(default=None, ge=0, description="Maximum price filter"),
    in_stock: Optional[bool] = Query(default=None, description="If true, only return products with stock > 0"),
    active_only: bool = Query(default=True, description="Exclude discontinued products"),
    db: Session = Depends(get_db),
):
    """List products with pagination, category/price/search filtering."""
    query = db.query(Product)
    if active_only:
        query = query.filter(Product.is_active == True)
    if category:
        query = query.filter(Product.category == category)
    if q:
        query = query.filter(
            Product.name.ilike(f"%{q}%") | Product.description.ilike(f"%{q}%")
        )
    if price_min is not None:
        query = query.filter(Product.price >= price_min)
    if price_max is not None:
        query = query.filter(Product.price <= price_max)
    if in_stock:
        query = query.filter(Product.stock > 0)

    total = query.count()
    products = query.order_by(Product.id).offset((page - 1) * page_size).limit(page_size).all()
    pages = max(1, -(-total // page_size))
    return {"total": total, "page": page, "page_size": page_size, "pages": pages, "items": products}


@app.post("/api/v1/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED, summary="Create product", tags=["Products"])
def create_product(body: ProductCreate, db: Session = Depends(get_db)):
    """Creates a product. Returns `409 Conflict` if SKU already exists."""
    product = Product(**body.model_dump())
    db.add(product)
    try:
        db.commit()
        db.refresh(product)
        logger.info("Created product id=%d sku=%s", product.id, product.sku)
        return product
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"SKU '{body.sku}' already exists.")


@app.get("/api/v1/products/{product_id}", response_model=ProductResponse, summary="Get product", tags=["Products"])
def get_product(product_id: int, db: Session = Depends(get_db)):
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Product {product_id} not found.")
    return product


@app.put("/api/v1/products/{product_id}", response_model=ProductResponse, summary="Update product", tags=["Products"])
def update_product(product_id: int, body: ProductUpdate, db: Session = Depends(get_db)):
    """Partially updates a product. SKU cannot be changed after creation."""
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Product {product_id} not found.")

    updates = body.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(product, field, value)
    product.updated_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(product)
    logger.info("Updated product id=%d fields=%s", product_id, list(updates.keys()))
    return product


@app.patch(
    "/api/v1/products/{product_id}/stock",
    response_model=ProductResponse,
    summary="Adjust stock",
    tags=["Products"],
)
def adjust_stock(product_id: int, body: StockAdjustment, db: Session = Depends(get_db)):
    """
    Adjusts stock by a delta value. Positive delta adds stock, negative removes it.
    Returns `422 Unprocessable Entity` if the adjustment would make stock negative.
    """
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Product {product_id} not found.")

    new_stock = product.stock + body.delta
    if new_stock < 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Cannot reduce stock below 0. Current stock: {product.stock}, delta: {body.delta}",
        )

    product.stock = new_stock
    product.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(product)
    logger.info("Adjusted stock product id=%d delta=%d new_stock=%d reason=%s", product_id, body.delta, new_stock, body.reason)
    return product


@app.delete("/api/v1/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete product", tags=["Products"])
def delete_product(product_id: int, db: Session = Depends(get_db)):
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Product {product_id} not found.")
    db.delete(product)
    db.commit()
    logger.info("Deleted product id=%d", product_id)


@app.get("/api/v1/products/categories/list", response_model=list[str], summary="List categories", tags=["Products"])
def list_categories(db: Session = Depends(get_db)):
    """Returns all distinct category names in the catalogue."""
    rows = db.query(Product.category).distinct().order_by(Product.category).all()
    return [r[0] for r in rows]
