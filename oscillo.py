#!/usr/bin/env python3
"""oscillo - a terminal oscilloscope audio visualizer.

Captures the system audio output (PulseAudio/PipeWire monitor) and draws a
true, trigger-stabilized oscilloscope trace in the terminal with braille
characters (2x4 subpixels per cell).

Usage examples:
  oscillo.py                          # visualize whatever is playing
  oscillo.py -d alsa_input.usb-...    # pick a specific source
  oscillo.py --list-sources           # show available capture sources
  oscillo.py --demo                   # synthetic signal, no audio needed
  oscillo.py --style envelope -c amber
  oscillo.py -m radial -c cyan         # circular / radial display
  oscillo.py -m xy                     # stereo X-Y (Lissajous) vectorscope
  oscillo.py --synth -m xy             # built-in stereo signal generator
  oscillo.py -c gradient               # amplitude color ramp
"""

from __future__ import annotations

import argparse
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import time
import tty

import numpy as np

COLORS = {
    "green": "\x1b[38;2;90;255;150m",
    "phosphor": "\x1b[38;2;60;255;120m",
    "lime": "\x1b[38;2;170;255;60m",
    "cyan": "\x1b[38;2;80;220;255m",
    "teal": "\x1b[38;2;60;225;215m",
    "blue": "\x1b[38;2;90;150;255m",
    "purple": "\x1b[38;2;180;125;255m",
    "magenta": "\x1b[38;2;255;110;230m",
    "pink": "\x1b[38;2;255;125;200m",
    "red": "\x1b[38;2;255;100;110m",
    "orange": "\x1b[38;2;255;155;60m",
    "amber": "\x1b[38;2;255;185;60m",
    "yellow": "\x1b[38;2;255;225;90m",
    "white": "\x1b[38;2;235;240;255m",
}

# Bottom-to-top ramp used by `-c gradient` / `-c rainbow`.
GRADIENT = [
    COLORS["blue"], COLORS["cyan"], COLORS["teal"], COLORS["green"],
    COLORS["lime"], COLORS["yellow"], COLORS["amber"], COLORS["red"],
]

# Block glyphs used by -b/--blocks, from lightest to densest.
BLOCK_CHARS = ("░", "▒", "▓", "█")
BLOCK_FACTORS = (0.35, 0.60, 0.85, 1.0)

RESET = "\x1b[0m"
HOME = "\x1b[H"


def color_code(value: str) -> str:
    """Return an ANSI truecolor code for a color name or #rrggbb hex."""
    if value in ("gradient", "rainbow"):
        return "gradient"
    if value in COLORS:
        return COLORS[value]
    if value.startswith("#") and len(value) == 7:
        try:
            r, g, b = (int(value[i : i + 2], 16) for i in (1, 3, 5))
            return f"\x1b[38;2;{r};{g};{b}m"
        except ValueError:
            pass
    return COLORS["green"]


def shade_ramp(code: str) -> list[str]:
    """Build four progressively brighter ANSI colors from a base color code."""
    m = re.match(r"\x1b\[38;2;(\d+);(\d+);(\d+)m", code)
    if not m:
        code = COLORS["green"]
        m = re.match(r"\x1b\[38;2;(\d+);(\d+);(\d+)m", code)
    r, g, b = (int(v) for v in m.groups())
    return [
        f"\x1b[38;2;{int(r * f)};{int(g * f)};{int(b * f)}m"
        for f in BLOCK_FACTORS
    ]


def term_size() -> tuple[int, int]:
    size = shutil.get_terminal_size((80, 24))
    return size.columns, size.lines


