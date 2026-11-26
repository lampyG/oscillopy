# oscillo

A terminal oscilloscope audio visualizer, in the spirit of [cava](https://github.com/karlstav/cava)
but drawing a true **waveform** instead of frequency bars.

It captures raw **stereo** PCM from a PulseAudio/PipeWire monitor source. The
waveform modes mix down to mono and use a rising-edge trigger so periodic signals
stay locked in place; the X-Y vectorscope uses the two channels directly. The
trace is drawn with braille subpixels (2x4 dots per terminal cell) for high
resolution.

## Install

```bash
git clone https://github.com/lampyG/ascillopy.git oscillo
cd oscillo
./install.sh
```

The installer:

- creates an isolated venv in `~/.local/share/oscillo/venv` and installs `numpy`
  there (no system-Python conflicts, works on PEP 668 distros),
- copies `oscillo.py` to `~/.local/share/oscillo/`,
- creates an **`oscillo` command** at `~/.local/bin/oscillo` (this is the "alias"
  — it works in every shell),
- installs `parec` via `pacman`/`apt`/`dnf`/`apk` if missing (Arch: `libpulse`;
  Debian/Fedora: `pulseaudio-utils`),
- warns you if `~/.local/bin` is not on your `PATH`.

Optional: `./install.sh --alias osc` also adds `alias osc='oscillo'` to your
shell rc file. Use `./uninstall.sh` to remove everything the installer created.

Overrides: `OSCILLO_HOME` and `OSCILLO_BIN` let you change the install locations.

## Requirements

- Python 3.10+
- `numpy`
- `parec` (from PulseAudio / PipeWire) for live capture
- A UTF-8 terminal

`--demo` and `--synth` work without `parec`.

## Run

After installing, use `oscillo` instead of `python3 oscillo.py`:

```bash
oscillo                         # visualize whatever is playing through the default output
oscillo --demo                  # synthetic signal (no audio hardware needed)
oscillo -m radial               # circular / radial oscilloscope
oscillo -m xy                   # stereo X-Y (Lissajous) vectorscope
oscillo -c gradient             # color ramp from bottom to top
oscillo --list-sources
```

Press **Ctrl-C** to quit. The display uses the alternate screen by default so your
terminal is left untouched.

## Options

| Flag | Default | Description |
|------|---------|-------------|
| `-d, --source` | default sink monitor | Capture source name |
| `-r, --rate` | `48000` | Sample rate in Hz |
| `--latency` | `15` | Capture buffer latency in ms — lower means less delay |
| `-t, --ms` | `30` | Timebase: width of the visible window in milliseconds |
| `-m, --mode` | `default` | `default`/`linear` waveform, `circular`/`radial`, or `xy` |
| `-g, --gain` | `1.0` | Amplitude scale (X-Y: overall Lissajous size) |
| `-c, --color` | `green` | Color name, `#rrggbb` hex, or `gradient` |
| `-b, --blocks` | off | Use shaded block glyphs instead of braille dots |
| `-f, --fps` | `60` | Refresh rate |
| `--style` | `line` | `line` (thin trace) or `envelope` (phosphor min/max fill) |
| `--level` | `0` | Trigger level, -1..1 |
| `--slope` | `0.005` | Trigger slope threshold (higher = reject noise) |
| `--demo` | off | Use a built-in synthetic signal |
| `--no-alt` | off | Don't use the alternate screen |
| `--no-status` | off | Hide the status lines and use the full terminal height |
| `--no-autofit` | off | Fixed X-Y zoom via `-g` (can clip at the edges) |
| `--list-sources` | — | List capture sources and exit |

### Lag / delay

`parec` requests a ~200 ms capture buffer by default, which makes the picture lag
noticeably behind the sound. `oscillo` now requests a 15 ms buffer instead, which
cut measured end-to-end delay from ~1.6 s to ~0.28 s (the remaining ~0.25 s is the
audio player's own startup latency). If you still see delay, try `--latency 5`.
If you get glitches or dropouts on a busy system, raise it to `--latency 30`.

Rendering is vectorized with numpy (~0.1 ms per frame in `line` mode), so the
visualizer itself uses very little CPU. If your terminal is the bottleneck, lower
the refresh rate with `-f 30`.

### Colors

`-c` accepts a color name, a `#rrggbb` hex value, or `gradient` (alias `rainbow`).

Names: `green`, `phosphor`, `lime`, `cyan`, `teal`, `blue`, `purple`, `magenta`,
`pink`, `red`, `orange`, `amber`, `yellow`, `white`.

`gradient` / `rainbow` applies a bottom-to-top ramp (blue → cyan → green → yellow → red).

### Block mode (`-b`)

`-b/--blocks` draws with the block glyphs `░▒▓█` instead of braille dots. Each
terminal cell still tracks the same 2×4 subpixel density, and that density picks
both the glyph and a **color shade** derived from `-c`:

| lit subpixels | glyph | brightness |
|---|---|---|
| 1–2 | `░` | 35% |
| 3–4 | `▒` | 60% |
| 5–6 | `▓` | 85% |
| 7–8 | `█` | 100% |

This looks especially good with `-m xy`: places where the Lissajous trace
overlaps become denser and brighter, giving the figure a built-in heat map. With
`-c gradient` the shades are derived per row from the gradient color. Cost is
negligible (~0.15 ms/frame for frame building).

```bash
oscillo -m xy -b -c cyan
oscillo -m xy -b -c gradient
oscillo --synth -m xy -b --freq 240 --rfreq 360
```

### Display modes

- **default** (alias `linear`) — the classic horizontal waveform.
- **circular** (alias `radial`) — time wraps around a circle; amplitude pushes the
  trace in and out around the center. Costs ~0.2 ms/frame.
- **xy** — a stereo vectorscope (Lissajous display). Left drives the horizontal
  axis, right drives the vertical. The rising-edge trigger is bypassed: each frame
  simply draws the latest `--ms` window of stereo samples as connected line
  segments, so rapid movements form a continuous trace. Costs ~0.3 ms/frame.

  A terminal character cell is about 2× taller than it is wide, but a braille glyph
  has 2 subpixels across and 4 down — so the subpixels themselves are square. Both
  channels are therefore scaled by the **same** per-subpixel factor, which keeps a
  sine/cosine pair a true circle rather than an oval. By default the trace is
  **auto-fitted**: a smoothed peak amplitude scales it to fill the box right up to
  (but not past) the edges, so loud signals no longer get clipped. `-g` then acts
  as a zoom-out only; use `--no-autofit` for the old fixed scaling via `-g`.

  If the figure still feels small, use `--no-status` to reclaim the two status rows
  for the drawing, or make the terminal window taller — the circle is limited by
  the shorter screen dimension.

  With `--demo -m xy`, a slowly drifting 3:2 Lissajous figure is generated with
  separate left (240 Hz) and right (360 Hz) channels, so the mode can be previewed
  without any audio hardware.

Note: `-m` is the mode flag. The timebase moved to `-t` (`--ms` still works).

### Synth mode (`--synth`)

Instead of capturing audio, `oscillo.py` can generate its own stereo signal and
draw it directly — no `parec`, no playback, no routing. This is the quickest way
to experiment with the waveforms and to preview the X-Y vectorscope.

```bash
python3 oscillo.py --synth                         # 440 Hz sine
python3 oscillo.py --synth -m xy                   # 90° phase -> perfect circle
python3 oscillo.py --synth -m xy --rfreq 660       # 2:3 Lissajous figure
python3 oscillo.py --synth -w saw --freq 220 -v 0.8
```

| Flag | Default | Description |
|------|---------|-------------|
| `--synth` | off | Use the internal generator instead of audio capture |
| `-w, --wave` | `sine` | `sine`, `square`, `saw`, `triangle`, `sweep` |
| `--freq` | `440` | Left channel frequency in Hz |
| `--rfreq` | same as `--freq` | Right channel frequency in Hz |
| `--phase` | `90` | Right channel phase offset in degrees |
| `-v, --volume` | `0.6` | Amplitude, 0..1 |

**Live keys** (while running, requires a TTY):

| Key | Action |
|-----|--------|
| `w` | cycle waveform |
| `f` / `g` | left frequency up / down (6%) |
| `r` / `t` | right frequency up / down (6%) |
| `p` / `o` | right phase +/− 15° |
| `+` / `-` | volume +/− 0.05 |
| `x` | toggle X-Y mode |
| `q` or `Ctrl-C` | quit |

The status line shows the live parameters and the footer lists the keys. For
classic Lissajous figures, use `-m xy` with a simple `--rfreq`/`--freq` ratio
such as `--freq 240 --rfreq 360` (2:3).

`--synth --stream` also works, feeding the generated stereo signal to a GUI such
as the QuickShell X-Y panel.

## Examples

```bash
# Thick, glowing phosphor look in amber
python3 oscillo.py --style envelope -c amber -g 1.5

# Wider timebase (lower frequencies), cyan trace
python3 oscillo.py -t 80 -c cyan

# Circular oscilloscope in gradient colors
python3 oscillo.py -m radial -c gradient -g 1.3

# Stereo X-Y vectorscope (and a Lissajous test pattern without audio)
python3 oscillo.py -m xy -c cyan
python3 oscillo.py -m xy --demo

# Interactive synth: Lissajous figure with live keyboard control
python3 oscillo.py --synth -m xy --freq 240 --rfreq 360 -c cyan

# Maximum-size X-Y display: no status lines, auto-fitted to the terminal
python3 oscillo.py --synth -m xy --no-status

# Shaded blocks with an overlap heat map
python3 oscillo.py -m xy -b -c gradient

# Capture the microphone instead of system output
python3 oscillo.py -d alsa_input.usb-3142_Fifine_Microphone-00.mono-fallback -g 3

# Stable triggering on a loud signal
python3 oscillo.py --level 0.1 --slope 0.02
```

## How it works

1. `parec` streams raw stereo `s16le` PCM (`--channels=2`) from the sink's `.monitor`
   source into a rolling buffer.
2. Waveform modes mix down with `(left + right) * 0.5`, then each frame looks for
   the most recent rising edge through the trigger level and starts the display
   window there. `xy` skips the trigger and takes the newest stereo window.
3. The window is mapped onto the braille pixel grid (each character = 2x4 dots).
   In `line` mode consecutive samples are connected with vertical segments; in
   `envelope` mode each column is filled between its min and max sample. In `radial`
   mode the sample index becomes an angle and the amplitude becomes a radius. In
   `xy` mode left becomes X and right becomes Y. All line segments are drawn with a
   vectorized numpy interpolation routine.
4. The frame is rewritten in place using ANSI cursor-home, so there is no flicker.
   With `-c gradient`, a different ANSI color is emitted per terminal row.
