"""Wi-Fi TCP socket transport for ESP32-C3 transparent bridge (default 192.168.4.1:3333)."""

import socket
from ..protocol.constants import TransportType
from .base import BaseTransport


class TcpTransport(BaseTransport):
    """
    Low-latency TCP stream transport with TCP_NODELAY and SO_KEEPALIVE.

    Per protocol spec (p.2 & p.14):
      - Connecting TCP does NOT auto-start streaming or switch transport.
      - ESP32 maintains a single active TCP client; a new connection takes over.
    """

    transport_type = TransportType.WIFI_TCP

    def __init__(
        self,
        host: str = "192.168.4.1",
        port: int = 3333,
        connect_timeout_s: float = 3.0,
        recv_timeout_s: float = 0.015,
    ) -> None:
        self.host = host
        self.port = port
        self.connect_timeout_s = connect_timeout_s
        self.recv_timeout_s = recv_timeout_s
        self._sock: socket.socket | None = None

    def connect(self) -> None:
        if self._sock is not None:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(self.connect_timeout_s)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
            sock.connect((self.host, self.port))
            sock.settimeout(self.recv_timeout_s)
            self._sock = sock
        except Exception as exc:
            sock.close()
            raise ConnectionError(f"TCP connect to {self.host}:{self.port} failed: {exc}") from exc

    def disconnect(self) -> None:
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            finally:
                self._sock = None

    def is_connected(self) -> bool:
        return self._sock is not None

    def read_chunk(self, max_bytes: int = 16384) -> bytes:
        if self._sock is None:
            raise ConnectionError("TCP socket is not connected")
        try:
            data = self._sock.recv(max_bytes)
            if data == b"":
                raise ConnectionError("TCP peer closed connection")
            return data
        except socket.timeout:
            return b""
        except OSError as exc:
            raise ConnectionError(f"TCP read failed: {exc}") from exc

    def write(self, data: bytes) -> int:
        if self._sock is None:
            raise ConnectionError("TCP socket is not connected")
        try:
            self._sock.sendall(data)
            return len(data)
        except OSError as exc:
            raise ConnectionError(f"TCP write failed: {exc}") from exc
