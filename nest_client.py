"""Google Nest SDM API client for thermostat control.

Usage:
    from nest_client import NestClient

    client = NestClient()
    devices = await client.list_devices()
    status = await client.get_status()          # all thermostats
    status = await client.get_status(0)         # first thermostat
    await client.set_heat(0, 72)                # set heat to 72F
    await client.set_mode(0, "COOL")            # set mode

CLI:
    python nest_client.py devices
    python nest_client.py status
    python nest_client.py status 0
    python nest_client.py set-temp 72
    python nest_client.py set-temp 72 0
    python nest_client.py set-mode HEAT
    python nest_client.py set-mode HEAT 0
    python nest_client.py set-eco on
    python nest_client.py set-eco off 0
"""

import os
import re
import sys
import logging
from pathlib import Path
from typing import Any, Optional

import httpx

logger = logging.getLogger("nest_client")

BASE_URL = "https://smartdevicemanagement.googleapis.com/v1"
TOKEN_URL = "https://oauth2.googleapis.com/token"

# Try common .env locations
ENV_PATH = Path(os.getenv("ENV_PATH", ".env"))
if not ENV_PATH.exists():
    for p in [Path.home() / ".env", Path("/app/.env")]:
        if p.exists():
            ENV_PATH = p
            break

# Friendly names for thermostats by index
THERMOSTAT_NAMES = {0: "Thermostat 0", 1: "Thermostat 1"}


def _update_env_file(updates: dict[str, str]):
    """Update .env file with new values."""
    if not ENV_PATH.exists():
        logger.warning(f".env file not found at {ENV_PATH}, skipping token persistence")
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


def _c_to_f(celsius: float) -> float:
    """Celsius to Fahrenheit."""
    return round(celsius * 9 / 5 + 32, 1)


def _f_to_c(fahrenheit: float) -> float:
    """Fahrenheit to Celsius."""
    return round((fahrenheit - 32) * 5 / 9, 1)


