"""Contoso Orders - a small API with switchable faults for Azure SRE Agent demos."""

import asyncio
import json
import logging
import os
import random
import threading
import time
from contextlib import asynccontextmanager
from functools import lru_cache

# Must run before FastAPI is imported so auto-instrumentation can patch it.
if os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING"):
    from azure.monitor.opentelemetry import configure_azure_monitor

    configure_azure_monitor(logger_name="contoso")

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("contoso")
logger.setLevel(logging.INFO)
logging.basicConfig(level=logging.INFO)

# Scenario "bad-config": deleting this app setting makes the app crash on startup.
CATALOG_CONTAINER = os.environ["CATALOG_CONTAINER"]
STORAGE_ACCOUNT_URL = os.getenv("STORAGE_ACCOUNT_URL", "")


def _flag(name: str) -> bool:
    return os.getenv(name, "false").strip().lower() in ("1", "true", "yes", "on")


def _int(name: str) -> int:
    try:
        return int(os.getenv(name, "0"))
    except ValueError:
        return 0


FAULTS = {
    "latency_ms": _int("FAULT_LATENCY_MS"),
    "error_rate_percent": _int("FAULT_ERROR_RATE_PERCENT"),
    "memory_leak": _flag("FAULT_MEMORY_LEAK"),
    "cpu_spike": _flag("FAULT_CPU_SPIKE"),
    "health_fail": _flag("FAULT_HEALTH_FAIL"),
}

PRODUCTS = {
    "sku-001": {"id": "sku-001", "name": "Coffee Mug", "price": 12.50},
    "sku-002": {"id": "sku-002", "name": "Hoodie", "price": 45.00},
    "sku-003": {"id": "sku-003", "name": "Sticker Pack", "price": 5.99},
    "sku-004": {"id": "sku-004", "name": "Water Bottle", "price": 18.75},
}

ORDERS: list[dict] = []
_order_cache: list[bytes] = []
_stop = threading.Event()

# Catalog cache: serve from memory for CATALOG_TTL_S; on a storage error keep serving the
# last good copy for up to CATALOG_STALE_MAX_S, then fail (keeps the storage-network scenario visible).
CATALOG_TTL_S = _int("CATALOG_TTL_S") or 60
CATALOG_STALE_MAX_S = _int("CATALOG_STALE_MAX_S") or 300
_catalog_lock = threading.Lock()
_catalog_cache: dict = {"data": None, "at": 0.0}


@lru_cache(maxsize=1)
def _blob_client():
    # Built once per worker so the managed-identity token is cached and reused until expiry,
    # instead of a new credential (and /msi/token call) on every request.
    from azure.identity import DefaultAzureCredential, ManagedIdentityCredential
    from azure.storage.blob import BlobServiceClient

    credential = ManagedIdentityCredential() if os.getenv("IDENTITY_ENDPOINT") else DefaultAzureCredential()
    service = BlobServiceClient(STORAGE_ACCOUNT_URL, credential=credential)
    return service.get_blob_client(CATALOG_CONTAINER, "products.json")


def _seed_catalog() -> None:
    if not STORAGE_ACCOUNT_URL:
        return
    from azure.core.exceptions import ResourceExistsError

    try:
        # Single conditional write instead of exists() + upload_blob(): one round-trip, no race.
        _blob_client().upload_blob(json.dumps(list(PRODUCTS.values())), overwrite=False)
        logger.info("Seeded product catalog blob")
    except ResourceExistsError:
        pass
    except Exception:
        logger.warning("Could not seed product catalog", exc_info=True)


