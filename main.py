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

app = FastAPI(title="QC Read-Only Proxy", version="1.3.0")

# Config from environment
QC_USER_ID = os.getenv("QC_USER_ID", "")
QC_API_TOKEN = os.getenv("QC_API_TOKEN", "")
QC_BASE_URL = "https://www.quantconnect.com/api/v2"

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
        "version": "1.3.0",
        "endpoints": [
            "GET /health",
            "GET /live/list",
            "GET /live/read?projectId=&deployId=",
            "GET /live/portfolio?deployId=",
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
        "version": "1.3.0",
        "qc_configured": bool(QC_USER_ID and QC_API_TOKEN)
    }


@app.get("/live/list")
async def list_live_algorithms(api_key: str = Depends(verify_api_key)):
    """List all live algorithms (read-only)"""
    if not QC_USER_ID or not QC_API_TOKEN:
        raise HTTPException(status_code=500, detail="QC credentials not configured")
    
    async with httpx.AsyncClient() as client:
        response = await client.get(
            f"{QC_BASE_URL}/live/list",
            headers=get_qc_auth_headers(),
            timeout=30.0
        )
    
    data = response.json()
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
    if not QC_USER_ID or not QC_API_TOKEN:
        raise HTTPException(status_code=500, detail="QC credentials not configured")
    
    async with httpx.AsyncClient() as client:
        # Fetch algorithm state and portfolio in parallel
        read_req = client.get(
            f"{QC_BASE_URL}/live/read",
            params={"projectId": projectId, "deployId": deployId},
            headers=get_qc_auth_headers(),
            timeout=30.0
        )
        portfolio_req = client.get(
            f"{QC_BASE_URL}/live/portfolio/read",
            params={"algorithmId": deployId},
            headers=get_qc_auth_headers(),
            timeout=30.0
        )
        read_response, portfolio_response = await asyncio.gather(read_req, portfolio_req)

    data = read_response.json()
    if not data.get("success"):
        raise HTTPException(status_code=400, detail=f"QC API error: {data.get('errors', [])}")

    portfolio_data = portfolio_response.json()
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
    deployId: str,
    api_key: str = Depends(verify_api_key)
):
    """Get portfolio (holdings + cash) for a live algorithm"""
    if not QC_USER_ID or not QC_API_TOKEN:
        raise HTTPException(status_code=500, detail="QC credentials not configured")

    async with httpx.AsyncClient() as client:
        response = await client.get(
            f"{QC_BASE_URL}/live/portfolio/read",
            params={"algorithmId": deployId},
            headers=get_qc_auth_headers(),
            timeout=30.0
        )

    data = response.json()
    portfolio = data.get("portfolio", {})

    return {
        "success": data.get("success", False),
        "deployId": deployId,
        "holdings": portfolio.get("holdings", {}),
        "cash": portfolio.get("cash", {}),
    }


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
