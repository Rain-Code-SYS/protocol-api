"""Fake STM32 (low-level firmware) for end-to-end tests without hardware.

pyserial-compatible (in_waiting / read / write / flush / close / reset_*_buffer / is_open / timeout=0 semantics),
driven by a *deterministic fake clock* (``advance(ms)``): no real sleeping is needed.

Behaviour mirrored from reference/low-lvl main.c:
  * 1 kHz main loop; every >= 2 ms (TELEMETRY_PERIOD_MS) emits
    ``DATA;ts;e1;e2;e3;force_mN;voltage_mV;dac_raw;duty_x10;pwm_raw\\r\\n`` (500 Hz); a pending PONG goes out first.
  * RX: 64 B buffer (RX_BUFFER_SIZE); ``\\n`` ends a command, ``\\r`` ignored, more than 63 chars => buffer index reset
    (the partial line is dropped and the tail is parsed as a *new*, probably garbage, command).
  * ``PING;<payload>`` -> ``PONG;<payload>;<tick_ms>\\r\\n`` (only the latest payload is kept);
    ``RESET_MEM`` (prefix match) -> memory reset counter; ``ZERO_ENC;<counts>`` only when ``zero_enc=True``
    (patched firmware, docs/FIRMWARE_ZERO_PATCH.md): loads enc1 with <counts> and resets memory.
  * force is computed from the *firmware's own* enc1 = raw counts since boot (no host offset, stock firmware: x_fw = 0 at the
    hard stop, i.e. 10 mm 'earlier' than the host depth; ZERO_ENC fixes that), 0..12 N, voltage = F/12*3.3, dac = norm*4095, pwm = norm*8499.

Fault injection: ``hold_back`` (withhold the tail of the stream = split a line across reads), ``chunk`` (max bytes per read:
1 = byte-at-a-time delivery), ``inject(raw)`` (garbage), ``truncate_next_data(k)``, ``reset_board()`` (ts rollback + encoders
restart at 0), RX overflow is produced simply by writing > 63 bytes without a newline.
"""
import math
import threading
from typing import Callable, Dict, List, Optional, Sequence, Tuple

RX_BUFFER_SIZE = 64
TELEMETRY_PERIOD_MS = 2
MM_PER_COUNT = 3.14159265358979 * 19.01 / 2400.0     # = pi*D/LINEAR_CPR (Linear E38-S6-600 600 PPR x4); firmware ENC1_MM_PER_COUNT must match
FORCE_MAX_N = 12.0
V_MAX = 3.3

# insertion landmarks (mm from the skin, host/firmware convention x = 0 at the skin)
X_SKIN_PUNCTURE, X_MUSCLE, X_PLEURA = 4.0, 12.0, 25.0


def firmware_force_N(x_mm: float, x_max_mm: float, v_mms: float) -> float:
    """Plausible Fung-model-like summary (not the real model): 0..12 N."""
    if x_mm < 0:
        return 0.0
    if x_mm < X_SKIN_PUNCTURE and x_max_mm < X_SKIN_PUNCTURE:
        f = 0.3 * x_mm                                   # skin stretch up to 1.2 N
    elif x_mm < X_SKIN_PUNCTURE + 1.5:
        r = (x_mm - X_SKIN_PUNCTURE) / 1.5
        f = (1 - r) * 1.2 + r * 1.2
    elif x_mm < X_MUSCLE:
        f = 1.2
    elif x_mm < X_PLEURA:
        f = 1.2 + 0.2 * (x_mm - X_MUSCLE)               # muscle up to ~3.8 N
    elif x_mm < X_PLEURA + 1.5:
        r = (x_mm - X_PLEURA) / 1.5
        f = (1 - r) * 2.5
    else:
        f = 0.0
    f += 0.05 * abs(v_mms) / 10.0                       # tiny viscous part
    return max(0.0, min(FORCE_MAX_N, f))


