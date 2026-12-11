"""Abstract transport interface for USB CDC, Wi-Fi TCP, and Hardware Simulator."""

from abc import ABC, abstractmethod
from ..protocol.constants import TransportType


class BaseTransport(ABC):
    """Abstract bidirectional byte-stream transport."""

    transport_type: TransportType = TransportType.USB_CDC

    @abstractmethod
    def connect(self) -> None:
        """Open the underlying communication channel."""

    @abstractmethod
    def disconnect(self) -> None:
        """Close the communication channel cleanly."""

    @abstractmethod
    def is_connected(self) -> bool:
        """Return True if the transport is open and ready."""

    @abstractmethod
    def read_chunk(self, max_bytes: int = 16384) -> bytes:
        """
        Read available bytes up to `max_bytes` (non-blocking or short timeout).
        Must return b"" on timeout without raising.
        Raises ConnectionError on fatal link loss.
        """

    @abstractmethod
    def write(self, data: bytes) -> int:
        """Write raw bytes to the device and return bytes written."""
