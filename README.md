# qkNLA

Non-linear animation for Modo: arrange your actions as clips on an
After-Effects-style timeline, then crossfade, loop, trim, slip, reverse,
retime and layer them.

## Requirements

- Modo 16 or 17 (developed and tested on Modo 17.1, macOS, Python 3.10 /
  PySide6; Modo 16 with PySide2 is supported but less tested)
- Early release (0.20.0); feedback from real production rigs is welcome

## Installation

1. Download `qknla_0_20_0.lpk` from the [latest release](https://github.com/Hesekiel2517/qkNLA/releases/latest).
2. Drag the `.lpk` into the Modo viewport and confirm.
3. Restart Modo.
4. Open a Custom View in any viewport and pick **qkNLA Timeline**.

## How it works

qkNLA does not evaluate the strip stack live. It **compiles** the stack
into a regular Modo action (default name `NLA_Result`):

- No driven channels — you never key into a channel that something else
  overrides.
- Full undo; the result exports to FBX/Alembic like any other action.
- With *Auto* enabled, every edit recompiles on mouse-up (typically well
  under a second).
- The target action is a build artifact: it is cleared before every
  compile. Make changes in the source actions (tweak mode), not in the
  result.

## Quick start

1. Create an **Actor** with your rig items and a few **Actions**
   (e.g. `Walk`, `Wave`).
2. In the timeline, pick the actor, keep the target `NLA_Result`.
3. **+ Strip** adds an action at the playhead. Drag strips around;
   overlap strips on two tracks to crossfade.
4. Press **Compile** (or leave *Auto* on) and play back `NLA_Result`.

## Controls

Press **?** in the timeline for the full list.

| Input | Action |
|---|---|
| Drag strip | Move (Cmd: no snapping), change track |
| Drag edge | Trim (loop modes: loop duration) |
| Cmd + drag edge | Tempo (speed) |
| Alt + drag edge | Blend in / out |
| Alt + drag strip | Slip content inside the window |
| Double-click strip | Tweak mode: edit the source action, then **Done** |
| M / R / S / Del | Mute / reverse / split at playhead / delete |
| M button (left column) | Mute a whole track |
| Right-click | Mode, extrapolation, weight, weight ramp, rig channels, color, channel mask |
| Cmd + Opt + drag | Zoom |
| Cmd + Shift + drag, MMB | Pan |
| Click / drag in ruler | Set time / scrub |
| Alt + drag in ruler | Work area (limits the compile range) |
| + / - / F, ←/→, Home/End | Zoom, fit, frame step, start/end |

On macOS, Modo intercepts the physical Control key inside embedded views,
so qkNLA uses Command and Option instead.

## Example scene

`examples/qkNLA_Example.lxo` contains a small robot (actor `Robot`) with
four actions and a ready-made strip stack compiled into `NLA_Result`:

| Track | Strip | Shows |
|---|---|---|
| 0 | **Idle**, loop, frames 0–45 | looping a clip with a free duration |
| 1 | **Walk**, loop_offset, frames 30–150, blend in 12 | crossfade from Idle; root motion carries on across cycles |
| 2 | **Wave**, replace, frames 55–100, blend 8 | a clip that animates only one arm overrides just that arm |
| 3 | **Jump**, add, frames 112–142 | an additive hop on top of the walk |

Open the scene, open the qkNLA Timeline, select `Robot` and play back.
Try dragging strips, changing modes, or double-clicking **Wave** to edit it.

## Strip features

- **Blend modes:** replace, add, multiply, subtract. Additive modes work
  relative to the setup pose; scale channels blend multiplicatively;
  rotations blend as quaternions; integer/boolean channels never
  interpolate.
- **Extrapolation:** none, hold, loop, loop_offset (root motion: each
  cycle continues from where the last one ended).
- **Trim / slip / reverse / speed**, lossless split.
- **Weight:** static, a breakpoint ramp, or driven by any rig channel
  (`Item:channel`).
- **Time warp:** speed driven by a rig channel; it is integrated over
  time, so animated speed never makes the content jump.
- **Channel masks** per strip.
- **Modo action layers** on source actions are respected.

## Commands

| Command | Purpose |
|---|---|
| `qknla.diagnose [actor:{}]` | Inventory of actions, extents, layers, stray keys |
| `qknla.compile actor:{} target:{} [strips:{}] [f0:] [f1:]` | Compile; without `strips` it recompiles the definition stored on the actor |
| `qknla.storeStrips actor:{} strips:{}` | Store a strip definition without compiling |
| `qknla.tweak actor:{} action:{}` / `qknla.tweakDone actor:{} [target:{}]` | Enter / leave tweak mode |

Strip definitions are stored as a tag on the actor, so they are saved
with the scene. The format is documented in
[docs/TECHNICAL_NOTES.md](docs/TECHNICAL_NOTES.md).

## Development

```
index.cfg, lxserv/, qknla/   the Modo kit (contents of the .lpk)
tests/      offline tests, no Modo required
docs/       technical notes
build_lpk.py
```

```
python3 tests/test_offline.py [<python3kit>/extra/Python/Scripts]
QT_QPA_PLATFORM=offscreen python3 tests/test_ui_headless.py   # needs PySide6 or PySide2
python3 build_lpk.py
```

Passing the Modo SDK scripts folder enables the Euler-bridge test against
Modo's own `modo.mathutils`.

## Credits

- Many lessons about Modo's SDK come from PassMonkey, which grew out of
  Render Monkey by Adam O'Hern / Mechanical Color (open-sourced under MIT
  as part of the Dara tools). Thanks!
- Euler handling delegates to Modo's own math, following the approach of
  Yoshiaki Tazaki's YT Bridge. Thanks!
- Built on the Modo Python SDK (lx / lxu / modo) and PySide6/PySide2, all
  shipped with Modo and not redistributed here.


## License

MIT © 2026 Leonard Billeke. See [LICENSE](LICENSE).
