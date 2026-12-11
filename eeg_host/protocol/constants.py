"""Protocol constants, command tables, bitmasks, and hardware lookup tables."""

from enum import IntEnum

FRAME_MAGIC: bytes = b"\xA5\x5A"

# Frame versions and types
DATA_FRAME_VERSION: int = 0x02
DATA_FRAME_TYPE: int = 0x01
DATA_FRAME_LEN: int = 122

CONTROL_FRAME_LEN: int = 32
CONTROL_VERSION_V3: int = 0x03
CONTROL_VERSION_V2: int = 0x02
CONTROL_TYPE_COMMAND: int = 0x10
CONTROL_TYPE_RESPONSE: int = 0x11
CONTROL_TYPE_EVENT: int = 0x12
MAX_CONTROL_PAYLOAD: int = 20

# Hardware topology
CHANNEL_COUNT: int = 32
ADS_CHIP_COUNT: int = 4
SUPPORTED_SAMPLE_RATES: tuple[int, ...] = (250, 500, 1000)

# ADC conversion constants (ADS1299)
DEFAULT_VREF: float = 4.5
DEFAULT_GAIN: int = 24
ADC_SCALE_DENOM: float = 8388608.0  # 2^23

# Special impedance value indicating Open Load / Saturation
IMPEDANCE_OL_RAW: int = 0xFFFFFFFF

# Debug unlock magic (0x4F5A31A5 little-endian -> A5 31 5A 4F)
DEBUG_UNLOCK_MAGIC: bytes = b"\xA5\x31\x5A\x4F"

# Sampling data frame flags (offset 23)
FLAG_DRDY_SYNC_ERROR: int = 0x01
FLAG_ADS_STATUS_ERROR: int = 0x02
FLAG_ACQ_OVERRUN: int = 0x04
FLAG_LIVE_TX_DROP: int = 0x08
FLAG_SD_ERROR: int = 0x10

FLAG_NAMES: dict[int, str] = {
    FLAG_DRDY_SYNC_ERROR: "DRDY_SYNC_ERROR",
    FLAG_ADS_STATUS_ERROR: "ADS_STATUS_ERROR",
    FLAG_ACQ_OVERRUN: "ACQ_OVERRUN",
    FLAG_LIVE_TX_DROP: "LIVE_TX_DROP",
    FLAG_SD_ERROR: "SD_ERROR",
}

# Gain codes (CHnSET bits [6:4] mapped to code 0..6)
GAIN_CODE_MAP: dict[int, int] = {
    0: 1,
    1: 2,
    2: 4,
    3: 6,
    4: 8,
    5: 12,
    6: 24,
}
GAIN_VALUE_TO_CODE: dict[int, int] = {v: k for k, v in GAIN_CODE_MAP.items()}

# Sample rate codes for SET_RATE (0x0307)
RATE_CODE_MAP: dict[int, int] = {
    0: 250,
    1: 500,
    2: 1000,
}
RATE_VALUE_TO_CODE: dict[int, int] = {v: k for k, v in RATE_CODE_MAP.items()}

# Channel modes (0..8)
CHANNEL_MODE_NAMES: dict[int, str] = {
    0: "Normal Differential",
    1: "Input Shorted",
    2: "BIAS Measurement",
    3: "MVDD Supply",
    4: "Temp Sensor",
    5: "Test Signal",
    6: "BIAS_DRP",
    7: "BIAS_DRN",
    8: "Powered Down",
}

# Lead-off excitation currents (current code 0..3)
LEADOFF_CURRENT_NAMES: dict[int, str] = {
    0: "6 nA",
    1: "24 nA",
    2: "6 uA",
    3: "24 uA",
}

# SD card error codes
SD_ERROR_NAMES: dict[int, str] = {
    0: "OK",
    1: "INIT_FAILED",
    2: "LINK_FAILED",
    3: "MOUNT_FAILED",
    4: "OPEN_FAILED",
    5: "WRITE_FAILED",
    6: "SYNC_FAILED",
    7: "QUEUE_FULL",
}

# Capability bits in GET_INFO d[6..7]
CAPABILITY_BITS: dict[int, str] = {
    0: "GAIN",
    1: "CHANNEL_POWER",
    2: "CHANNEL_MODE",
    3: "TEST_SIGNAL",
    4: "LEADOFF",
    5: "SAMPLE_RATE",
    6: "REGISTER_DEBUG",
    7: "SD_RECORD",
    8: "SLAVE_BIAS",
}