class NestClient:
    """Google Nest SDM API client with auto token refresh."""

    def __init__(self):
        self.project_id = os.getenv("NEST_SDM_PROJECT_ID", "")
        self.client_id = os.getenv("NEST_CLIENT_ID", "")
        self.client_secret = os.getenv("NEST_CLIENT_SECRET", "")
        self._access_token = os.getenv("NEST_ACCESS_TOKEN", "")
        self._refresh_token = os.getenv("NEST_REFRESH_TOKEN", "")

        if not self.project_id:
            raise ValueError("NEST_SDM_PROJECT_ID not set")
        if not self._access_token:
            raise ValueError("NEST_ACCESS_TOKEN not set. Complete OAuth at /nest/oauth/start")

    @property
    def _base_path(self) -> str:
        return f"/enterprises/{self.project_id}"

    async def _refresh_tokens(self):
        """Refresh access token using refresh token."""
        if not self._refresh_token:
            raise ValueError("No refresh token. Re-authorize at /nest/oauth/start")

        logger.info("Refreshing Nest tokens...")
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(TOKEN_URL, data={
                "grant_type": "refresh_token",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self._refresh_token,
            })

        if resp.status_code != 200:
            raise RuntimeError(f"Token refresh failed ({resp.status_code}): {resp.text}")

        tokens = resp.json()
        self._access_token = tokens["access_token"]
        # Google doesn't always return a new refresh token
        if "refresh_token" in tokens:
            self._refresh_token = tokens["refresh_token"]
            _update_env_file({
                "NEST_ACCESS_TOKEN": self._access_token,
                "NEST_REFRESH_TOKEN": self._refresh_token,
            })
        else:
            _update_env_file({"NEST_ACCESS_TOKEN": self._access_token})

        logger.info(f"Nest tokens refreshed, expires in {tokens.get('expires_in', 3600)}s")

    async def _request(
        self,
        method: str,
        path: str,
        json_body: Optional[dict] = None,
    ) -> dict[str, Any]:
        """Make an API request with auto token refresh on 401."""
        url = f"{BASE_URL}{path}"
        headers = {"Authorization": f"Bearer {self._access_token}"}

        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.request(method, url, headers=headers, json=json_body)

            if resp.status_code == 401:
                await self._refresh_tokens()
                headers = {"Authorization": f"Bearer {self._access_token}"}
                resp = await client.request(method, url, headers=headers, json=json_body)

            if resp.status_code >= 400:
                logger.error(f"SDM API error {resp.status_code}: {resp.text}")
                raise RuntimeError(f"SDM API {method} {path} failed ({resp.status_code}): {resp.text}")

            if resp.status_code == 204:
                return {"status": "ok"}

            return resp.json()

    # -- Devices ---------------------------------------------------------------

    async def list_devices(self) -> list[dict]:
        """List all devices."""
        resp = await self._request("GET", f"{self._base_path}/devices")
        return resp.get("devices", [])

    async def get_device(self, device_id: str) -> dict:
        """Get full device state by device ID (the full name path)."""
        resp = await self._request("GET", f"/{device_id}" if device_id.startswith("enterprises/") else f"{self._base_path}/devices/{device_id}")
        return resp

    async def _execute_command(self, device_name: str, command: str, params: dict) -> dict:
        """Execute a command on a device."""
        return await self._request("POST", f"/{device_name}:executeCommand", json_body={
            "command": command,
            "params": params,
        })

    # -- Thermostat Status -----------------------------------------------------

    async def get_status(self, device_index: Optional[int] = None) -> list[dict]:
        """Get parsed thermostat status. Returns list of status dicts.

        Args:
            device_index: If None, returns all thermostats. If int, returns that one.
        """
        devices = await self.list_devices()
        thermostats = [d for d in devices if "sdm.devices.traits.ThermostatMode" in d.get("traits", {})]

        if device_index is not None:
            if device_index >= len(thermostats):
                raise ValueError(f"Thermostat index {device_index} out of range (have {len(thermostats)})")
            thermostats = [thermostats[device_index]]

        results = []
        for i, device in enumerate(thermostats):
            traits = device.get("traits", {})
            name = device.get("name", "")

            custom_name = traits.get("sdm.devices.traits.Info", {}).get("customName", "")
            idx = device_index if device_index is not None else i
            if not custom_name:
                custom_name = THERMOSTAT_NAMES.get(idx, f"Thermostat {idx}")
            temp_c = traits.get("sdm.devices.traits.Temperature", {}).get("ambientTemperatureCelsius")
            humidity = traits.get("sdm.devices.traits.Humidity", {}).get("ambientHumidityPercent")
            mode = traits.get("sdm.devices.traits.ThermostatMode", {}).get("mode", "")
            hvac_status = traits.get("sdm.devices.traits.ThermostatHvac", {}).get("status", "")
            eco_mode = traits.get("sdm.devices.traits.ThermostatEco", {}).get("mode", "")
            connectivity = traits.get("sdm.devices.traits.Connectivity", {}).get("status", "")

            setpoint = traits.get("sdm.devices.traits.ThermostatTemperatureSetpoint", {})
            heat_c = setpoint.get("heatCelsius")
            cool_c = setpoint.get("coolCelsius")

            status = {
                "index": device_index if device_index is not None else i,
                "name": name,
                "custom_name": custom_name,
                "current_temp_f": _c_to_f(temp_c) if temp_c is not None else None,
                "current_temp_c": round(temp_c, 1) if temp_c is not None else None,
                "humidity": humidity,
                "mode": mode,
                "hvac_status": hvac_status,
                "heat_setpoint_f": _c_to_f(heat_c) if heat_c is not None else None,
                "cool_setpoint_f": _c_to_f(cool_c) if cool_c is not None else None,
                "eco_mode": eco_mode,
                "connectivity": connectivity,
            }
            results.append(status)

        return results

    # -- Thermostat Control ----------------------------------------------------

    async def _get_thermostat_name(self, device_index: int = 0) -> str:
        """Get the device name for a thermostat by index."""
        devices = await self.list_devices()
        thermostats = [d for d in devices if "sdm.devices.traits.ThermostatMode" in d.get("traits", {})]
        if device_index >= len(thermostats):
            raise ValueError(f"Thermostat index {device_index} out of range (have {len(thermostats)})")
        return thermostats[device_index]["name"]

    async def set_mode(self, device_index: int, mode: str) -> dict:
        """Set thermostat mode: HEAT, COOL, HEATCOOL, OFF."""
        name = await self._get_thermostat_name(device_index)
        return await self._execute_command(name, "sdm.devices.commands.ThermostatMode.SetMode", {"mode": mode})

    async def set_heat(self, device_index: int, temp_f: float) -> dict:
        """Set heat setpoint in Fahrenheit."""
        name = await self._get_thermostat_name(device_index)
        return await self._execute_command(name, "sdm.devices.commands.ThermostatTemperatureSetpoint.SetHeat", {
            "heatCelsius": _f_to_c(temp_f),
        })

    async def set_cool(self, device_index: int, temp_f: float) -> dict:
        """Set cool setpoint in Fahrenheit."""
        name = await self._get_thermostat_name(device_index)
        return await self._execute_command(name, "sdm.devices.commands.ThermostatTemperatureSetpoint.SetCool", {
            "coolCelsius": _f_to_c(temp_f),
        })

    async def set_range(self, device_index: int, heat_f: float, cool_f: float) -> dict:
        """Set heat/cool range in Fahrenheit (HEATCOOL mode)."""
        name = await self._get_thermostat_name(device_index)
        return await self._execute_command(name, "sdm.devices.commands.ThermostatTemperatureSetpoint.SetRange", {
            "heatCelsius": _f_to_c(heat_f),
            "coolCelsius": _f_to_c(cool_f),
        })

    async def set_eco(self, device_index: int, enabled: bool) -> dict:
        """Enable or disable eco mode."""
        name = await self._get_thermostat_name(device_index)
        mode = "MANUAL_ECO" if enabled else "OFF"
        return await self._execute_command(name, "sdm.devices.commands.ThermostatEco.SetMode", {"mode": mode})

    def __repr__(self):
        return f"NestClient(project={self.project_id[:8]}...)"


