"""USB CDC (Virtual COM Port) transport built on pyserial."""

from dataclasses import dataclass
from ..protocol.constants import TransportType
from .base import BaseTransport

try:
    import serial
    import serial.tools.list_ports

    HAS_PYSERIAL = True
except ImportError:  # pragma: no cover - optional in headless test container
    serial = None  # type: ignore[assignment]
    HAS_PYSERIAL = False


@dataclass(slots=True)
class SerialPortInfo:
    device: str
    description: str
    hwid: str


def list_serial_ports() -> list[SerialPortInfo]:
    """Enumerate available USB CDC / serial ports on Windows, macOS, and Linux."""
    if not HAS_PYSERIAL:
        return []
    ports = serial.tools.list_ports.comports()
    return [
        SerialPortInfo(
            device=p.device,
            description=p.description or p.device,
            hwid=p.hwid or "",
        )
        for p in sorted(ports, key=lambda x: x.device)
    ]


class SerialTransport(BaseTransport):
    """
    USB CDC Virtual COM Port transport.

    Note: Per protocol spec (p.2), baud rate does not limit USB CDC acquisition bandwidth;
    115200/921600 is used only for CDC line coding compatibility.
    """

    transport_type = TransportType.USB_CDC

    def __init__(self, port: str, baudrate: int = 921600, timeout_s: float = 0.01) -> None:
        self.port = port
        self.baudrate = baudrate
        self.timeout_s = timeout_s
        self._ser: object | None = None

    def connect(self) -> None:
        if not HAS_PYSERIAL:
            raise RuntimeError("pyserial is not installed. Run: pip install pyserial")
        if self._ser is not None and getattr(self._ser, "is_open", False):
            return
        ser = serial.Serial(
            port=self.port,
            baudrate=self.baudrate,
            timeout=self.timeout_s,
            write_timeout=1.0,
        )
        try:
            ser.set_buffer_size(rx_size=262144, tx_size=32768)
        except Exception:
            pass  # set_buffer_size is Windows-only in pyserial
        ser.reset_input_buffer()
        self._ser = ser

    def disconnect(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()  # type: ignore[attr-defined]
            finally:
                self._ser = None

    def is_connected(self) -> bool:
        return self._ser is not None and bool(getattr(self._ser, "is_open", False))

    def read_chunk(self, max_bytes: int = 16384) -> bytes:
        if not self.is_connected():
            raise ConnectionError("Serial port is not connected")
        try:
            waiting = getattr(self._ser, "in_waiting", 0)
            to_read = max(1, min(max_bytes, waiting)) if waiting > 0 else min(max_bytes, 4096)
            data = self._ser.read(to_read)  # type: ignore[attr-defined]
            return data if data else b""
        except Exception as exc:
            raise ConnectionError(f"USB CDC read failed: {exc}") from exc

    def write(self, data: bytes) -> int:
        if not self.is_connected():
            raise ConnectionError("Serial port is not connected")
        try:
            written = self._ser.write(data)  # type: ignore[attr-defined]
            self._ser.flush()  # type: ignore[attr-defined]
            return int(written or 0)
        except Exception as exc:
            raise ConnectionError(f"USB CDC write failed: {exc}") from exc
