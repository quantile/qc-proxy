"""
QuantConnect Read-Only Proxy
Only exposes live algorithm trades — nothing else.
Requires API key authentication.
"""

from fastapi import FastAPI, HTTPException, Depends, Security, Request
from fastapi.security import APIKeyHeader
from pydantic import BaseModel
import httpx
import os
import secrets
import hashlib
import time
import asyncio
import base64
import logging

app = FastAPI(title="QC Read-Only Proxy", version="1.4.0")
logger = logging.getLogger("uvicorn.error")

# Config from environment
QC_USER_ID = os.getenv("QC_USER_ID", "")
QC_API_TOKEN = os.getenv("QC_API_TOKEN", "")
QC_BASE_URL = "https://www.quantconnect.com/api/v2"

# Upstream resilience: the QuantConnect API occasionally drops connections or
# returns a non-JSON body. Retry transient failures rather than 500-ing.
QC_MAX_RETRIES = 3
QC_RETRY_BACKOFF = 0.6  # seconds; exponential per attempt

# Proxy API key (you set this)
PROXY_API_KEY = os.getenv("PROXY_API_KEY")

# API key header
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def get_qc_auth_headers():
    """Generate QuantConnect authentication headers"""
    timestamp = str(int(time.time()))
    
    # QC auth: SHA-256 hash of api_token:timestamp
    hash_string = f"{QC_API_TOKEN}:{timestamp}"
    api_hash = hashlib.sha256(hash_string.encode('utf-8')).hexdigest()
    
    # Basic auth: base64(user_id:hash)
    auth_string = f"{QC_USER_ID}:{api_hash}"
    auth_bytes = base64.b64encode(auth_string.encode('utf-8')).decode('utf-8')
    
    return {
        "Timestamp": timestamp,
        "Authorization": f"Basic {auth_bytes}"
    }


async def qc_get(path: str, params: dict | None = None) -> dict:
    """GET a QuantConnect API endpoint with retry + graceful error handling.

    Retries transient failures (connect/read errors, upstream 5xx, non-JSON
    bodies). When every attempt fails, raises HTTPException(502) carrying a
    descriptive message instead of letting an unhandled exception become a
    bare 500.
    """
    if not QC_USER_ID or not QC_API_TOKEN:
        raise HTTPException(status_code=500, detail="QC credentials not configured")

    url = f"{QC_BASE_URL}{path}"
    last_error = "unknown error"

    for attempt in range(1, QC_MAX_RETRIES + 1):
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(url, params=params, headers=get_qc_auth_headers())
        except httpx.HTTPError as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("QC %s attempt %d/%d transport error: %s",
                           path, attempt, QC_MAX_RETRIES, last_error)
        else:
            if response.status_code >= 500:
                last_error = f"upstream HTTP {response.status_code}"
                logger.warning("QC %s attempt %d/%d upstream %s",
                               path, attempt, QC_MAX_RETRIES, response.status_code)
            else:
                try:
                    return response.json()
                except ValueError:
                    snippet = response.text[:200].replace("\n", " ")
                    last_error = f"non-JSON response (HTTP {response.status_code}): {snippet!r}"
                    logger.warning("QC %s attempt %d/%d decode error: %s",
                                   path, attempt, QC_MAX_RETRIES, last_error)

        if attempt < QC_MAX_RETRIES:
            await asyncio.sleep(QC_RETRY_BACKOFF * (2 ** (attempt - 1)))

    raise HTTPException(
        status_code=502,
        detail=f"QuantConnect upstream unavailable after {QC_MAX_RETRIES} attempts: {last_error}",
    )


async def verify_api_key(request: Request, api_key: str = Security(api_key_header)):
    """Verify the API key from X-API-Key header or Authorization: Bearer header"""
    if not PROXY_API_KEY:
        raise HTTPException(status_code=500, detail="PROXY_API_KEY not configured")

    # Try X-API-Key header first, then fall back to Authorization: Bearer
    key = api_key
    if not key:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            key = auth[7:]

    if not key:
        raise HTTPException(status_code=401, detail="Missing API key. Use X-API-Key or Authorization: Bearer header.")

    if not secrets.compare_digest(key, PROXY_API_KEY):
        raise HTTPException(status_code=403, detail="Invalid API key")

    return key


class LiveAlgorithm(BaseModel):
    projectId: int
    deployId: str


@app.get("/")
async def root():
    """Root route — lists available endpoints"""
    return {
        "service": "qc-readonly-proxy",
        "version": "1.4.0",
        "endpoints": [
            "GET /health",
            "GET /live/list",
            "GET /live/read?projectId=&deployId=",
            "GET /live/portfolio?projectId=",
            "GET /live/trades?projectId=&deployId=",
        ],
        "auth": "X-API-Key header or Authorization: Bearer <key>",
    }


@app.get("/health")
async def health():
    """Health check (no auth required)"""
    return {
        "status": "ok", 
        "service": "qc-readonly-proxy", 
        "version": "1.4.0",
        "qc_configured": bool(QC_USER_ID and QC_API_TOKEN)
    }


@app.get("/live/list")
async def list_live_algorithms(api_key: str = Depends(verify_api_key)):
    """List all live algorithms (read-only)"""
    data = await qc_get("/live/list")
    if not data.get("success"):
        raise HTTPException(status_code=400, detail=f"QC API error: {data.get('errors', [])}")

    return data


@app.get("/live/read")
async def read_live_algorithm(
    projectId: int, 
    deployId: str,
    api_key: str = Depends(verify_api_key)
):
    """
    Read live algorithm status and trades (read-only)
    
    - projectId: The project ID
    - deployId: The deploy ID from /live/list
    """
    # Fetch algorithm state and portfolio in parallel; each call retries
    # transient upstream failures independently.
    data, portfolio_data = await asyncio.gather(
        qc_get("/live/read", params={"projectId": projectId, "deployId": deployId}),
        qc_get("/live/portfolio/read", params={"projectId": projectId}),
    )

    if not data.get("success"):
        raise HTTPException(status_code=400, detail=f"QC API error: {data.get('errors', [])}")

    portfolio = portfolio_data.get("portfolio", {})

    # Return only safe read-only data
    return {
        "success": data.get("success"),
        "projectId": projectId,
        "deployId": deployId,
        "status": data.get("status"),
        "launched": data.get("launched"),
        "stopped": data.get("stopped"),
        "holdings": portfolio.get("holdings", {}),
        "cash": portfolio.get("cash", {}),
        "trades": data.get("orders", []),
        "statistics": data.get("statistics", {}),
        "equity": data.get("equity", []),
    }


@app.get("/live/portfolio")
async def get_live_portfolio(
    projectId: int,
    api_key: str = Depends(verify_api_key)
):
    """Get portfolio (holdings + cash) for a live algorithm"""
    return await qc_get("/live/portfolio/read", params={"projectId": projectId})


@app.get("/live/trades")
async def get_live_trades(
    projectId: int, 
    deployId: str,
    api_key: str = Depends(verify_api_key)
):
    """Get only trades from a live algorithm (convenience endpoint)"""
    result = await read_live_algorithm(projectId, deployId, api_key)
    return {
        "success": result.get("success"),
        "projectId": projectId,
        "trades": result.get("trades", [])
    }
