# Optical smoke: the screen shows what the firmware drew (design, 2026-12-26)

**Inert, like the bench legs of the boot-smoke gate.** Nothing here flashes, photographs or
judges until the owner says so; what is written is the rule, the reuse and what is owed.
It touches no firmware, no workflow and no `AGENTS.md`.

## Why

`compile-green ≠ boots` is the boot-smoke gate's lesson (#278). The next one is `boots ≠
shows`: a firmware can enumerate on the wire, answer the console and draw nothing — or the
wrong geometry. This repository has exactly that failure on record: the pinned ST7789
135x240 geometry **mis-drives an original M5StickC's ST7735S** (`crates/boards/src/m5stick.rs`,
feature `lcd`, issue #275), and nothing on the wire says so. A screen is proven by a
photograph of it.

## The rule

One photograph of the screen, taken after the boot settles, with the camera's account of the
frame beside it. Three questions, in order, and the first `no` ends it:

| question | read from | answer |
|---|---|---|
| may the photograph be judged? | the frame's account: its age, whether the camera delivered the same frame twice, the camera's settings | not fresh, or no account → **`SKIP`** (with why): nothing is concluded from a photograph that cannot be |
| is the screen lit, and not one flat colour? | the panel's contrast, its lit share | a blank or a single fill → **`FAIL`** |
| is it the boot picture? | the photograph against a golden photograph of the same screen, laid on the panel by a rig | agreement under 0.80 → **`FAIL`**; otherwise **`PASS`** |

A `FAIL` is an issue of its own; nothing is changed in the tree on the strength of a run. The
line on the PR is `PASS`, `FAIL` (with what was seen) or `SKIP` (with why), as the boot-smoke
gate's.

## The reuse — nothing is forked

The judge already exists, measured on a board: the board package's camera bench,
`Amperstrand/embassy-stm32f469i-disco`, `tools/panel-cam/` (pull request #85; the record is
`docs/evidence/defect-cards-2026-12-26.md` there). The bench leg calls it **by path, at a
pinned commit** — the same way the boot-smoke bench leg consumes the PR's image and never its
code:

    python3 benchrun.py burst --tag boot --n 3 --interval 1 --zoom 1.0 --ev -1.5 --out "$OUT"   # the page's frames, each with their account
    python3 opticalhil.py check --run "$OUT/boot" --rig RIG.json --all --out "$OUT/boot/validity.json"

- `index.html` and `server.py` are the camera: a page in the phone's Chrome over `adb reverse`,
  frames of the preview with their account. They know no firmware; they need a USB cable to
  the bench host and the phone unlocked.
- `capcheck.py` is the first question and the second's contrast; `opticalhil.py check` writes
  `validity.json`, one line a photograph.
- The third question is `panelaudit.py` (`same`: photograph against photograph), never
  photograph against a render — a render has no glare, no vignetting and none of the camera's
  tone.

**The mean colour is waited for, not assumed.** After a change of the camera's zoom its white
balance moves for a minute and more while its settings read the same (2026-12-26);
`benchrun.py` waits until the picture's mean colour stands still and says how long.

## The two screens this firmware has

| screen | where | what the bench has for it | what is owed |
|---|---|---|---|
| STM32F469I-DISCO, 480x800 portrait | `examples/display_touch.rs` (LTDC, the synchronous board package); the bench's own panel | the whole bench: a rig from the calibration card's markers to a tenth of a pixel, the audit, the defect cards that measured what the camera sees (a one-pixel shift at 1.01 px against a floor of 0.07) | a golden photograph of this firmware's own first screen; the firmware does not draw the markers' card, so the rig is the bench's, from the package's `calib_card` flashed first |
| M5StickC-Plus, ST7789 135x240 | feature `lcd` (`crates/boards/src/m5stick.rs`, `m5stick_lcd.rs`; issue #275) | **no rig.** The panel is found by its light only on a dark bench; in a lit room the finder takes the room. 135 by 240 panel pixels are about a hundredth of the phone's frame at zoom 1 | a card with markers for this geometry, or a fixed jig whose quad is read once by hand; then a golden photograph |

Until the M5Stick column's "owed" is paid, its optical smoke is `SKIP`, and the honest line
on the PR is `SKIP (no rig for 135x240)`.

## What it costs, and what it does not buy

- A phone on the bench, its page open, and a place for the board where the camera does not
  move: the bench host's seat `f469-specter-film` is the F469's. The M5Stick has no seat with
  a camera yet.
- It buys *that the screen shows the picture*, at the camera's resolution: a one-pixel
  defect on a 480x800 panel is a statistic of a line, not a resolved pixel. It buys no
  colour, no luminance, no response time — the numbers are as the camera sees them.
- It is not a gate for a PR's code until the owner creates the label and the environment, as
  for the boot-smoke bench legs ([BOOT-SMOKE-GATE.md](BOOT-SMOKE-GATE.md), "Owner enablement
  checklist").

## Record

| date | what |
|---|---|
| 2026-12-26 | written; nothing run on either screen. The bench it reuses was measured the same day on the F469I-DISCO's panel: 36 of 36 defect cards as drawn, at two places of the camera (the board package's #85). |

## References

- `Amperstrand/embassy-stm32f469i-disco`: `docs/panel-cam.md`, `docs/evidence/defect-cards-2026-12-26.md`, `tools/panel-cam/`.
- `Amperstrand/hackathon-tooling`: `patterns/testing/optical-hil-screen-by-camera.md` (pull request #65) — the pattern, with its pitfalls.
- `Amperstrand/specte-rs`: `docs/research/experiments/2026-12-26-the-photo-of-2026-12-09-through-the-camera-bench.md` (pull request #566) — the same bench on a lit jig: what it could and could not say.