class Trajectory:
    """Piecewise-linear encoder script: keyframes (t_ms, e1, e2, e3) in counts relative to the hard stop at boot."""

    def __init__(self, keys: Sequence[Tuple[float, float, float, float]]):
        self.keys = sorted(keys)

    def __call__(self, t_ms: float) -> Tuple[int, int, int]:
        k = self.keys
        if t_ms <= k[0][0]:
            return tuple(int(round(v)) for v in k[0][1:])
        for a, b in zip(k, k[1:]):
            if t_ms <= b[0]:
                r = (t_ms - a[0]) / (b[0] - a[0]) if b[0] > a[0] else 1.0
                return tuple(int(round(a[i] + r * (b[i] - a[i]))) for i in (1, 2, 3))
        return tuple(int(round(v)) for v in k[-1][1:])

    @staticmethod
    def counts_for_depth(mm: float, hard_stop_mm: float = -10.0) -> float:
        """enc1 counts (from boot at the hard stop) for needle depth ``mm`` below the skin."""
        return (mm - hard_stop_mm) / MM_PER_COUNT

    @classmethod
    def insertion(cls, t0=100, yaw=0, pitch=0, t_skin=300, t_muscle=500, t_pleura=800, t_end=1000, yaw1=None, pitch1=None):
        """hard stop -> skin(4 mm) -> muscle(12 mm) -> pleura(25 mm).  yaw/pitch are counts since boot (the encoders always
        start at 0 on the real board); they ramp linearly to yaw1/pitch1 (default: constant) over the insertion."""
        c = cls.counts_for_depth
        y1, p1 = (yaw if yaw1 is None else yaw1), (pitch if pitch1 is None else pitch1)
        # default mapping: Enc_1 = linear, Enc_2 = pitch, Enc_3 = yaw (swapped vs the reference on purpose)
        # pitch counts DEcrease when the arm bends down (Joint_PITCH invert=True, measured): ``pitch`` args are the bend
        # magnitude in counts, Enc_2 carries -pitch.
        return cls([(0, 0, -pitch, yaw), (t0, 0, -pitch, yaw),
                    (t0 + t_skin, c(X_SKIN_PUNCTURE), -(pitch + (p1 - pitch) * .3), yaw + (y1 - yaw) * .3),
                    (t0 + t_muscle, c(X_MUSCLE), -(pitch + (p1 - pitch) * .5), yaw + (y1 - yaw) * .5),
                    (t0 + t_pleura, c(X_PLEURA), -p1, y1),
                    (t0 + t_end, c(X_PLEURA), -p1, y1)])


