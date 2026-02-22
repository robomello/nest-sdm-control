# nest-sdm-control

Python client and CLI for controlling Google Nest thermostats via the Smart Device Management (SDM) API. Includes a FastAPI OAuth router for token management.

## Prerequisites

1. **Google Cloud project** with the SDM API enabled
2. **Device Access Console** project ($5 one-time fee) at https://console.nest.google.com/device-access
3. **OAuth 2.0 credentials** (Web application type) in your GCP project

## Setup

### 1. Device Access Console

1. Go to https://console.nest.google.com/device-access
2. Create a project (or use existing). Note the **Project ID**.
3. Add your OAuth client ID from GCP.

### 2. GCP OAuth Credentials

1. Go to https://console.cloud.google.com/apis/credentials
2. Create an OAuth 2.0 Client ID (Web application type)
3. Add your redirect URI (default: `http://localhost:8000/nest/callback`)
4. Note the **Client ID** and **Client Secret**

### 3. Environment

```bash
cp .env.example .env
# Fill in NEST_CLIENT_ID, NEST_CLIENT_SECRET, NEST_SDM_PROJECT_ID
# Set NEST_REDIRECT_URI if not using localhost:8000
```

### 4. Install

```bash
pip install -r requirements.txt
```

### 5. Authorize

```bash
# Start the OAuth server
python nest_oauth.py

# Open http://localhost:8000/nest/oauth/start in your browser
# Complete the Google authorization flow
# Tokens are saved to .env automatically
```

## CLI Usage

```bash
# List all devices
python nest_client.py devices

# Check thermostat status
python nest_client.py status          # all thermostats
python nest_client.py status 0        # first thermostat

# Set temperature (auto-detects HEAT/COOL mode)
python nest_client.py set-temp 72     # first thermostat
python nest_client.py set-temp 68 1   # second thermostat

# Change mode
python nest_client.py set-mode COOL   # HEAT, COOL, HEATCOOL, OFF
python nest_client.py set-mode HEAT 1

# Toggle eco mode
python nest_client.py set-eco on
python nest_client.py set-eco off 1
```

## Python API

```python
import asyncio
from nest_client import NestClient

async def main():
    client = NestClient()

    # Get status
    statuses = await client.get_status()
    for s in statuses:
        print(f"{s['custom_name']}: {s['current_temp_f']}F, mode={s['mode']}")

    # Set cool to 72F on first thermostat
    await client.set_cool(0, 72)

    # Change mode
    await client.set_mode(0, "HEAT")

    # Set heat to 68F
    await client.set_heat(0, 68)

    # Toggle eco
    await client.set_eco(0, True)

asyncio.run(main())
```

## As FastAPI Router

```python
from fastapi import FastAPI
from nest_oauth import router

app = FastAPI()
app.include_router(router)
# Adds /nest/oauth/start, /nest/callback, /nest/oauth/status
```

## Token Refresh

Tokens refresh automatically on 401 responses. The refreshed token is persisted to your `.env` file. Google access tokens expire after ~1 hour; the refresh token is long-lived.

## License

MIT
