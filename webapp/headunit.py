# SPDX-License-Identifier: LicenseRef-PolyForm-Strict-1.0.0
"""Head unit controller over a persistent multiplexed SSH connection (ENET)."""

from __future__ import annotations

import json
import os
import pty
import select
import shlex
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

HU_LD_LIBRARY_PATH = "/lib:/usr/lib:/opt/os/lib:/opt/sys/lib:/opt/core/lib:/opt/car/lib"
HU_PATH = "/bin:/usr/bin:/opt/os/bin:/opt/sys/bin:/opt/core/bin:/opt/car/bin"
HU_STAGING_DIR = "/var/opt/nbtapp/webapp-staging"
PROBE_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "headunit" / "agent" / "hu_probe.sh"


class HeadUnitError(RuntimeError):
    pass


class HeadUnitClient:
    """Manages one multiplexed SSH ControlMaster to the BMW NBT Evo head unit."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._host: str = "169.254.199.99"
        self._user: str = "root"
        self._password: str | None = None
        self._key_path: str | None = None
        self._sock_path: str = os.path.join(tempfile.gettempdir(), f"nbtapps_web_{os.getpid()}.sock")
        self._master_pid: int | None = None
        self._master_fd: int | None = None
        self._nbtctl_path: str | None = None
        self._connected_at: float | None = None
        self._last_alive: float | None = None
        self._disconnect_reason: str | None = None
        self._probe_stop = threading.Event()
        self._probe_thread: threading.Thread | None = None

    @property
    def target(self) -> str:
        return f"{self._user}@{self._host}"

    def is_connected(self) -> bool:
        with self._lock:
            if not os.path.exists(self._sock_path):
                return False
            chk = subprocess.run(
                ["ssh", "-S", self._sock_path, "-O", "check", self.target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return chk.returncode == 0

    def connection_info(self) -> dict[str, Any]:
        with self._lock:
            connected = self.is_connected()
            if not connected and self._connected_at is not None:
                # Master died between probes
                self._cleanup_locked("SSH connection lost")
            return {
                "connected": connected,
                "host": self._host,
                "user": self._user,
                "nbtctl": self._nbtctl_path if connected else None,
                "connected_at": self._connected_at if connected else None,
                "last_alive": self._last_alive if connected else None,
                "disconnect_reason": None if connected else self._disconnect_reason,
            }

    def _cleanup_locked(self, reason: str | None = None) -> None:
        self._probe_stop.set()
        if os.path.exists(self._sock_path):
            subprocess.run(
                ["ssh", "-S", self._sock_path, "-O", "exit", self.target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = None
        if self._master_pid is not None:
            try:
                os.waitpid(self._master_pid, os.WNOHANG)
            except ChildProcessError:
                pass
            self._master_pid = None
        if os.path.exists(self._sock_path):
            try:
                os.unlink(self._sock_path)
            except OSError:
                pass
        self._nbtctl_path = None
        self._connected_at = None
        self._last_alive = None
        if reason is not None:
            self._disconnect_reason = reason

    def disconnect(self, reason: str | None = None) -> None:
        with self._lock:
            self._cleanup_locked(reason=reason)

    def _start_liveness_probe(self) -> None:
        self._probe_stop = threading.Event()
        stop_ev = self._probe_stop

        def loop() -> None:
            while not stop_ev.wait(5.0):
                # Skip probe if an operation (upload/install) currently holds the lock
                if not self._lock.acquire(blocking=False):
                    continue
                try:
                    if stop_ev.is_set() or self._connected_at is None:
                        return
                    try:
                        r = subprocess.run(
                            ["ssh", "-S", self._sock_path, "-o", "ConnectTimeout=3", self.target, "true"],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=4.0,
                        )
                        alive = r.returncode == 0
                    except (subprocess.TimeoutExpired, OSError):
                        alive = False

                    if alive:
                        self._last_alive = time.time()
                    else:
                        self._cleanup_locked("SSH connection dropped (head unit unreachable or restarted)")
                        return
                finally:
                    self._lock.release()

        self._probe_thread = threading.Thread(target=loop, name="nbt-ssh-probe", daemon=True)
        self._probe_thread.start()

    def connect(
        self,
        host: str = "169.254.199.99",
        user: str = "root",
        password: str | None = None,
        key_path: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.disconnect()
            self._host = host.strip()
            self._user = user.strip() or "root"
            self._password = password
            self._key_path = key_path.strip() if key_path else None

            # Warm ARP if needed (BMW ENET gateway often drops the first packet)
            subprocess.run(
                ["ping", "-c", "2", "-W", "1000", self._host],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            ssh_args = [
                "ssh",
                "-M",
                "-S",
                self._sock_path,
                "-N",
                "-o",
                "ConnectTimeout=10",
                "-o",
                "StrictHostKeyChecking=no",
                "-o",
                "HostKeyAlgorithms=+ssh-rsa",
                "-o",
                "PubkeyAcceptedAlgorithms=+ssh-rsa",
                "-o",
                "ServerAliveInterval=5",
                "-o",
                "ServerAliveCountMax=2",
            ]
            if self._key_path:
                ssh_args += ["-i", self._key_path, "-o", "BatchMode=yes"]
            elif self._password is not None:
                ssh_args += ["-o", "PreferredAuthentications=password,keyboard-interactive"]
            else:
                ssh_args += ["-o", "BatchMode=yes"]
            ssh_args.append(self.target)

            pid, master_fd = pty.fork()
            if pid == 0:
                os.execvp("ssh", ssh_args)

            self._master_pid = pid
            self._master_fd = master_fd

            sent_pw = False
            buf = b""
            deadline = time.time() + 18.0
            while time.time() < deadline:
                if os.path.exists(self._sock_path):
                    chk = subprocess.run(
                        ["ssh", "-S", self._sock_path, "-O", "check", self.target],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    if chk.returncode == 0:
                        self._connected_at = time.time()
                        self._last_alive = self._connected_at
                        self._disconnect_reason = None
                        self._nbtctl_path = self._discover_nbtctl()
                        self._start_liveness_probe()
                        return self.connection_info()

                r, _, _ = select.select([master_fd], [], [], 0.2)
                if master_fd in r:
                    try:
                        chunk = os.read(master_fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk
                    if self._password is not None and not sent_pw and b"assword:" in buf:
                        os.write(master_fd, (self._password + "\n").encode("utf-8"))
                        sent_pw = True

            err = buf.decode("utf-8", errors="replace").strip()
            self.disconnect()
            raise HeadUnitError(f"SSH connection to {self.target} failed: {err or 'timed out'}")

    def _require_connected(self) -> None:
        if not self.is_connected():
            raise HeadUnitError("Not connected to head unit. Connect over ENET/SSH first.")

    def _ssh_exec(
        self,
        remote_cmd: str,
        stdin_bytes: bytes | None = None,
        stdin_path: str | None = None,
        timeout: float = 60.0,
    ) -> subprocess.CompletedProcess[bytes]:
        with self._lock:
            self._require_connected()
            cmd = ["ssh", "-S", self._sock_path, self.target, remote_cmd]
            try:
                if stdin_path is not None:
                    with open(stdin_path, "rb") as fin:
                        res = subprocess.run(cmd, stdin=fin, capture_output=True, timeout=timeout)
                else:
                    res = subprocess.run(
                        cmd,
                        input=stdin_bytes if stdin_bytes is not None else b"",
                        capture_output=True,
                        timeout=timeout,
                    )
            except subprocess.TimeoutExpired:
                self._cleanup_locked("SSH command timed out — connection dropped")
                raise HeadUnitError("SSH command timed out — connection dropped")

            if res.returncode == 255:
                err = res.stderr.decode("utf-8", errors="replace").strip()
                self._cleanup_locked(f"SSH connection dropped: {err}" if err else "SSH connection dropped")
                raise HeadUnitError(self._disconnect_reason or "SSH connection dropped")

            self._last_alive = time.time()
            return res

    def omap_exec(self, script: str, timeout: float = 60.0) -> subprocess.CompletedProcess[bytes]:
        wrapped = (
            f"export LD_LIBRARY_PATH={HU_LD_LIBRARY_PATH}; "
            f"export PATH={HU_PATH}; "
            f"{script}"
        )
        remote = f"on -f /net/hu-omap/ /bin/ksh -c {shlex.quote(wrapped)}"
        return self._ssh_exec(remote, timeout=timeout)

    def _discover_nbtctl(self) -> str | None:
        r = self.omap_exec(
            "ver=$(cat /var/opt/nbtapp/agent/current 2>/dev/null); "
            "if [ -n \"$ver\" ] && [ -x \"/var/opt/nbtapp/agent/$ver/nbtctl\" ]; then "
            "  echo \"/var/opt/nbtapp/agent/$ver/nbtctl\"; "
            "else "
            "  ls /var/opt/nbtapp/agent/*/nbtctl 2>/dev/null | tail -n 1; "
            "fi"
        )
        path = r.stdout.decode("utf-8", errors="replace").strip()
        return path or None

    def _nbtctl(self) -> str:
        if not self._nbtctl_path:
            self._nbtctl_path = self._discover_nbtctl()
        if not self._nbtctl_path:
            raise HeadUnitError("NBTApps Agent is not installed on this head unit (/var/opt/nbtapp/agent).")
        return self._nbtctl_path

    def call_rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
        ctl = self._nbtctl()
        if params is not None:
            payload = json.dumps(params, separators=(",", ":"))
            cmd = f"{shlex.quote(ctl)} call {shlex.quote(method)} {shlex.quote(payload)}"
        else:
            cmd = f"{shlex.quote(ctl)} call {shlex.quote(method)}"
        r = self.omap_exec(cmd, timeout=timeout)
        out = r.stdout.decode("utf-8", errors="replace").strip()
        err = r.stderr.decode("utf-8", errors="replace").strip()
        if r.returncode != 0:
            raise HeadUnitError(err or out or f"nbtctl call {method} failed (exit {r.returncode})")
        if not out:
            return {}
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return {"raw": out}

    # --- High-level Agent operations ---

    def info(self) -> dict[str, Any]:
        return self.call_rpc("info.get")

    def packages(self) -> dict[str, Any]:
        return self.call_rpc("packages.list")

    def sources(self) -> dict[str, Any]:
        return self.call_rpc("sources.list")

    def autostart_get(self) -> dict[str, Any]:
        return self.call_rpc("autostart.get")

    def autostart_set(self, enabled: bool) -> dict[str, Any]:
        return self.call_rpc("autostart.set", {"on": bool(enabled)})

    def checks_run(self) -> dict[str, Any]:
        return self.call_rpc("checks.run")

    def checks_fix(self, check_id: str, token: str) -> dict[str, Any]:
        return self.call_rpc("checks.fix", {"id": check_id, "token": token}, timeout=60.0)

    def settings_get(self, package_id: str) -> dict[str, Any]:
        return self.call_rpc("settings.get", {"package": package_id})

    def settings_set(self, package_id: str, values: dict[str, Any]) -> dict[str, Any]:
        return self.call_rpc("settings.set", {"package": package_id, "values": values})

    def logs_list(self, package_id: str) -> dict[str, Any]:
        return self.call_rpc("files.list", {"package": package_id, "area": "logs"})

    def logs_pull(self, package_id: str, path: str) -> str:
        ctl = self._nbtctl()
        tmp_out = "/tmp/nbtapp_web_pull.tmp"
        cmd = (
            f"rm -f {tmp_out}; "
            f"{shlex.quote(ctl)} pull {shlex.quote(package_id)} {shlex.quote(path)} --out {tmp_out} >/dev/null 2>&1; "
            f"rc=$?; "
            f"if [ $rc -eq 0 ]; then cat {tmp_out}; fi; "
            f"rm -f {tmp_out}; exit $rc"
        )
        r = self.omap_exec(cmd, timeout=60.0)
        if r.returncode != 0:
            err = r.stderr.decode("utf-8", errors="replace").strip()
            raise HeadUnitError(err or f"Failed to pull log {path} from {package_id}")
        return r.stdout.decode("utf-8", errors="replace")

    def phones_list(self) -> dict[str, Any]:
        return self.call_rpc("phones.list")

    def phones_forget(self, phone_id: str | None = None, forget_all: bool = False) -> dict[str, Any]:
        if forget_all:
            return self.call_rpc("phones.forget", {"all": True})
        if not phone_id:
            raise HeadUnitError("phone_id or forget_all is required")
        return self.call_rpc("phones.forget", {"id": phone_id})

    def serial_status(self) -> dict[str, Any]:
        return self.call_rpc("serial.status")

    def serial_reset(self) -> dict[str, Any]:
        return self.call_rpc("serial.reset")

    def serial_dial(self) -> dict[str, Any]:
        return self.call_rpc("serial.dial")

    def job_status(self) -> dict[str, Any]:
        return self.call_rpc("job.status")

    def job_cancel(self) -> dict[str, Any]:
        return self.call_rpc("job.cancel")

    def restart_hmi(self) -> dict[str, Any]:
        return self.call_rpc("system.restart", {"kind": "hmi"})

    def agent_stop(self) -> dict[str, Any]:
        ctl = self._nbtctl()
        r = self.omap_exec(f"{shlex.quote(ctl)} stop")
        return {
            "returncode": r.returncode,
            "output": (r.stdout + r.stderr).decode("utf-8", errors="replace").strip(),
        }

    def agent_start(self) -> dict[str, Any]:
        r = self.omap_exec(
            "/var/opt/nbtapp/agent/launcher </dev/null >/dev/null 2>&1 & "
            "sleep 3; "
            "cat /tmp/nbtapp/log/agent.log 2>&1"
        )
        self._nbtctl_path = self._discover_nbtctl()
        return {
            "returncode": r.returncode,
            "log": r.stdout.decode("utf-8", errors="replace"),
        }

    def upload_file(self, local_path: str, remote_omap_path: str) -> None:
        # Run cat on hu-omap directly so symlinks like /var -> /fs/sda1 resolve on hu-omap, not hu-jacinto.
        remote = f"on -f /net/hu-omap/ /bin/ksh -c {shlex.quote('cat > ' + shlex.quote(remote_omap_path))}"
        r = self._ssh_exec(remote, stdin_path=local_path, timeout=180.0)
        if r.returncode != 0:
            raise HeadUnitError(
                f"Failed to upload {os.path.basename(local_path)}: {r.stderr.decode('utf-8', errors='replace')}"
            )

    def install_packages(
        self,
        local_archives: list[dict[str, Any]],
        targets: list[str],
        remove_ids: list[str] | None = None,
        delete_data: bool = False,
    ) -> dict[str, Any]:
        ctl = self._nbtctl()
        # Stage archives on /var/opt (469 MB free) rather than /tmp (14 MB RAM disk)
        r = self.omap_exec(f"rm -rf {HU_STAGING_DIR} && mkdir -p {HU_STAGING_DIR}")
        if r.returncode != 0:
            raise HeadUnitError(f"Failed to prepare staging dir: {r.stderr.decode('utf-8', errors='replace')}")

        try:
            for item in local_archives:
                remote_path = f"{HU_STAGING_DIR}/{item['filename']}"
                self.upload_file(item["path"], remote_path)

            args = [shlex.quote(ctl), "install", "--from", shlex.quote(HU_STAGING_DIR)]
            for t in targets:
                args.append(shlex.quote(t))
            for rem in (remove_ids or []):
                args.extend(["--remove", shlex.quote(rem)])
            if delete_data:
                args.append("--delete-data")

            res = self.omap_exec(" ".join(args), timeout=300.0)
            out = res.stdout.decode("utf-8", errors="replace").strip()
            err = res.stderr.decode("utf-8", errors="replace").strip()
            if res.returncode != 0:
                raise HeadUnitError(err or out or f"nbtctl install failed (exit {res.returncode})")
            return {"ok": True, "output": out, "stderr": err}
        finally:
            self.omap_exec(f"rm -rf {HU_STAGING_DIR}", timeout=15.0)

    def remove_packages(self, package_ids: list[str], delete_data: bool = False) -> dict[str, Any]:
        ctl = self._nbtctl()
        args = [shlex.quote(ctl), "remove"]
        if delete_data:
            args.append("--delete-data")
        for pid in package_ids:
            args.append(shlex.quote(pid))
        res = self.omap_exec(" ".join(args), timeout=120.0)
        out = res.stdout.decode("utf-8", errors="replace").strip()
        err = res.stderr.decode("utf-8", errors="replace").strip()
        if res.returncode != 0:
            raise HeadUnitError(err or out or f"nbtctl remove failed (exit {res.returncode})")
        return {"ok": True, "output": out, "stderr": err}

    def shell_exec(self, command: str, timeout: float = 30.0) -> dict[str, Any]:
        r = self.omap_exec(command, timeout=timeout)
        return {
            "returncode": r.returncode,
            "stdout": r.stdout.decode("utf-8", errors="replace"),
            "stderr": r.stderr.decode("utf-8", errors="replace"),
        }

    def run_probe(self) -> str:
        if not PROBE_SCRIPT_PATH.is_file():
            raise HeadUnitError(f"hu_probe.sh not found at {PROBE_SCRIPT_PATH}")
        r = self._ssh_exec(
            "on -f /net/hu-omap/ /bin/ksh",
            stdin_path=str(PROBE_SCRIPT_PATH),
            timeout=60.0,
        )
        return r.stdout.replace(b"\x00", b"").decode("utf-8", errors="replace")

    def get_car_config(self) -> dict[str, Any]:
        """Read NBTevo firmware version, saved gateway-ip.txt, and ID5 app config files."""
        r = self.omap_exec(
            "echo '===FW==='; cat /opt/sys/etc/nbt_version.txt 2>/dev/null; echo ''; "
            "echo '===GW==='; cat /var/opt/hmi/data/ID5/gateway-ip.txt 2>/dev/null; echo ''; "
            "echo '===FILES==='; ls -1 /var/opt/hmi/data/ID5 2>/dev/null"
        )
        text = r.stdout.decode("utf-8", errors="replace")
        fw = ""
        gw = ""
        files: list[str] = []
        section = None
        for line in text.splitlines():
            if line in ("===FW===", "===GW===", "===FILES==="):
                section = line
                continue
            val = line.strip()
            if not val:
                continue
            if section == "===FW===" and not fw:
                fw = val
            elif section == "===GW===" and not gw:
                gw = val
            elif section == "===FILES===":
                files.append(val)
        return {
            "firmware": fw or None,
            "gateway_ip": gw or None,
            "id5_files": files,
        }

    def set_gateway_ip(self, ip: str | None) -> dict[str, Any]:
        """Write or remove /var/opt/hmi/data/ID5/gateway-ip.txt on hu-omap."""
        path = "/var/opt/hmi/data/ID5/gateway-ip.txt"
        if not ip or not ip.strip():
            r = self.omap_exec(f"rm -f {path}")
            if r.returncode != 0:
                raise HeadUnitError(r.stderr.decode("utf-8", errors="replace").strip() or "Failed to clear gateway-ip.txt")
            return {"gateway_ip": None}
        clean = ip.strip()
        if not all(c in "0123456789." for c in clean) or clean.count(".") != 3:
            raise HeadUnitError(f"Invalid IPv4 address: {clean}")
        r = self.omap_exec(f"mkdir -p /var/opt/hmi/data/ID5 && echo {shlex.quote(clean)} > {path} && cat {path}")
        if r.returncode != 0:
            raise HeadUnitError(r.stderr.decode("utf-8", errors="replace").strip() or "Failed to write gateway-ip.txt")
        return {"gateway_ip": r.stdout.decode("utf-8", errors="replace").strip()}
