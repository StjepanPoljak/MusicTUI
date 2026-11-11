"""The JACK side of `m rec` / `m play`.

One client, one process callback: each cycle it sends the next block of the backing
and, while recording, captures DI (+ guitarix wet) for that same block, so playback
and recording are sample-locked. The callback only copies into a lock-free ring
buffer; a writer thread streams it to WAV files.
"""

from __future__ import annotations

import gc
import os
import select
import sys
import termios
import threading
import time
import tty
from dataclasses import dataclass, field

import numpy as np

from render import wavio
from song import SongError

RING_SECONDS = 8
MAX_BLOCK = 8192
STATUS_HZ = 12


@dataclass
class Ports:
    playback: list[str]                 # 2 ports (L, R)
    di: str | None = None               # None: playback only
    wet: list[str] = field(default_factory=list)


@dataclass
class Result:
    frames: int                 # recorded frames (0 for play)
    xruns: int                  # xrun events (not per-client notifications)
    xrun_frames: list[int]      # file position of each event (start of the late cycle)
    overflows: int
    peak: float                 # DI peak, linear
    wet_peak: float
    stopped_by: str             # key | end | interrupt | jack


class _State:
    def __init__(self):
        self.rolling = False
        self.pos = 0
        self.finished = False
        self.xruns = 0
        self.xrun_frames: list[int] = []
        self.overflows = 0
        self.peak = 0.0         # since last status read
        self.peak_all = 0.0
        self.wet_peak = 0.0
        self.shutdown = None


def open_client(name: str):
    try:
        import jack
    except ImportError:
        raise SongError("python3-jack-client is not installed (apt install python3-jack-client)") \
            from None
    os.environ["JACK_NO_START_SERVER"] = "1"
    jack.set_error_function(lambda msg: None)   # libjack prints a lot on a failed open
    jack.set_info_function(lambda msg: None)
    try:
        return jack.Client(name, no_start_server=True)
    except jack.JackOpenError:
        raise SongError("JACK isn't running — start it with: session/session up") from None


def default_ports(client, in_index: int, wet: str | None, record: bool) -> Ports:
    pb = [p.name for p in client.get_ports(is_physical=True, is_input=True, is_audio=True)]
    if len(pb) < 2:
        raise SongError(f"need 2 physical playback ports, JACK has {pb}")
    ports = Ports(pb[:2])
    if not record:
        return ports
    cap = [p.name for p in client.get_ports(is_physical=True, is_output=True, is_audio=True)]
    if not 1 <= in_index <= len(cap):
        raise SongError(f"no input {in_index}: JACK capture ports are {', '.join(cap)}")
    ports.di = cap[in_index - 1]
    if wet == "none":
        return ports
    if wet:
        names = [w.strip() for w in wet.split(",") if w.strip()]
    else:
        names = [p.name for p in client.get_ports("gx_head_fx:out", is_output=True, is_audio=True)]
    existing = {p.name for p in client.get_ports(is_output=True, is_audio=True)}
    bad = [n for n in names if n not in existing]
    if bad:
        raise SongError(f"wet port(s) not found: {', '.join(bad)}")
    ports.wet = names[:2]
    return ports


