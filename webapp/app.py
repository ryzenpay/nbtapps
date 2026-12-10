# SPDX-License-Identifier: LicenseRef-PolyForm-Strict-1.0.0
"""NBTApps FastAPI Web Application."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .catalogue import CatalogueClient, CatalogueError, compare_semver
from .discovery import discover_car_network, is_supported_nbtevo_firmware
from .headunit import HeadUnitClient, HeadUnitError

STATIC_DIR = Path(__file__).resolve().parent / "static"

catalogue = CatalogueClient()
headunit = HeadUnitClient()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    headunit.disconnect()


app = FastAPI(title="NBTApps Web", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _wrap_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (HeadUnitError, CatalogueError)):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


# --- Request models ---


class ConnectRequest(BaseModel):
    host: str = "169.254.199.99"
    user: str = "root"
    password: str | None = None
    key_path: str | None = None


class AutostartRequest(BaseModel):
    on: bool


class InstallRequest(BaseModel):
    package_id: str
    version: str | None = None


class RemoveRequest(BaseModel):
    package_id: str
    delete_data: bool = False


class SettingsUpdateRequest(BaseModel):
    values: dict[str, Any]


class CheckFixRequest(BaseModel):
    id: str
    token: str


class ForgetPhoneRequest(BaseModel):
    id: str | None = None
    all: bool = False


class TerminalRequest(BaseModel):
    command: str


class GatewayConfigRequest(BaseModel):
    gateway_ip: str | None = None


# --- Frontend ---


@app.get("/", include_in_schema=False)
async def index_page():
    return FileResponse(STATIC_DIR / "index.html")


# --- Connection ---


@app.get("/api/connection")
async def get_connection():
    return await asyncio.to_thread(headunit.connection_info)


@app.post("/api/connection/connect")
async def connect_headunit(req: ConnectRequest):
    try:
        return await asyncio.to_thread(
            headunit.connect,
            host=req.host,
            user=req.user,
            password=req.password,
            key_path=req.key_path,
        )
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/connection/disconnect")
async def disconnect_headunit():
    await asyncio.to_thread(headunit.disconnect)
    return {"connected": False}


# --- Head unit overview & controls ---


@app.get("/api/headunit/overview")
async def headunit_overview():
    conn = await asyncio.to_thread(headunit.connection_info)
    if not conn["connected"]:
        return {"connection": conn, "agent_running": False}

    def fetch_all() -> dict[str, Any]:
        out: dict[str, Any] = {"connection": conn, "agent_running": False}
        try:
            out["info"] = headunit.info()
            out["agent_running"] = True
        except HeadUnitError as exc:
            out["agent_error"] = str(exc)
            return out

        for key, fn in (
            ("packages", headunit.packages),
            ("autostart", headunit.autostart_get),
            ("serial", headunit.serial_status),
            ("phones", headunit.phones_list),
            ("job", headunit.job_status),
        ):
            try:
                out[key] = fn()
            except HeadUnitError as exc:
                out[f"{key}_error"] = str(exc)
        return out

    return await asyncio.to_thread(fetch_all)


@app.post("/api/headunit/agent/start")
async def start_agent():
    try:
        return await asyncio.to_thread(headunit.agent_start)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/headunit/agent/stop")
async def stop_agent():
    try:
        return await asyncio.to_thread(headunit.agent_stop)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/headunit/autostart")
async def set_autostart(req: AutostartRequest):
    try:
        return await asyncio.to_thread(headunit.autostart_set, req.on)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/headunit/setup-plugin")
async def setup_plugin_and_autostart():
    """Download and install org.nbtapp.plugin and enable autostart (Android 'Start with the car' flow)."""
    try:
        dl = await catalogue.download_package("org.nbtapp.plugin")
        install_res = await asyncio.to_thread(
            headunit.install_packages,
            [dl],
            [f"org.nbtapp.plugin@{dl['version']}"],
        )
        autostart_res = await asyncio.to_thread(headunit.autostart_set, True)
        info_res = await asyncio.to_thread(headunit.info)
        return {
            "ok": True,
            "version": dl["version"],
            "install": install_res,
            "autostart": autostart_res,
            "info": info_res,
        }
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/headunit/restart-hmi")
async def restart_hmi():
    try:
        return await asyncio.to_thread(headunit.restart_hmi)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/headunit/serial/reset")
async def serial_reset():
    try:
        return await asyncio.to_thread(headunit.serial_reset)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/headunit/serial/dial")
async def serial_dial():
    try:
        return await asyncio.to_thread(headunit.serial_dial)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/headunit/phones/forget")
async def forget_phone(req: ForgetPhoneRequest):
    try:
        return await asyncio.to_thread(headunit.phones_forget, req.id, req.all)
    except Exception as exc:
        raise _wrap_error(exc)


# --- Catalogue & Packages ---


@app.get("/api/catalogue")
async def get_catalogue(refresh: bool = Query(default=False)):
    try:
        idx = await catalogue.get_index(force=refresh)
    except Exception as exc:
        raise _wrap_error(exc)

    installed_map: dict[str, dict[str, Any]] = {}
    if await asyncio.to_thread(headunit.is_connected):
        try:
            plist = await asyncio.to_thread(headunit.packages)
            for item in plist.get("packages") or []:
                if isinstance(item, dict) and item.get("id"):
                    installed_map[item["id"]] = item
        except Exception:
            pass
        try:
            info = await asyncio.to_thread(headunit.info)
            agent_ver = info.get("agentVersion")
            if agent_ver and "org.nbtapp.agent" not in installed_map:
                installed_map["org.nbtapp.agent"] = {
                    "id": "org.nbtapp.agent",
                    "version": agent_ver,
                }
        except Exception:
            pass

    enriched = []
    for pkg in idx["packages"]:
        p = dict(pkg)
        inst = installed_map.get(pkg["id"])
        if inst:
            inst_ver = inst.get("version")
            p["installed"] = True
            p["installedVersion"] = inst_ver
            p["updateAvailable"] = bool(
                inst_ver and p.get("latest") and compare_semver(p["latest"], inst_ver) > 0
            )
        else:
            p["installed"] = False
            p["installedVersion"] = None
            p["updateAvailable"] = False
        enriched.append(p)

    return {**idx, "packages": enriched}


@app.get("/api/catalogue/{package_id}")
async def get_package_details(package_id: str):
    try:
        return await catalogue.get_details(package_id)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/packages/install")
async def install_package(req: InstallRequest):
    try:
        # Download requested package + recursively resolve any catalogue dependencies
        downloaded: dict[str, dict[str, Any]] = {}
        queue: list[tuple[str, str | None]] = [(req.package_id, req.version)]
        while queue:
            pid, ver = queue.pop(0)
            if pid in downloaded:
                continue
            dl = await catalogue.download_package(pid, ver)
            downloaded[pid] = dl
            reqs = dl["manifest"].get("requires") or {}
            dep_pkgs = reqs.get("packages") if isinstance(reqs, dict) else None
            if isinstance(dep_pkgs, dict):
                for dep_id in dep_pkgs.keys():
                    if dep_id not in downloaded:
                        queue.append((dep_id, None))

        primary = downloaded[req.package_id]
        res = await asyncio.to_thread(
            headunit.install_packages,
            list(downloaded.values()),
            [f"{req.package_id}@{primary['version']}"],
        )
        return {"ok": True, "package": req.package_id, "version": primary["version"], "result": res}
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/packages/remove")
async def remove_package(req: RemoveRequest):
    try:
        res = await asyncio.to_thread(headunit.remove_packages, [req.package_id], req.delete_data)
        return {"ok": True, "package": req.package_id, "result": res}
    except Exception as exc:
        raise _wrap_error(exc)


# --- Package settings ---


@app.get("/api/packages/{package_id}/settings")
async def get_package_settings(package_id: str):
    try:
        return await asyncio.to_thread(headunit.settings_get, package_id)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/packages/{package_id}/settings")
async def update_package_settings(package_id: str, req: SettingsUpdateRequest):
    try:
        return await asyncio.to_thread(headunit.settings_set, package_id, req.values)
    except Exception as exc:
        raise _wrap_error(exc)


# --- Package & Agent logs ---


@app.get("/api/packages/{package_id}/logs")
async def list_package_logs(package_id: str):
    try:
        return await asyncio.to_thread(headunit.logs_list, package_id)
    except Exception as exc:
        raise _wrap_error(exc)


@app.get("/api/packages/{package_id}/logs/pull")
async def pull_package_log(package_id: str, path: str = Query(...)):
    try:
        text = await asyncio.to_thread(headunit.logs_pull, package_id, path)
        return PlainTextResponse(text)
    except Exception as exc:
        raise _wrap_error(exc)


# --- Compatibility checks ---


@app.get("/api/checks")
async def run_checks():
    try:
        return await asyncio.to_thread(headunit.checks_run)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/checks/fix")
async def fix_check(req: CheckFixRequest):
    try:
        return await asyncio.to_thread(headunit.checks_fix, req.id, req.token)
    except Exception as exc:
        raise _wrap_error(exc)


# --- Terminal & Diagnostics ---


@app.post("/api/terminal/exec")
async def terminal_exec(req: TerminalRequest):
    try:
        return await asyncio.to_thread(headunit.shell_exec, req.command)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/terminal/probe")
async def terminal_probe():
    try:
        out = await asyncio.to_thread(headunit.run_probe)
        return {"output": out}
    except Exception as exc:
        raise _wrap_error(exc)


# --- Car Discovery & Configuration ---


@app.get("/api/discover")
async def discover_car():
    try:
        return await asyncio.to_thread(discover_car_network)
    except Exception as exc:
        raise _wrap_error(exc)


@app.get("/api/headunit/config")
async def get_headunit_config():
    try:
        disc = await asyncio.to_thread(discover_car_network)
        hu_cfg: dict[str, Any] = {}
        if await asyncio.to_thread(headunit.is_connected):
            hu_cfg = await asyncio.to_thread(headunit.get_car_config)
        fw = hu_cfg.get("firmware")
        return {
            "discovery": disc,
            "firmware": fw,
            "firmware_supported": is_supported_nbtevo_firmware(fw),
            "gateway_ip": hu_cfg.get("gateway_ip"),
            "id5_files": hu_cfg.get("id5_files") or [],
        }
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/headunit/config/gateway")
async def set_headunit_gateway(req: GatewayConfigRequest):
    try:
        return await asyncio.to_thread(headunit.set_gateway_ip, req.gateway_ip)
    except Exception as exc:
        raise _wrap_error(exc)


@app.post("/api/headunit/config/auto-configure")
async def auto_configure_headunit():
    """Discover the BMW ZGW gateway via UDP 6811 and write /var/opt/hmi/data/ID5/gateway-ip.txt."""
    try:
        disc = await asyncio.to_thread(discover_car_network)
        gw = disc.get("primary_gateway")
        if not gw or not gw.get("ip"):
            raise HeadUnitError("No BMW diagnostic gateway (ZGW) replied on UDP 6811. Make sure ignition is on and ENET is plugged in.")
        saved = await asyncio.to_thread(headunit.set_gateway_ip, gw["ip"])
        return {"ok": True, "gateway": gw, "saved": saved}
    except Exception as exc:
        raise _wrap_error(exc)