def _load_catalog() -> list[dict]:
    if not STORAGE_ACCOUNT_URL:
        return list(PRODUCTS.values())
    now = time.monotonic()
    cached, loaded_at = _catalog_cache["data"], _catalog_cache["at"]
    if cached is not None and now - loaded_at < CATALOG_TTL_S:
        return cached
    with _catalog_lock:
        cached, loaded_at = _catalog_cache["data"], _catalog_cache["at"]
        if cached is not None and now - loaded_at < CATALOG_TTL_S:
            return cached  # another thread refreshed it while we waited
        try:
            data = json.loads(_blob_client().download_blob().readall())
        except Exception:
            if cached is not None and now - loaded_at < CATALOG_STALE_MAX_S:
                logger.warning("Catalog refresh failed; serving cached copy", exc_info=True)
                return cached
            raise
        _catalog_cache.update(data=data, at=time.monotonic())
        return data


def _leak_memory() -> None:
    # Simulates an unbounded in-process cache (~50 MB/min per worker).
    while not _stop.wait(10):
        _order_cache.append(b"x" * (8 * 1024 * 1024))


def _burn_cpu() -> None:
    while not _stop.is_set():
        sum(i * i for i in range(50_000))


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting Contoso Orders with faults: %s", FAULTS)
    _seed_catalog()
    if FAULTS["memory_leak"]:
        threading.Thread(target=_leak_memory, daemon=True).start()
    if FAULTS["cpu_spike"]:
        threading.Thread(target=_burn_cpu, daemon=True).start()
    yield
    _stop.set()


app = FastAPI(title="Contoso Orders", lifespan=lifespan)


@app.middleware("http")
async def fault_injection(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        if FAULTS["latency_ms"] > 0:
            await asyncio.sleep(FAULTS["latency_ms"] / 1000)
        if random.randint(1, 100) <= FAULTS["error_rate_percent"]:
            try:
                raise ConnectionError("inventory-service returned 503 Service Unavailable")
            except ConnectionError:
                logger.exception("Downstream call failed for %s", request.url.path)
            return JSONResponse({"error": "Internal server error"}, status_code=500)
    return await call_next(request)


class OrderRequest(BaseModel):
    product_id: str
    quantity: int = Field(gt=0, le=100)


@app.get("/", response_class=HTMLResponse)
def index():
    return """<html><head><title>Contoso Orders</title></head>
<body style="font-family:sans-serif;max-width:640px;margin:40px auto">
<h1>Contoso Orders</h1>
<p>Demo API for Azure SRE Agent.</p>
<ul>
<li><a href="/api/products">GET /api/products</a></li>
<li><a href="/api/faults">GET /api/faults</a></li>
<li><a href="/health">GET /health</a></li>
<li><a href="/docs">API docs</a></li>
</ul></body></html>"""


@app.get("/health")
def health():
    if FAULTS["health_fail"]:
        logger.error("Health check failed: dependency check did not pass")
        return JSONResponse({"status": "unhealthy"}, status_code=503)
    return {"status": "healthy"}


@app.get("/api/faults")
def faults():
    return FAULTS


@app.get("/api/products")
def list_products():
    started = time.perf_counter()
    try:
        catalog = _load_catalog()
    except Exception:
        logger.exception("Failed to load product catalog from storage")
        raise HTTPException(status_code=503, detail="Product catalog unavailable")
    logger.info("Loaded %d products in %.0f ms", len(catalog), (time.perf_counter() - started) * 1000)
    return catalog


@app.get("/api/products/{product_id}")
def get_product(product_id: str):
    product = PRODUCTS.get(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product


@app.post("/api/orders", status_code=201)
def create_order(order: OrderRequest):
    # Intentional latent bug for the "code-bug" scenario: unknown product_id raises KeyError (HTTP 500).
    price = PRODUCTS[order.product_id]["price"]
    record = {
        "id": len(ORDERS) + 1,
        "product_id": order.product_id,
        "quantity": order.quantity,
        "total": round(price * order.quantity, 2),
    }
    ORDERS.append(record)
    del ORDERS[:-1000]
    logger.info("Order %s created for %s", record["id"], order.product_id)
    return record


@app.get("/api/orders")
def list_orders():
    return ORDERS[-50:]