class FakeBoard:
    """Fake STM32 + pyserial.Serial lookalike."""

    def __init__(self, trajectory: Optional[Callable[[float], Tuple[int, int, int]]] = None, boot_tick_ms: int = 5000,
                 zero_enc: bool = False, auto_advance_ms: int = 0, port: str = "FAKE", baudrate: int = 2000000):
        self.port, self.baudrate, self.timeout, self.write_timeout = port, baudrate, 0, 0.05
        self.trajectory = trajectory or (lambda t: (0, -400, 0))
        self.zero_enc = zero_enc
        self.auto_advance_ms = auto_advance_ms          # in_waiting advances fake time by this many ms (for threaded readers)
        self.is_open = True
        self._lock = threading.RLock()
        # fake clock
        self.now_ms = 0                                 # fake ms since power on of the *simulation*
        self.boot_tick_ms = boot_tick_ms                # HAL_GetTick() at now_ms = 0
        self._tick_origin = 0                           # now_ms at last board reset
        self._enc_base: Tuple[int, int, int] = tuple(self.trajectory(0))
        self._enc1_load: Optional[int] = None           # ZERO_ENC: enc1 value forced at _enc1_load_t
        self._enc1_load_traj1 = 0
        self._last_tx_tick = -10 ** 9
        # board state
        self.x_max_mm = 0.0
        self._prev_x = 0.0
        self._v_mms = 0.0
        self.mem_resets = 0
        self.board_resets = 0
        self.zero_enc_loads: List[int] = []
        self._pong_payload: Optional[str] = None
        self._rx_buf = bytearray()
        # io
        self._tx = bytearray()                          # board -> host stream
        self.hold_back = 0                              # withhold the last N bytes (line split across reads)
        self.chunk: Optional[int] = None                # max bytes per read / in_waiting (1 = byte-at-a-time)
        self._truncate_next: Optional[int] = None
        self.rx_log = bytearray()                       # every byte the host wrote
        self.commands: List[str] = []                   # commands as the firmware parsed them (one per \n)
        self.rx_overflows = 0
        self.data_emitted = 0
        self.last_state: Dict[str, float] = {}
        self.writes: List[bytes] = []
        self.tick_log: List[int] = []                   # ts of every DATA line emitted

    # ------------------------------------------------------------------ simulation
    @property
    def tick_ms(self) -> int:
        """HAL_GetTick(): uint32 ms since the board (re)booted, plus boot_tick_ms before the first reset."""
        base = self.boot_tick_ms if self.board_resets == 0 else 0
        return (base + self.now_ms - self._tick_origin) & 0xFFFFFFFF

    def encoders(self) -> Tuple[int, int, int]:
        t = self.trajectory(self.now_ms)
        e1 = t[0] - self._enc_base[0]
        if self._enc1_load is not None:
            e1 = self._enc1_load + (t[0] - self._enc1_load_traj1)
        return e1, t[1] - self._enc_base[1], t[2] - self._enc_base[2]

    def reset_board(self, new_tick_ms: int = 0):
        """Power-cycle / watchdog reset: HAL tick and encoders restart from 0 (host sees ts roll back)."""
        with self._lock:
            self.board_resets += 1
            self._tick_origin = self.now_ms - new_tick_ms
            self._enc_base = tuple(self.trajectory(self.now_ms))
            self._enc1_load = None
            self.x_max_mm = self._prev_x = self._v_mms = 0.0
            self._pong_payload = None
            self._last_tx_tick = -10 ** 9
            self._rx_buf.clear()

    def _step_1ms(self):
        self.now_ms += 1
        e1, e2, e3 = self.encoders()
        x = e1 * MM_PER_COUNT                            # firmware: raw enc1, no host offset (needle_haptic.c:149)
        self._v_mms = (x - self._prev_x) / 0.001
        self._prev_x = x
        self.x_max_mm = max(self.x_max_mm, x)
        f = firmware_force_N(x, self.x_max_mm, self._v_mms)
        norm = f / FORCE_MAX_N
        self.last_state = {"x_mm": x, "force_N": f, "norm": norm}
        tick = self.tick_ms
        if self._pong_payload is not None:               # PONG first
            self._tx += f"PONG;{self._pong_payload};{tick}\r\n".encode()
            self._pong_payload = None
        elif tick - self._last_tx_tick >= TELEMETRY_PERIOD_MS or self._last_tx_tick > tick:
            self._last_tx_tick = tick
            force_mN = int(f * 1000.0)
            volt_mV = int(norm * V_MAX * 1000.0)
            dac = int(norm * 4095)
            duty_x10 = int(norm * 1000.0)
            pwm = int(norm * 8499)
            line = f"DATA;{tick};{e1};{e2};{e3};{force_mN};{volt_mV};{dac};{duty_x10};{pwm}\r\n".encode()
            if self._truncate_next is not None:
                line, self._truncate_next = line[:self._truncate_next], None
            self._tx += line
            self.data_emitted += 1
            self.tick_log.append(tick)

    def advance(self, ms: int = 2):
        """Advance fake time by ``ms`` (1 ms steps)."""
        with self._lock:
            for _ in range(int(ms)):
                self._step_1ms()

    def run_until(self, t_ms: int):
        with self._lock:
            self.advance(max(0, t_ms - self.now_ms))

    # ------------------------------------------------------------------ fault injection
    def inject(self, raw: bytes):
        """Put arbitrary bytes into the stream (garbage / half lines)."""
        with self._lock:
            self._tx += raw

    def truncate_next_data(self, keep_bytes: int):
        """The next DATA line is cut to its first ``keep_bytes`` bytes (no CR/LF)."""
        self._truncate_next = keep_bytes

    # ------------------------------------------------------------------ RX handling (firmware ISR + main loop)
    def _rx_byte(self, b: int):
        if b == 0x0A:
            if self._rx_buf:
                self._handle_command(bytes(self._rx_buf).decode("latin-1"))
                self._rx_buf.clear()
        elif b != 0x0D:
            if len(self._rx_buf) < RX_BUFFER_SIZE - 1:
                self._rx_buf.append(b)
            else:
                self.rx_overflows += 1
                self._rx_buf.clear()

    def _handle_command(self, cmd: str):
        self.commands.append(cmd)
        if cmd.startswith("PING;"):
            self._pong_payload = cmd[5:][:47]
        elif cmd.startswith("RESET_MEM"):
            self.mem_resets += 1
            self.x_max_mm = 0.0
        elif self.zero_enc and cmd.startswith("ZERO_ENC;"):
            try:
                counts = int(cmd[9:], 10)
            except ValueError:
                return
            if -1000000 <= counts <= 1000000:
                self.zero_enc_loads.append(counts)
                self._enc1_load = counts
                self._enc1_load_traj1 = self.trajectory(self.now_ms)[0]
                self.mem_resets += 1
                self.x_max_mm = 0.0

    # ------------------------------------------------------------------ pyserial API
    @property
    def in_waiting(self) -> int:
        with self._lock:
            if self.auto_advance_ms:
                self.advance(self.auto_advance_ms)
            n = max(0, len(self._tx) - self.hold_back)
            return min(n, self.chunk) if self.chunk else n

    def read(self, size: int = 1) -> bytes:
        with self._lock:
            n = max(0, len(self._tx) - self.hold_back)
            n = min(n, size)
            if self.chunk:
                n = min(n, self.chunk)
            out = bytes(self._tx[:n])
            del self._tx[:n]
            return out

    def write(self, data: bytes) -> int:
        with self._lock:
            data = bytes(data)
            self.writes.append(data)
            self.rx_log += data
            for b in data:
                self._rx_byte(b)
            return len(data)

    def flush(self):
        pass

    def reset_input_buffer(self):
        with self._lock:
            self._tx.clear()

    def reset_output_buffer(self):
        pass

    def close(self):
        self.is_open = False

    # ------------------------------------------------------------------ helpers for assertions
    def release(self):
        self.hold_back = 0

    def sent_commands_prefixes(self) -> List[str]:
        return [c.split(";", 1)[0] for c in self.commands]


class FakeSerialModule:
    """Drop-in for the ``serial`` module used by encoder_reader / serial_bridge: ``Serial(...)`` returns the fake board."""

    class SerialException(Exception):
        pass

    def __init__(self, board: FakeBoard):
        self.board = board
        self.open_kwargs: List[dict] = []

    def Serial(self, port=None, baudrate=None, timeout=None, write_timeout=None, **kw):
        self.open_kwargs.append(dict(port=port, baudrate=baudrate, timeout=timeout, write_timeout=write_timeout, **kw))
        self.board.port, self.board.baudrate = port, baudrate
        self.board.timeout, self.board.write_timeout = timeout, write_timeout
        self.board.is_open = True
        return self.board


def counts_for_mm(mm: float) -> int:
    """host home_counts for a Linear mm value (reference formula)."""
    return int(round(((2.0 * mm) / 19.01) / (2.0 * math.pi) * 2400))
