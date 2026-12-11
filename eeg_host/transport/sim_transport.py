"""In-memory real-time SimulatorTransport driven by HardwareSimulator."""

from collections import deque
import threading
import time

from ..core.simulator import HardwareSimulator
from ..protocol.constants import TransportType
from .base import BaseTransport


class SimulatorTransport(BaseTransport):
    """
    Bidirectional transport backed by `HardwareSimulator`.
    Generates exact real-time paced 122-byte frames when `streaming == True`.
    """

    transport_type = TransportType.USB_CDC

    def __init__(self, simulator: HardwareSimulator | None = None) -> None:
        self.sim = simulator or HardwareSimulator()
        self._connected = False
        self._rx_queue: deque[bytes] = deque()
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._last_tick: float = 0.0
        self._accum_samples: float = 0.0

    def connect(self) -> None:
        with self._lock:
            self._connected = True
            self._rx_queue.clear()
            # Emit realistic startup ASCII banner just like STM32 firmware
            self._rx_queue.append(b"STM32H743 EEG32CH FW 3.0.0 READY\r\n")
            self._last_tick = time.perf_counter()
            self._accum_samples = 0.0

    def disconnect(self) -> None:
        with self._lock:
            self._connected = False
            self.sim.streaming = False
            self._cond.notify_all()

    def is_connected(self) -> bool:
        return self._connected

    def write(self, data: bytes) -> int:
        if not self._connected:
            raise ConnectionError("Simulator transport is not connected")
        # Simulator accepts complete 32-byte commands
        responses = self.sim.handle_command_frame(data)
        if responses:
            with self._lock:
                for resp in responses:
                    self._rx_queue.append(resp)
                self._cond.notify_all()
        return len(data)

    def read_chunk(self, max_bytes: int = 16384) -> bytes:
        if not self._connected:
            raise ConnectionError("Simulator transport is not connected")

        out = bytearray()
        with self._lock:
            now = time.perf_counter()
            if self.sim.streaming:
                dt = max(0.0, min(0.1, now - self._last_tick))
                self._accum_samples += dt * self.sim.sample_rate
                n_gen = int(self._accum_samples)
                if n_gen > 0:
                    self._accum_samples -= n_gen
                    for _ in range(n_gen):
                        self._rx_queue.append(self.sim.generate_next_sample_frame())
            else:
                self._accum_samples = 0.0
            self._last_tick = now

            if not self._rx_queue:
                self._cond.wait(timeout=0.004)
                # Re-check streaming ticks after short wait
                if self.sim.streaming:
                    now2 = time.perf_counter()
                    dt2 = max(0.0, min(0.1, now2 - self._last_tick))
                    self._accum_samples += dt2 * self.sim.sample_rate
                    n_gen2 = int(self._accum_samples)
                    if n_gen2 > 0:
                        self._accum_samples -= n_gen2
                        for _ in range(n_gen2):
                            self._rx_queue.append(self.sim.generate_next_sample_frame())
                    self._last_tick = now2

            while self._rx_queue and len(out) < max_bytes:
                nxt = self._rx_queue[0]
                if len(out) + len(nxt) <= max_bytes or len(out) == 0:
                    out.extend(self._rx_queue.popleft())
                else:
                    break

        return bytes(out)
