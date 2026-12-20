"""Picho Hosting control-plane API foundation."""
import os
import psycopg
from fastapi import FastAPI, HTTPException

app = FastAPI(
    title="Picho Hosting Control Plane",
    version="0.2.0",
    description="Picho Admin and customer-panel backend foundation. Provisioning is not enabled.",
)

def database_is_ready() -> bool:
    try:
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
            connect_timeout=2,
        ) as connection:
            connection.execute("SELECT 1")
    except (psycopg.Error, ValueError):
        return False
    return True

@app.get("/health/live", tags=["health"])
def liveness() -> dict[str, str]:
    return {"status": "ok", "service": "picho-control-plane"}

@app.get("/health/ready", tags=["health"])
def readiness() -> dict[str, str]:
    if not database_is_ready():
        raise HTTPException(status_code=503, detail="database_unavailable")
    return {"status": "ready", "service": "picho-control-plane"}

@app.get("/api/v1/platform", tags=["platform"])
def platform_info() -> dict[str, object]:
    return {
        "product": "Picho Hosting",
        "phase": "PH-02",
        "hosting_modes": ["shared", "dedicated"],
        "customer_provisioning_enabled": False,
        "authentication_routes_enabled": False,
        "cloudflare_integration": "planned",
        "mail_hosting": "planned",
    }
