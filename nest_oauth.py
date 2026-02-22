"""Google Nest SDM OAuth 2.0 flow.

Mount as a FastAPI router or run standalone:

    # As router
    from nest_oauth import router
    app.include_router(router)

    # Standalone
    uvicorn nest_oauth:app --port 8000

Endpoints:
    GET /nest/oauth/start   -> redirects to Google Partner Connections Manager
    GET /nest/callback      -> catches redirect, exchanges code for tokens
    GET /nest/oauth/status  -> shows token config status
"""

import os
import re
import secrets
import time
import logging
from pathlib import Path

import httpx
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

logger = logging.getLogger("nest_oauth")

router = APIRouter(prefix="/nest", tags=["nest-oauth"])

# In-memory state for CSRF protection
_pending_flows: dict[str, dict] = {}

# Google OAuth endpoints
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

# Configure via environment
ENV_PATH = Path(os.getenv("ENV_PATH", ".env"))
REDIRECT_URI = os.getenv("NEST_REDIRECT_URI", "http://localhost:8000/nest/callback")
SDM_SCOPE = "https://www.googleapis.com/auth/sdm.service"


def _get_nest_config():
    """Read Nest/Google config from environment."""
    return {
        "client_id": os.getenv("NEST_CLIENT_ID", ""),
        "client_secret": os.getenv("NEST_CLIENT_SECRET", ""),
        "project_id": os.getenv("NEST_SDM_PROJECT_ID", ""),
        "access_token": os.getenv("NEST_ACCESS_TOKEN", ""),
        "refresh_token": os.getenv("NEST_REFRESH_TOKEN", ""),
    }


def _update_env_file(updates: dict[str, str]):
    """Update .env file with new values. Creates keys if missing."""
    if not ENV_PATH.exists():
        logger.warning(f".env file not found at {ENV_PATH}, skipping file persistence")
        for key, value in updates.items():
            os.environ[key] = value
        return

    content = ENV_PATH.read_text()
    for key, value in updates.items():
        pattern = rf"^{re.escape(key)}=.*$"
        replacement = f"{key}={value}"
        if re.search(pattern, content, re.MULTILINE):
            content = re.sub(pattern, replacement, content, flags=re.MULTILINE)
        else:
            content = content.rstrip("\n") + f"\n{replacement}\n"
    ENV_PATH.write_text(content)
    for key, value in updates.items():
        os.environ[key] = value


@router.get("/oauth/start")
async def oauth_start():
    """Start OAuth flow. Redirects browser to Google Partner Connections Manager."""
    config = _get_nest_config()
    if not config["client_id"]:
        raise HTTPException(500, "NEST_CLIENT_ID not configured")
    if not config["project_id"]:
        raise HTTPException(500, "NEST_SDM_PROJECT_ID not configured. Complete Device Access Console setup first.")

    state = secrets.token_hex(16)
    _pending_flows[state] = {"timestamp": time.time()}

    # Clean old flows (> 10 min)
    cutoff = time.time() - 600
    expired = [k for k, v in _pending_flows.items() if v["timestamp"] < cutoff]
    for k in expired:
        del _pending_flows[k]

    from urllib.parse import urlencode
    params = {
        "redirect_uri": REDIRECT_URI,
        "access_type": "offline",
        "prompt": "consent",
        "client_id": config["client_id"],
        "response_type": "code",
        "scope": SDM_SCOPE,
        "state": state,
    }
    auth_url = f"https://nestservices.google.com/partnerconnections/{config['project_id']}/auth?{urlencode(params)}"
    logger.info(f"Nest OAuth start, state={state[:12]}...")
    return RedirectResponse(auth_url)


@router.get("/callback")
async def oauth_callback(code: str = "", state: str = "", error: str = ""):
    """Handle Google OAuth callback. Exchanges code for tokens."""
    if error:
        return HTMLResponse(f"""
        <html><body style="font-family:monospace;padding:40px;background:#1a1a1a;color:#ff6b6b">
        <h2>Nest OAuth Error</h2><p>{error}</p>
        </body></html>
        """, status_code=400)

    if not code or not state:
        raise HTTPException(400, "Missing code or state parameter")

    flow = _pending_flows.pop(state, None)
    if not flow:
        return HTMLResponse("""
        <html><body style="font-family:monospace;padding:40px;background:#1a1a1a;color:#ff6b6b">
        <h2>Invalid or expired state</h2>
        <p>The OAuth flow expired or was already used. Start again at /nest/oauth/start</p>
        </body></html>
        """, status_code=400)

    config = _get_nest_config()

    # Exchange code for tokens
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(GOOGLE_TOKEN_URL, data={
            "grant_type": "authorization_code",
            "client_id": config["client_id"],
            "client_secret": config["client_secret"],
            "redirect_uri": REDIRECT_URI,
            "code": code,
        })

    if resp.status_code != 200:
        logger.error(f"Token exchange failed: {resp.status_code} {resp.text}")
        return HTMLResponse(f"""
        <html><body style="font-family:monospace;padding:40px;background:#1a1a1a;color:#ff6b6b">
        <h2>Token Exchange Failed</h2>
        <p>Status: {resp.status_code}</p>
        <pre>{resp.text}</pre>
        </body></html>
        """, status_code=400)

    tokens = resp.json()
    access_token = tokens.get("access_token", "")
    refresh_token = tokens.get("refresh_token", "")
    expires_in = tokens.get("expires_in", 3600)

    # Save to .env
    _update_env_file({
        "NEST_ACCESS_TOKEN": access_token,
        "NEST_REFRESH_TOKEN": refresh_token,
    })

    logger.info(f"Nest OAuth complete, token expires in {expires_in}s")

    return HTMLResponse(f"""
    <html><body style="font-family:monospace;padding:40px;background:#1a1a1a;color:#4ade80">
    <h2>Nest OAuth Complete</h2>
    <p>Access token saved (expires in {expires_in // 60} min)</p>
    <p>Refresh token saved</p>
    <p style="margin-top:20px;color:#888">You can close this tab now.</p>
    <p style="margin-top:10px"><a href="/nest/oauth/status" style="color:#60a5fa">Check status</a></p>
    </body></html>
    """)


@router.get("/oauth/status")
async def oauth_status():
    """Check Nest OAuth token status."""
    config = _get_nest_config()
    return {
        "google_client_id_configured": bool(config["client_id"]),
        "project_id_configured": bool(config["project_id"]),
        "project_id": config["project_id"][:8] + "..." if config["project_id"] else "",
        "has_access_token": bool(config["access_token"]),
        "has_refresh_token": bool(config["refresh_token"]),
        "access_token_prefix": config["access_token"][:20] + "..." if config["access_token"] else "",
        "start_url": "/nest/oauth/start",
    }


# Standalone mode
app = FastAPI(title="Nest SDM OAuth")
app.include_router(router)

if __name__ == "__main__":
    import uvicorn
    try:
        from dotenv import load_dotenv
        load_dotenv(ENV_PATH)
    except ImportError:
        pass
    uvicorn.run(app, host="0.0.0.0", port=8000)