class Engine:
    def __init__(self, client, play: np.ndarray, ports: Ports, take_dir: str | None):
        import jack
        self.jack = jack
        self.client = client
        self.play = play
        self.ports = ports
        if client.blocksize > MAX_BLOCK:
            raise SongError(f"JACK period {client.blocksize} is above {MAX_BLOCK} frames")
        self.record = ports.di is not None and take_dir is not None
        self.take_dir = take_dir
        self.st = _State()
        self.blocksize = client.blocksize
        self.nch = (1 + len(ports.wet)) if self.record else 0
        rate = client.samplerate
        ring = 1 << max(16, int(np.ceil(np.log2(RING_SECONDS * rate * max(self.nch, 1) * 4))))
        self.rb = jack.RingBuffer(ring) if self.record else None
        self.recbuf = np.zeros((MAX_BLOCK, max(self.nch, 1)), np.float32)
        self.out = [client.outports.register(f"out_{c}") for c in "LR"]
        self.inp = []
        if self.record:
            self.inp.append(client.inports.register("di"))
            for i in range(len(ports.wet)):
                self.inp.append(client.inports.register(f"wet_{'LR'[i]}"))
        client.set_process_callback(self._process)
        client.set_xrun_callback(self._xrun)
        client.set_shutdown_callback(self._shutdown)
        self.writers: list[wavio.Writer] = []
        self._writer_thread = None
        self._stop_writer = threading.Event()

    # --- realtime thread ---------------------------------------------------
    def _process(self, frames):
        st = self.st
        oL, oR = self.out[0].get_array(), self.out[1].get_array()
        if not st.rolling:
            oL.fill(0)
            oR.fill(0)
            return
        p = st.pos
        chunk = self.play[p:p + frames]
        n = len(chunk)
        if n:
            oL[:n] = chunk[:, 0]
            oR[:n] = chunk[:, 1]
        if n < frames:
            oL[n:] = 0
            oR[n:] = 0
            st.finished = True
        if self.record and n and frames <= MAX_BLOCK:
            buf = self.recbuf[:frames]
            for c, port in enumerate(self.inp):
                buf[:, c] = port.get_array()
            pk = float(np.abs(buf[:, 0]).max())
            if pk > st.peak:
                st.peak = pk
            if pk > st.peak_all:
                st.peak_all = pk
            if len(self.inp) > 1:
                wp = float(np.abs(buf[:, 1:]).max())
                if wp > st.wet_peak:
                    st.wet_peak = wp
            data = memoryview(buf).cast("B")
            if self.rb.write_space >= len(data):
                self.rb.write(data)
            else:
                st.overflows += 1
        st.pos = p + frames

    def _xrun(self, delay):
        # JACK sends one notification per client that missed the cycle (guitarix
        # alone is two), so notifications at the same position are one event.
        st = self.st
        pos = st.pos
        if st.xrun_frames and pos - st.xrun_frames[-1] <= self.blocksize:
            return
        st.xrun_frames.append(pos)
        st.xruns += 1

    def _shutdown(self, status, reason):
        self.st.shutdown = reason or "jackd stopped"

    # --- writer thread -----------------------------------------------------
    def _writer(self):
        frame_bytes = self.nch * 4
        last_flush = time.monotonic()
        while True:
            avail = self.rb.read_space // frame_bytes * frame_bytes
            if avail:
                block = np.frombuffer(self.rb.read(avail), np.float32).reshape(-1, self.nch)
                self.writers[0].write(block[:, :1])
                if len(self.writers) > 1:
                    self.writers[1].write(block[:, 1:])
            elif self._stop_writer.is_set():
                break
            if time.monotonic() - last_flush > 1.0:
                for w in self.writers:
                    w.flush()
                last_flush = time.monotonic()
            if not avail:
                time.sleep(0.02)
        for w in self.writers:
            w.close()

    # --- control -----------------------------------------------------------
    def run(self, status, on_active=None) -> Result:
        """status(pos_frames, peak_since_last, st) -> str, drawn STATUS_HZ times a second.
        on_active(): called once the client is active and connected, before rolling."""
        rate = self.client.samplerate
        if self.record:
            self.writers.append(wavio.Writer(os.path.join(self.take_dir, "di.wav"), 1, rate))
            if self.ports.wet:
                self.writers.append(wavio.Writer(os.path.join(self.take_dir, "wet.wav"),
                                                 len(self.ports.wet), rate))
            self._writer_thread = threading.Thread(target=self._writer, daemon=True)
            self._writer_thread.start()

        stopped_by = "end"
        tty_state = None
        draw = sys.stderr.isatty()
        # a GC pause inside the process callback is a missed JACK deadline
        gc_was = gc.isenabled()
        gc.collect()
        gc.freeze()
        gc.disable()
        with self.client:
            self.client.connect(self.out[0], self.ports.playback[0])
            self.client.connect(self.out[1], self.ports.playback[1])
            if self.record:
                self.client.connect(self.ports.di, self.inp[0])
                for src, dst in zip(self.ports.wet, self.inp[1:]):
                    self.client.connect(src, dst)
            if on_active:
                on_active()
            if sys.stdin.isatty():
                tty_state = termios.tcgetattr(sys.stdin)
                tty.setcbreak(sys.stdin.fileno())
            try:
                self.st.rolling = True      # play and record start in the same cycle
                while True:
                    if self.st.shutdown:
                        stopped_by = "jack"
                        break
                    if self.st.finished:
                        break
                    pk, self.st.peak = self.st.peak, 0.0
                    if draw:
                        sys.stderr.write("\r\033[K" + status(self.st.pos, pk, self.st))
                        sys.stderr.flush()
                    if tty_state is not None:
                        r, _, _ = select.select([sys.stdin], [], [], 1 / STATUS_HZ)
                        if r:
                            key = os.read(sys.stdin.fileno(), 32)
                            if any(k in key for k in (b"q", b"\n", b" ", b"\x1b")):
                                stopped_by = "key"
                                break
                    else:
                        time.sleep(1 / STATUS_HZ)
            except KeyboardInterrupt:
                stopped_by = "interrupt"
            finally:
                self.st.rolling = False
                time.sleep(0.05)            # let the current cycle finish
                if tty_state is not None:
                    termios.tcsetattr(sys.stdin, termios.TCSADRAIN, tty_state)
                if draw:
                    sys.stderr.write("\r\033[K")
                    sys.stderr.flush()
        if gc_was:
            gc.enable()
        gc.unfreeze()
        if self._writer_thread:
            self._stop_writer.set()
            self._writer_thread.join()
        frames = self.writers[0].frames if self.writers else 0
        return Result(frames, self.st.xruns, list(self.st.xrun_frames), self.st.overflows,
                      self.st.peak_all, self.st.wet_peak, stopped_by)