class StatusCode(IntEnum):
    """Control response status byte (payload[0])."""

    OK = 0
    INVALID = 1
    BUSY = 2
    ERROR = 3
    UNSUPPORTED = 4


STATUS_NAMES: dict[int, str] = {
    StatusCode.OK: "OK",
    StatusCode.INVALID: "INVALID",
    StatusCode.BUSY: "BUSY",
    StatusCode.ERROR: "ERROR",
    StatusCode.UNSUPPORTED: "UNSUPPORTED",
}


class TransportType(IntEnum):
    """SET_TRANSPORT parameter."""

    USB_CDC = 0
    WIFI_TCP = 1


class AdsState(IntEnum):
    """ADS1299 acquisition subsystem state in GET_STATUS."""

    OFF = 0
    INIT = 1
    RUNNING = 2
    ERROR = 3
    CONFIG = 4


class CommandV3(IntEnum):
    """Current v3 control command IDs."""

    PING = 0x0001
    GET_INFO = 0x0002
    GET_STATUS = 0x0003
    GET_COUNTERS = 0x0004
    GET_LAST_ERROR = 0x0005

    SET_SESSION = 0x0101
    SET_TRANSPORT = 0x0102
    START_STREAM = 0x0110
    STOP_STREAM = 0x0111

    START_RECORD = 0x0201
    STOP_RECORD = 0x0202
    GET_RECORD_INFO = 0x0203

    GET_CHANNEL_CFG = 0x0301
    SET_GAIN = 0x0302
    SET_CHANNEL_MODE = 0x0303
    SET_CHANNEL_FLAGS = 0x0304
    SET_BIAS = 0x0305
    SET_SRB1 = 0x0306
    SET_RATE = 0x0307
    SET_TEST_SIGNAL = 0x0308
    LEADOFF_START = 0x0310
    LEADOFF_STOP = 0x0311
    LEADOFF_READ = 0x0312
    IMPEDANCE_MEASURE = 0x0320

    REG_READ = 0x0401
    REG_WRITE = 0x0402
    DEBUG_UNLOCK = 0x04F0

    ADS_REINIT = 0x0501
    ENTER_ESP_BOOT = 0x0502


class CommandV2(IntEnum):
    """Legacy v2 control command IDs (only valid when frame version == 0x02)."""

    GET_STATUS = 0x0001
    GET_COUNTERS = 0x0002
    SET_SESSION = 0x0003
    SET_TRANSPORT = 0x0010
    START_STREAM = 0x0011
    STOP_STREAM = 0x0012
    START_RECORD = 0x0020
    STOP_RECORD = 0x0021
    ENTER_ESP_BOOT = 0x0030
    ADS_REINIT = 0x0040
    PING = 0x00F0


class EventId(IntEnum):
    """Asynchronous event IDs (type == 0x12)."""

    CONFIG_CHANGED = 0x0001
    CONFIG_FAILED = 0x0002


# ADS1299 register addresses (0x00 .. 0x17)
ADS1299_REGISTERS: tuple[tuple[int, str, bool], ...] = (
    (0x00, "ID", True),
    (0x01, "CONFIG1", False),
    (0x02, "CONFIG2", False),
    (0x03, "CONFIG3", False),
    (0x04, "LOFF", False),
    (0x05, "CH1SET", False),
    (0x06, "CH2SET", False),
    (0x07, "CH3SET", False),
    (0x08, "CH4SET", False),
    (0x09, "CH5SET", False),
    (0x0A, "CH6SET", False),
    (0x0B, "CH7SET", False),
    (0x0C, "CH8SET", False),
    (0x0D, "BIAS_SENSP", False),
    (0x0E, "BIAS_SENSN", False),
    (0x0F, "LOFF_SENSP", False),
    (0x10, "LOFF_SENSN", False),
    (0x11, "LOFF_FLIP", False),
    (0x12, "LOFF_STATP", True),
    (0x13, "LOFF_STATN", True),
    (0x14, "GPIO", False),
    (0x15, "MISC1", False),
    (0x16, "MISC2", False),
    (0x17, "CONFIG4", False),
)
