# QuantConnect Read-Only Proxy

A minimal FastAPI proxy that exposes **only** read-only endpoints for live QuantConnect algorithms.

## Why?

QuantConnect's API token gives full access. This proxy sits in front and only exposes:
- `GET /live/list` — List live algorithms
- `GET /live/read` — Read live algorithm status, holdings, trades
- `GET /live/trades` — Get only trades (convenience)

No backtests. No deployments. No deletes. No writes. **Read-only.**

## Setup

1. Copy `.env.example` to `.env` and fill in your QC credentials:
   ```
   QC_USER_ID=123456
   QC_API_TOKEN=abc123...
   ```

2. Run locally:
   ```bash
   pip install -r requirements.txt
   uvicorn main:app --reload
   ```

3. Or with Docker:
   ```bash
   docker build -t qc-proxy .
   docker run -p 8000:8000 --env-file .env qc-proxy
   ```

## Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/health` | Health check |
| GET | `/live/list` | List all live algorithms |
| GET | `/live/read?projectId=X&deployId=Y` | Read live algo status & trades |
| GET | `/live/trades?projectId=X&deployId=Y` | Get trades only |

## Deploy

Deploy anywhere: Railway, Fly.io, Cloud Run, etc. Just set the env vars.
