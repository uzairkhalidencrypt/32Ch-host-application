"""
ESP32-C3 Wi-Fi AP HTTP Management Client (default http://192.168.4.1/).

Supports:
  - GET /api/status  (JSON runtime telemetry: tcp_payloads, eeg_frames, rx_dropped, spi_bad, spi_drop, etc.)
  - POST /save       (NVS AP config: ssid 1..32B, password 8..63B or clear_pass=1, port 1..65535 != 80)
  - POST /reset      (restore AP defaults & reboot)
"""

from dataclasses import dataclass
import json
import urllib.parse
import urllib.request


@dataclass(slots=True)
class EspStatus:
    fw: str = ""
    stm32: str = ""
    mode: str = ""
    uptime_s: int = 0
    ssid: str = ""
    port: int = 3333
    auth: str = ""
    client_busy: bool = False
    sta: int = 0
    sessions: int = 0
    takeovers: int = 0
    tcp_payloads: int = 0
    eeg_frames: int = 0
    rx_dropped: int = 0
    spi_bad: int = 0
    spi_drop: int = 0


class EspHttpClient:
    """HTTP management interface for the ESP32-C3 Wi-Fi bridge."""

    def __init__(self, base_url: str = "http://192.168.4.1", timeout_s: float = 2.5) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def get_status(self) -> EspStatus:
        url = f"{self.base_url}/api/status"
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        return EspStatus(
            fw=str(raw.get("fw", "")),
            stm32=str(raw.get("stm32", "")),
            mode=str(raw.get("mode", "")),
            uptime_s=int(raw.get("uptime_s", 0)),
            ssid=str(raw.get("ssid", "")),
            port=int(raw.get("port", 3333)),
            auth=str(raw.get("auth", "")),
            client_busy=bool(raw.get("client_busy", False)),
            sta=int(raw.get("sta", 0)),
            sessions=int(raw.get("sessions", 0)),
            takeovers=int(raw.get("takeovers", 0)),
            tcp_payloads=int(raw.get("tcp_payloads", 0)),
            eeg_frames=int(raw.get("eeg_frames", 0)),
            rx_dropped=int(raw.get("rx_dropped", 0)),
            spi_bad=int(raw.get("spi_bad", 0)),
            spi_drop=int(raw.get("spi_drop", 0)),
        )

    def save_config(
        self,
        ssid: str,
        port: int,
        password: str = "",
        clear_pass: bool = False,
    ) -> str:
        ssid_bytes = ssid.encode("utf-8")
        if not (1 <= len(ssid_bytes) <= 32):
            raise ValueError("SSID must be 1..32 bytes")
        if not (1 <= port <= 65535) or port == 80:
            raise ValueError("TCP port must be 1..65535 and cannot be 80")
        if password:
            pw_bytes = password.encode("utf-8")
            if not (8 <= len(pw_bytes) <= 63):
                raise ValueError("Password must be 8..63 bytes")

        form: dict[str, str] = {"ssid": ssid, "port": str(port)}
        if clear_pass:
            form["clear_pass"] = "1"
        elif password:
            form["password"] = password

        encoded = urllib.parse.urlencode(form).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/save",
            data=encoded,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            return resp.read().decode("utf-8", errors="replace")

    def reset_defaults(self) -> str:
        req = urllib.request.Request(f"{self.base_url}/reset", data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            return resp.read().decode("utf-8", errors="replace")
