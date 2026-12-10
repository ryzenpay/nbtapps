# NBTApps Web

A Python FastAPI web application that replaces the NBTApps Android app for managing a BMW NBT Evo head unit over an ENET (OBD2-to-Ethernet) SSH connection.

## Features

- **Head Unit Control:** Connect over ENET/SSH using a single multiplexed SSH `ControlMaster` connection (avoiding NBT Evo's SSH rate limit), view agent profile & storage, toggle **Start with the car (autostart)**, one-click **Install iDrive Plugin & Enable Autostart**, start/stop `nbtagent`, inspect Bluetooth serial status, forget paired phones, and **Restart iDrive**.
- **Signed Catalogue:** Fetches `https://catalogue.nbtapps.com/v1/index.json` and verifies its Ed25519 signature against the official index key. Downloads `.nbtpkg` archives with SHA-256 and Ed25519 manifest signature verification, resolves dependencies, and installs/updates/removes packages via `nbtctl`.
- **Settings & Logs:** Edit per-package settings (`settings.get` / `settings.set`) and pull agent/package logs (`files.list` / `nbtctl pull`).
- **Compatibility Checks:** Run `checks.run` and apply `checks.fix`.
- **Head Unit Terminal:** Run commands on `hu-omap` and execute `hu_probe.sh`.

## Run locally

```sh
python3 -m venv webapp/.venv
webapp/.venv/bin/pip install -r webapp/requirements.txt
webapp/.venv/bin/uvicorn webapp.app:app --host 127.0.0.1 --port 8000
```

Then open <http://127.0.0.1:8000> in your browser.