# -- CLI -----------------------------------------------------------------------

async def _cli_main():
    import asyncio

    if len(sys.argv) < 2:
        print("Usage: python nest_client.py <command> [args]")
        print("Commands: devices, status [idx], set-temp <F> [idx], set-mode <MODE> [idx], set-eco <on|off> [idx]")
        sys.exit(1)

    # Load env
    try:
        from dotenv import load_dotenv
        load_dotenv(ENV_PATH)
    except ImportError:
        pass

    cmd = sys.argv[1]
    client = NestClient()

    if cmd == "devices":
        devices = await client.list_devices()
        for i, d in enumerate(devices):
            traits = d.get("traits", {})
            device_type = d.get("type", "unknown")
            custom_name = traits.get("sdm.devices.traits.Info", {}).get("customName", "unnamed")
            print(f"[{i}] {custom_name} ({device_type})")
            print(f"    name: {d['name']}")

    elif cmd == "status":
        idx = int(sys.argv[2]) if len(sys.argv) > 2 else None
        statuses = await client.get_status(idx)
        for s in statuses:
            label = s["custom_name"]
            print(f"\n{'=' * 40}")
            print(f"  {label} [{s['connectivity']}]")
            print(f"{'=' * 40}")
            print(f"  Temperature: {s['current_temp_f']}F ({s['current_temp_c']}C)")
            print(f"  Humidity:    {s['humidity']}%")
            print(f"  Mode:        {s['mode']}")
            print(f"  HVAC:        {s['hvac_status']}")
            if s["heat_setpoint_f"] is not None:
                print(f"  Heat set to: {s['heat_setpoint_f']}F")
            if s["cool_setpoint_f"] is not None:
                print(f"  Cool set to: {s['cool_setpoint_f']}F")
            print(f"  Eco:         {s['eco_mode']}")

    elif cmd == "set-temp":
        if len(sys.argv) < 3:
            print("Usage: set-temp <temp_F> [device_index]")
            sys.exit(1)
        temp_f = float(sys.argv[2])
        idx = int(sys.argv[3]) if len(sys.argv) > 3 else 0

        # Auto-detect mode and set appropriate setpoint
        statuses = await client.get_status(idx)
        mode = statuses[0]["mode"]
        if mode == "HEAT":
            await client.set_heat(idx, temp_f)
            print(f"Heat setpoint set to {temp_f}F ({_f_to_c(temp_f)}C)")
        elif mode == "COOL":
            await client.set_cool(idx, temp_f)
            print(f"Cool setpoint set to {temp_f}F ({_f_to_c(temp_f)}C)")
        elif mode == "HEATCOOL":
            print(f"In HEATCOOL mode. Use set-mode HEAT or COOL first, or set range manually.")
        else:
            print(f"Thermostat is in {mode} mode. Set mode to HEAT or COOL first.")

    elif cmd == "set-mode":
        if len(sys.argv) < 3:
            print("Usage: set-mode <HEAT|COOL|HEATCOOL|OFF> [device_index]")
            sys.exit(1)
        mode = sys.argv[2].upper()
        idx = int(sys.argv[3]) if len(sys.argv) > 3 else 0
        await client.set_mode(idx, mode)
        print(f"Mode set to {mode}")

    elif cmd == "set-eco":
        if len(sys.argv) < 3:
            print("Usage: set-eco <on|off> [device_index]")
            sys.exit(1)
        enabled = sys.argv[2].lower() in ("on", "true", "1", "yes")
        idx = int(sys.argv[3]) if len(sys.argv) > 3 else 0
        await client.set_eco(idx, enabled)
        print(f"Eco mode {'enabled' if enabled else 'disabled'}")

    else:
        print(f"Unknown command: {cmd}")
        print("Commands: devices, status, set-temp, set-mode, set-eco")
        sys.exit(1)


if __name__ == "__main__":
    import asyncio
    asyncio.run(_cli_main())