def resolve_source(requested: str | None) -> str:
    """Find the audio source to capture from."""
    if requested:
        return requested
    try:
        sink = subprocess.check_output(
            ["pactl", "get-default-sink"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        if sink:
            return sink + ".monitor"
    except (OSError, subprocess.CalledProcessError):
        pass
    return "@DEFAULT_MONITOR@"


def start_capture(source: str, rate: int, latency_ms: int) -> subprocess.Popen | None:
    """Start parec streaming raw stereo signed-16-bit PCM, or None in demo mode.

    parec's default buffer is ~200 ms; requesting a small latency is what makes
    the visualization track the audio closely instead of lagging behind it.
    Stereo is always captured so -m xy has real left/right data; other modes
    mix down to mono before doing anything else.
    """
    if source in ("@DEMO@", "@SYNTH@"):
        return None
    cmd = [
        "parec",
        f"--device={source}",
        "--format=s16le",
        f"--rate={rate}",
        "--channels=2",
        f"--latency-msec={latency_ms}",
        "--raw",
    ]
    try:
        return subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
    except OSError as exc:
        print(f"oscillo: could not start parec: {exc}", file=sys.stderr)
        raise SystemExit(1)


def list_sources() -> None:
    try:
        text = subprocess.check_output(
            ["pactl", "list", "short", "sources"], text=True
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"oscillo: could not list sources: {exc}", file=sys.stderr)
        raise SystemExit(1)
    print("Available capture sources (use with -d):")
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            print(f"  {parts[1]}")
    try:
        sink = subprocess.check_output(
            ["pactl", "get-default-sink"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        if sink:
            print(f"\nDefault monitor (used when -d is omitted): {sink}.monitor")
    except (OSError, subprocess.CalledProcessError):
        pass


def pick_window(samples: np.ndarray, window: int, level: float, slope: float) -> np.ndarray:
    """Return a window of samples starting at the last rising-edge trigger.

    Locking the start of every frame to a rising zero crossing keeps periodic
    waveforms stationary on screen instead of scrolling chaotically.
    """
    n = samples.size
    if n <= window:
        return samples
    limit = n - window
    if limit <= 0:
        return samples[:window]
    prev = samples[: n - 1]
    cur = samples[1:n]
    mask = (prev < level) & (cur >= level) & ((cur - prev) > slope)
    idx = np.flatnonzero(mask)
    idx = idx[idx <= limit]
    start = int(idx[-1]) if idx.size else limit
    return samples[start : start + window]


BRAILLE_BITS = np.array(
    [0x01, 0x08, 0x02, 0x10, 0x04, 0x20, 0x40, 0x80], dtype=np.uint8
)


def render(
    canvas: bytearray,
    seg: np.ndarray,
    cols: int,
    rows: int,
    gain: float,
    style: str,
) -> None:
    """Draw the waveform into the braille canvas (vectorized for low CPU use)."""
    c = np.asarray(canvas, dtype=np.uint8)
    c.fill(0)
    pix_w = cols * 2
    pix_h = rows * 4
    n = seg.size
    if n == 0 or pix_w == 0 or pix_h == 0:
        return

    y_center = (pix_h - 1) / 2.0
    scale = y_center * gain
    px_all = np.arange(pix_w)

    def to_y(values: np.ndarray) -> np.ndarray:
        y = np.rint(y_center - values * scale).astype(np.int32)
        np.clip(y, 0, pix_h - 1, out=y)
        return y

    if style == "envelope":
        # Phosphor look: fill each pixel column between its min and max sample.
        mn = np.empty(pix_w, dtype=np.float32)
        mx = np.empty(pix_w, dtype=np.float32)
        for px in range(pix_w):
            a = px * n // pix_w
            b = min(max(a + 1, (px + 1) * n // pix_w), n)
            mn[px] = seg[a:b].min()
            mx[px] = seg[a:b].max()
        top = to_y(mx)
        bot = to_y(mn)
        lo = np.minimum(top, bot)
        hi = np.maximum(top, bot)
        trace_px = px_all
    else:
        # Thin trace: connect consecutive sample centers with vertical segments.
        idx = ((px_all * n + n // 2) // pix_w).clip(max=n - 1)
        y = to_y(seg[idx])
        lo = np.minimum(y[:-1], y[1:])
        hi = np.maximum(y[:-1], y[1:])
        trace_px = px_all[1:]

    counts = hi - lo + 1
    total = int(counts.sum())
    pxs = np.repeat(trace_px, counts)
    starts = np.repeat(lo, counts)
    offsets = np.arange(total) - np.repeat(np.cumsum(counts) - counts, counts)
    ys = starts + offsets

    cells = (ys >> 2) * cols + (pxs >> 1)
    bits = BRAILLE_BITS[(ys & 3) * 2 + (pxs & 1)]
    np.bitwise_or.at(c, cells, bits)

    if style == "line":
        # The first sample has no preceding column to connect to.
        c[(y[0] >> 2) * cols] |= BRAILLE_BITS[(y[0] & 3) * 2]


def put_pixels(c: np.ndarray, cols: int, xs: np.ndarray, ys: np.ndarray) -> None:
    """Set braille subpixels at the given integer pixel coordinates."""
    cells = (ys >> 2) * cols + (xs >> 1)
    bits = BRAILLE_BITS[(ys & 3) * 2 + (xs & 1)]
    np.bitwise_or.at(c, cells, bits)


def draw_segments(
    c: np.ndarray,
    cols: int,
    x0: np.ndarray,
    y0: np.ndarray,
    x1: np.ndarray,
    y1: np.ndarray,
) -> None:
    """Vectorized line drawing between pairs of pixel coordinates."""
    dx = x1 - x0
    dy = y1 - y0
    steps = np.maximum(np.abs(dx), np.abs(dy)) + 1
    total = int(steps.sum())
    if total == 0:
        return
    seg = np.repeat(np.arange(steps.size), steps)
    t = np.arange(total) - np.repeat(np.cumsum(steps) - steps, steps)
    frac = t / np.maximum(steps[seg] - 1, 1)
    xs = np.rint(x0[seg] + dx[seg] * frac).astype(np.int32)
    ys = np.rint(y0[seg] + dy[seg] * frac).astype(np.int32)
    put_pixels(c, cols, xs, ys)


def render_radial(
    canvas: bytearray,
    seg: np.ndarray,
    cols: int,
    rows: int,
    gain: float,
) -> None:
    """Wrap the waveform around a circle: angle = time, radius = amplitude."""
    c = np.asarray(canvas, dtype=np.uint8)
    c.fill(0)
    pix_w = cols * 2
    pix_h = rows * 4
    n = seg.size
    max_r = min(pix_w, pix_h) / 2.0 - 2.0
    if n < 4 or max_r < 4:
        return

    cx = (pix_w - 1) / 2.0
    cy = (pix_h - 1) / 2.0
    base_r = max_r * 0.55
    amp = max_r * 0.35 * gain

    # ~1 point per pixel of circumference keeps the trace smooth but cheap.
    npts = min(n, max(180, int(2 * np.pi * max_r)))

    # Uniform CYCLIC resampling. The old integer `floor` indexing made the
    # last time step shorter than all the others (e.g. n=1440, npts=264 ->
    # last index 1436, gap 4 instead of ~5.5). Sample at fractional positions
    # and wrap the upper neighbour with modulo so every step, including the
    # one across the seam, has exactly the same length.
    pos = np.arange(npts, dtype=np.float64) * (n / npts)
    i0 = np.floor(pos).astype(np.int32)
    frac = pos - i0
    vals = seg[i0] * (1.0 - frac) + seg[(i0 + 1) % n] * frac

    # The captured window is generally not an integer number of periods, so
    # its two ends do not join smoothly: the radius jumps and the tangent has
    # a kink at the top. Enforce the discrete periodic C1 condition at the
    # seam -- the step across the join must equal the mean of the steps on
    # either side. Shift only the first/last k samples symmetrically with a
    # cosine taper, so the rest of the waveform (and all music detail) is
    # left untouched.
    k = max(2, min(npts // 16, 8))
    tail_step = vals[npts - 1] - vals[npts - 2]
    head_step = vals[1] - vals[0]
    delta = 0.5 * (0.5 * (tail_step + head_step) - (vals[0] - vals[npts - 1]))
    taper = np.cos(np.linspace(0.0, np.pi / 2.0, k, endpoint=False)) ** 2
    vals[:k] += delta * taper
    vals[npts - k:] -= delta * taper[::-1]

    theta = 2 * np.pi * np.arange(npts) / npts - np.pi / 2
    radius = base_r + vals * amp
    xs = np.clip(np.rint(cx + radius * np.cos(theta)).astype(np.int32), 0, pix_w - 1)
    ys = np.clip(np.rint(cy + radius * np.sin(theta)).astype(np.int32), 0, pix_h - 1)

    draw_segments(c, cols, xs[:-1], ys[:-1], xs[1:], ys[1:])
    draw_segments(c, cols, xs[-1:], ys[-1:], xs[:1], ys[:1])


def render_xy(
    canvas: bytearray,
    stereo: np.ndarray,
    cols: int,
    rows: int,
    gain: float,
    peak: float = 0.0,
    autofit: bool = True,
) -> None:
    """Draw a stereo vectorscope: X = left, Y = right."""
    c = np.asarray(canvas, dtype=np.uint8)
    c.fill(0)
    pix_w = cols * 2
    pix_h = rows * 4
    n = stereo.shape[0]
    if n < 2 or pix_w == 0 or pix_h == 0:
        return

    # A terminal cell is ~2x taller than it is wide, and a braille glyph has
    # 2 subpixels across and 4 down, so each subpixel is physically square.
    # Using the same per-subpixel scale on both axes therefore keeps a
    # sine/cosine pair round instead of stretching it vertically.
    cx = (pix_w - 1) / 2.0
    cy = (pix_h - 1) / 2.0
    if autofit and peak > 0:
        # Fit the observed peak just inside the shorter screen dimension,
        # so the trace fills the box without being clipped at the edges.
        scale = min(cx, cy) * 0.97 / peak
    else:
        scale = min(cx, cy) * 0.9 * gain

    # Keep long timebases cheap: one point per subpixel of travel is plenty.
    max_pts = max(360, int(min(pix_w, pix_h) * 3))
    if n > max_pts:
        idx = np.linspace(0, n - 1, max_pts).astype(np.int32)
        left = stereo[idx, 0]
        right = stereo[idx, 1]
    else:
        left = stereo[:, 0]
        right = stereo[:, 1]

    xs = np.clip(np.rint(cx + left * scale).astype(np.int32), 0, pix_w - 1)
    ys = np.clip(np.rint(cy - right * scale).astype(np.int32), 0, pix_h - 1)
    draw_segments(c, cols, xs[:-1], ys[:-1], xs[1:], ys[1:])


def build_frame(
    canvas: bytearray,
    cols: int,
    rows: int,
    color: str,
    header: str,
    footer: str,
    status: bool = True,
    blocks: bool = False,
) -> str:
    out = [HOME]
    if status:
        out.append(header)
        out.append("\n")
    gradient = color == "gradient"
    span = max(1, rows - 1)

    if blocks:
        # One ramp per row when using a gradient, otherwise a single ramp.
        if gradient:
            ramps = [shade_ramp(c) for c in GRADIENT]
        else:
            base_ramp = shade_ramp(color)

    for r in range(rows):
        line = canvas[r * cols : (r + 1) * cols]
        if blocks:
            ramp = (
                ramps[(rows - 1 - r) * (len(GRADIENT) - 1) // span]
                if gradient else base_ramp
            )
            current = -1
            for cell in line:
                if cell == 0:
                    out.append(" ")
                    continue
                # Density of lit braille subpixels -> glyph and color shade.
                i = min(3, (cell.bit_count() - 1) * 4 // 8)
                if i != current:
                    out.append(ramp[i])
                    current = i
                out.append(BLOCK_CHARS[i])
        else:
            if gradient:
                out.append(GRADIENT[(rows - 1 - r) * (len(GRADIENT) - 1) // span])
            else:
                out.append(color)
            out.append("".join(chr(0x2800 | cell) if cell else " " for cell in line))
        out.append("\n")
    out.append(RESET)
    if status:
        out.append("\n")
        out.append(footer)
    return "".join(out)


class Synth:
    """Built-in stereo signal generator (no audio capture involved)."""

    WAVES = ("sine", "square", "saw", "triangle", "sweep")

    def __init__(self, args: argparse.Namespace):
        self.rate = args.rate
        self.wave = args.wave
        self.freq = float(args.freq)
        self.rfreq = float(args.rfreq) if args.rfreq is not None else self.freq
        self.phase = float(args.phase) * np.pi / 180.0
        self.volume = float(np.clip(args.volume, 0.0, 1.0))
        self.t = 0

    def shape(self, phase: np.ndarray, t: np.ndarray) -> np.ndarray:
        if self.wave == "square":
            return np.sign(np.sin(phase))
        if self.wave == "saw":
            return 2.0 * np.mod(phase / (2 * np.pi), 1.0) - 1.0
        if self.wave == "triangle":
            return 2.0 * np.abs(2.0 * np.mod(phase / (2 * np.pi), 1.0) - 1.0) - 1.0
        if self.wave == "sweep":
            return np.sin(phase + 5.0 * np.sin(2 * np.pi * 0.4 * t))
        return np.sin(phase)

    def generate(self, n: int) -> np.ndarray:
        """Return n frames of normalized stereo audio as an (n, 2) array."""
        t = (self.t + np.arange(n, dtype=np.float64)) / self.rate
        self.t += n
        left = self.shape(2 * np.pi * self.freq * t, t)
        right = self.shape(2 * np.pi * self.rfreq * t + self.phase, t)
        return np.column_stack((left, right)) * self.volume


def synth_key(synth: Synth, key: str, args: argparse.Namespace) -> bool:
    """Apply one keyboard command. Returns True when the user wants to quit."""
    if key in ("q", "Q", "\x03"):
        return True
    if key == "w":
        i = Synth.WAVES.index(synth.wave)
        synth.wave = Synth.WAVES[(i + 1) % len(Synth.WAVES)]
    elif key == "f":
        synth.freq = min(8000.0, synth.freq * 1.06)
    elif key == "g":
        synth.freq = max(20.0, synth.freq / 1.06)
    elif key == "r":
        synth.rfreq = min(8000.0, synth.rfreq * 1.06)
    elif key == "t":
        synth.rfreq = max(20.0, synth.rfreq / 1.06)
    elif key == "p":
        synth.phase = (synth.phase + np.pi / 12) % (2 * np.pi)
    elif key == "o":
        synth.phase = (synth.phase - np.pi / 12) % (2 * np.pi)
    elif key == "+":
        synth.volume = min(1.0, synth.volume + 0.05)
    elif key == "-":
        synth.volume = max(0.0, synth.volume - 0.05)
    elif key == "x":
        args.mode = "default" if args.mode == "xy" else "xy"
    return False


def run(args: argparse.Namespace) -> None:
    use_alt = not args.no_alt
    sys.stdout.write("\x1b[?25l")
    if use_alt:
        sys.stdout.write("\x1b[?1049h")
    sys.stdout.write("\x1b[2J")
    sys.stdout.flush()

    synth = Synth(args) if args.synth else None
    source = (
        "@SYNTH@" if synth is not None
        else "@DEMO@" if args.demo
        else resolve_source(args.source)
    )
    proc = start_capture(source, args.rate, args.latency)
    fd = proc.stdout.fileno() if proc is not None else None

    window = max(16, int(args.rate * args.ms / 1000.0))
    frame_bytes = 4  # stereo s16le: 2 channels * 2 bytes
    max_bytes = window * frame_bytes * 3
    buf = bytearray()
    color = color_code(args.color)
    frame_interval = 1.0 / args.fps
    next_frame = time.perf_counter()

    # Signal state / status line.
    demo_t = 0
    static_header = (
        f"\x1b[1;36mOSCILLO\x1b[0m  src=\x1b[1m{source}\x1b[0m  "
        f"rate={args.rate}Hz  timebase={args.ms}ms  gain={args.gain:g}  "
        f"mode={args.mode}  style={args.style}  fps={args.fps}  "
        f"latency={args.latency}ms"
    )
    static_footer = "\x1b[2m[Ctrl-C] quit  [braille 2x4 subpixel rendering]\x1b[0m"
    header = static_header
    footer = static_footer

    interrupted = False

    def on_signal(_signum, _frame):
        nonlocal interrupted
        interrupted = True

    signal.signal(signal.SIGTERM, on_signal)
    old_int = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, on_signal)

    # Single-key synth controls need raw mode (TTY only).
    stdin_fd = None
    old_term = None
    if synth is not None and sys.stdin.isatty():
        try:
            stdin_fd = sys.stdin.fileno()
            old_term = termios.tcgetattr(stdin_fd)
            tty.setraw(stdin_fd)
        except (OSError, termios.error, ValueError):
            stdin_fd = None
            old_term = None

    canvas = bytearray()
    xy_peak = 0.0  # smoothed peak used to auto-fit the X-Y trace
    last_cols = last_rows = -1
    failed = False

    try:
        while not interrupted:
            cols, term_lines = term_size()
            rows = max(1, term_lines if args.no_status else term_lines - 2)
            if cols != last_cols or rows != last_rows:
                canvas = bytearray(cols * rows)
                last_cols, last_rows = cols, rows

            # Acquire new audio (or synthesize a demo signal).
            if fd is not None:
                readable, _, _ = select.select([fd], [], [], 0.01)
                if readable:
                    chunk = os.read(fd, window * frame_bytes * 2)
                    if chunk:
                        buf.extend(chunk)
                if proc is not None and proc.poll() is not None:
                    print(
                        f"\noscillo: capture from '{source}' ended. "
                        "Check the source name with --list-sources.",
                        file=sys.stderr,
                    )
                    failed = True
                    break
            elif synth is not None:
                buf.extend(
                    (np.clip(synth.generate(window * 2), -1, 1) * 32767)
                    .astype("<i2").tobytes()
                )
            else:
                n_new = window * 2
                t = (demo_t + np.arange(n_new, dtype=np.float64)) / args.rate
                demo_t += n_new
                if args.mode == "xy":
                    # Slowly drifting 3:2 Lissajous figure.
                    phase = 0.8 * np.sin(2 * np.pi * 0.11 * t)
                    left = 0.75 * np.sin(2 * np.pi * 240 * t)
                    right = 0.75 * np.sin(2 * np.pi * 360 * t + phase)
                else:
                    # Identical channels: the mono downmix is unchanged.
                    left = right = (
                        0.60 * np.sin(2 * np.pi * 220 * t)
                        + 0.25 * np.sin(2 * np.pi * 440 * t + 1.0)
                        + 0.10 * np.sin(2 * np.pi * 880 * t + 2.0)
                    )
                stereo = np.column_stack((left, right))
                buf.extend((np.clip(stereo, -1, 1) * 32767).astype("<i2").tobytes())

            if len(buf) > max_bytes:
                del buf[: len(buf) - max_bytes]
            usable = (len(buf) // frame_bytes) * frame_bytes
            if usable != len(buf):
                del buf[usable:]

            frames = np.frombuffer(bytes(buf), dtype="<i2").reshape(-1, 2)
            samples = frames.astype(np.float32) / 32768.0

            if args.mode == "xy":
                # No trigger: just the freshest window of stereo samples.
                seg_stereo = samples[-window:]
                peak = float(np.abs(seg_stereo).max()) if seg_stereo.size else 0.0
                xy_peak = max(peak, xy_peak * 0.98)
                render_xy(
                    canvas, seg_stereo, cols, rows, args.gain,
                    peak=xy_peak, autofit=not args.no_autofit,
                )
            else:
                # Mix down to mono before triggering/rendering, as before.
                mono = (samples[:, 0] + samples[:, 1]) * 0.5
                if mono.size >= window:
                    seg = pick_window(mono, window, args.level, args.slope)
                else:
                    seg = np.zeros(window, dtype=np.float32)
                if args.mode in ("circular", "radial"):
                    render_radial(canvas, seg, cols, rows, args.gain)
                else:
                    render(canvas, seg, cols, rows, args.gain, args.style)
            if synth is not None:
                header = (
                    f"\x1b[1;36mOSCILLO\x1b[0m \x1b[1;35mSYNTH\x1b[0m  "
                    f"wave={synth.wave}  L={synth.freq:.1f}Hz  "
                    f"R={synth.rfreq:.1f}Hz  "
                    f"phase={np.degrees(synth.phase):.0f}°  "
                    f"vol={synth.volume:.2f}  mode={args.mode}  fps={args.fps}"
                )
                footer = (
                    "\x1b[2mw: wave  f/g: L freq  r/t: R freq  p/o: phase  "
                    "+/-: volume  x: XY mode  q: quit\x1b[0m"
                )

            frame = build_frame(
                canvas, cols, rows, color, header, footer,
                status=not args.no_status, blocks=args.blocks,
            )
            sys.stdout.buffer.write(frame.encode("utf-8"))
            sys.stdout.buffer.flush()

            if stdin_fd is not None:
                readable, _, _ = select.select([stdin_fd], [], [], 0)
                if readable:
                    data = os.read(stdin_fd, 1)
                    if data:
                        key = data.decode("utf-8", "replace")
                        if synth_key(synth, key, args):
                            break

            now = time.perf_counter()
            delay = next_frame - now
            if delay > 0:
                time.sleep(delay)
                next_frame += frame_interval
            else:
                next_frame = now + frame_interval
    except KeyboardInterrupt:
        pass
    finally:
        if fd is not None and proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
        if use_alt:
            sys.stdout.write("\x1b[?1049l")
        sys.stdout.write("\x1b[?25h\x1b[0m\n")
        sys.stdout.flush()
        if old_term is not None and stdin_fd is not None:
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_term)
        signal.signal(signal.SIGINT, old_int)
        if failed:
            raise SystemExit(1)


STREAM_POINTS = 200


def stream(args: argparse.Namespace) -> None:
    """Emit normalized stereo pairs, one ; separated line per frame, for GUIs."""
    synth = Synth(args) if args.synth else None
    source = (
        "@SYNTH@" if synth is not None
        else "@DEMO@" if args.demo
        else resolve_source(args.source)
    )
    proc = start_capture(source, args.rate, args.latency)
    fd = proc.stdout.fileno() if proc is not None else None

    window = max(16, int(args.rate * args.ms / 1000.0))
    frame_bytes = 4
    max_bytes = window * frame_bytes * 2
    buf = bytearray()
    interval = 1.0 / args.fps
    next_frame = time.perf_counter()
    demo_t = 0
    stop = False

    def on_signal(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    try:
        while not stop:
            if fd is not None:
                readable, _, _ = select.select([fd], [], [], 0.01)
                if readable:
                    chunk = os.read(fd, window * frame_bytes)
                    if chunk:
                        buf.extend(chunk)
                if proc is not None and proc.poll() is not None and not buf:
                    break
            elif synth is not None:
                buf.extend(
                    (np.clip(synth.generate(window * 2), -1, 1) * 32767)
                    .astype("<i2").tobytes()
                )
            else:
                n_new = max(64, window)
                t = (demo_t + np.arange(n_new, dtype=np.float64)) / args.rate
                demo_t += n_new
                if args.mode == "xy":
                    phase = 0.8 * np.sin(2 * np.pi * 0.11 * t)
                    left = 0.75 * np.sin(2 * np.pi * 240 * t)
                    right = 0.75 * np.sin(2 * np.pi * 360 * t + phase)
                else:
                    left = right = (
                        0.60 * np.sin(2 * np.pi * 220 * t)
                        + 0.25 * np.sin(2 * np.pi * 440 * t + 1.0)
                    )
                buf.extend(
                    (np.clip(np.column_stack((left, right)), -1, 1) * 32767)
                    .astype("<i2").tobytes()
                )

            if len(buf) > max_bytes:
                del buf[: len(buf) - max_bytes]
            usable = (len(buf) // frame_bytes) * frame_bytes
            if usable != len(buf):
                del buf[usable:]

            frames = np.frombuffer(bytes(buf), dtype="<i2").reshape(-1, 2)
            if frames.shape[0] >= 2:
                seg = frames[-window:]
                count = min(STREAM_POINTS, seg.shape[0])
                idx = np.linspace(0, seg.shape[0] - 1, count).astype(np.int32)
                pts = (seg[idx].astype(np.float32) / 32768.0) * args.gain
                line = ";".join(f"{x:.3f},{y:.3f}" for x, y in pts)
            else:
                line = ""
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

            now = time.perf_counter()
            delay = next_frame - now
            if delay > 0:
                time.sleep(delay)
                next_frame += interval
            else:
                next_frame = now + interval
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Terminal oscilloscope audio visualizer (cava-style, braille waveform).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  oscillo.py                      visualize system audio output\n"
            "  oscillo.py --list-sources       list capture sources\n"
            "  oscillo.py -d <source>          capture a specific source\n"
            "  oscillo.py -c amber -g 2 --style envelope\n"
            "  oscillo.py -m radial -c cyan   circular/radial display\n"
            "  oscillo.py -m xy               stereo X-Y vectorscope\n"
            "  oscillo.py -m xy --demo        Lissajous test pattern\n"
            "  oscillo.py --synth -m xy       built-in stereo generator\n"
            "  oscillo.py --synth --freq 220 --rfreq 330 -w triangle\n"
            "  oscillo.py -c gradient         amplitude color ramp\n"
            "  oscillo.py --demo               synthetic test signal\n"
            "  oscillo.py --synth              built-in signal generator\n"
        ),
    )
    p.add_argument("-d", "--source", help="capture source (default: default sink monitor)")
    p.add_argument("-r", "--rate", type=int, default=48000, help="sample rate in Hz (default: 48000)")
    p.add_argument(
        "--latency", type=int, default=15, metavar="MS",
        help="capture buffer latency in ms; lower = less delay (default: 15)",
    )
    p.add_argument("-t", "--ms", type=float, default=30.0, help="time window in milliseconds (default: 30)")
    p.add_argument(
        "-m", "--mode", default="default",
        choices=("default", "linear", "circular", "radial", "xy"),
        help="display mode: waveform, circular/radial, or stereo X-Y vectorscope (default: default)",
    )
    p.add_argument("-g", "--gain", type=float, default=1.0, help="vertical gain (default: 1.0)")
    p.add_argument("-c", "--color", default="green", help="color name or #rrggbb (default: green)")
    p.add_argument("-f", "--fps", type=int, default=60, help="refresh rate (default: 60)")
    p.add_argument("--style", choices=("line", "envelope"), default="line", help="trace style (default: line)")
    p.add_argument("--level", type=float, default=0.0, help="trigger level, -1..1 (default: 0)")
    p.add_argument("--slope", type=float, default=0.005, help="trigger slope threshold (default: 0.005)")
    p.add_argument("--synth", action="store_true", help="generate audio internally instead of capturing")
    p.add_argument(
        "-w", "--wave", choices=Synth.WAVES, default="sine",
        help="synth waveform (default: sine)",
    )
    p.add_argument("--freq", type=float, default=440.0, help="synth left frequency in Hz (default: 440)")
    p.add_argument(
        "--rfreq", type=float, default=None,
        help="synth right frequency in Hz (default: same as left)",
    )
    p.add_argument(
        "--phase", type=float, default=90.0,
        help="synth right phase offset in degrees (default: 90)",
    )
    p.add_argument("-v", "--volume", type=float, default=0.6, help="synth amplitude 0..1 (default: 0.6)")
    p.add_argument("--demo", action="store_true", help="use a synthetic signal instead of audio")
    p.add_argument(
        "-b", "--blocks", action="store_true",
        help="use density-shaded block glyphs instead of braille dots",
    )
    p.add_argument("--no-alt", action="store_true", help="do not use the alternate screen")
    p.add_argument(
        "--no-status", action="store_true",
        help="hide the status lines and use the full terminal height for the drawing",
    )
    p.add_argument(
        "--no-autofit", action="store_true",
        help="disable X-Y auto-fit (use -g as a fixed zoom; may clip at the edges)",
    )
    p.add_argument("--list-sources", action="store_true", help="list capture sources and exit")
    p.add_argument("--stream", action="store_true", help=argparse.SUPPRESS)
    return p.parse_args()


def main() -> None:
    args = parse_args()
    if args.list_sources:
        list_sources()
        return
    if args.fps < 1:
        args.fps = 1
    if args.stream:
        stream(args)
    else:
        run(args)


if __name__ == "__main__":
    main()
