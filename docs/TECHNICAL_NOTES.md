# qkNLA — Technical Notes

Notes for developers. Everything marked *verified* was confirmed in Modo
17.1 with probe commands or taken from the signatures compiled into
Modo's Python module (`liblxPython3.lx`). Do not "improve" verified
behaviour without re-testing it in Modo.

## Architecture

**Compile instead of live evaluation.** The strip stack is evaluated per
frame in pure Python (`stack.py`, `blend.py`) and written as keys into a
regular target action (`compile.py`). The target action belongs to the
compile and is cleared before each run.

| Module | Role |
|---|---|
| `clips.py` | All reads from Modo, channel inventory, Euler bridge |
| `stack.py`, `blend.py` | Pure evaluation math (testable offline) |
| `rotation.py` | Quaternion helpers; offline Euler reference |
| `edit.py` | Pure strip-dict edits (split) |
| `compile.py` | Compile pipeline, write routes, persistence, time warp |
| `timeline.py` | Qt UI (reads directly, writes only via `lx.eval`) |
| `bridge.py` | Result hand-off from commands to the UI |
| `lxserv/qknla_commands.py` | The `qknla.*` commands |
| `lxserv/qknla_view.py` | Custom view "qkNLA Timeline" |

## Verified SDK behaviour

### Reading
- Actors are items of type `group` with the group type (`GTYP` tag)
  `'actor'`. `modo.item.Group.type` returns the GTYP, so `item.type ==
  'actor'` works, but `Scene.items('actor')` raises `LookupError`.
- Base curve only: `scene.Channels(action, 0)` → `ChannelRead.Envelope(raw, idx)`
  → `EvaluateF/I(t)`. Fast, cycle-free, ignores action layers.
- Composite incl. Modo action layers: `ChannelRead` + `SetTime(t)` +
  `Double(...)`. Also works for inactive actions.
- Channels live on the transform sub-items (`item.transforms`). Rotation
  item: `rot.X/Y/Z` plus an `order` channel (e.g. `'zxy'`).
- `ActionClip.Extents(integer layers)` → `(timeS, timeE)` in seconds;
  raises `FAILED` on an empty action.
- A driven action has `state` + `Driver` channels on its actionclip item.
- Do not use `channel.get(action=...)`: the modo wrapper raised
  `RecursionError` for every channel in some scenes.
- Creating meshes while an action is active can leave single keys on mesh
  channels (`radGrad`, `rotGrad`) in that action. Harmless for the target
  action (it is cleared on compile); build rigs in setup mode.
- Strict storage dispatch: the wrong getter on a raw `ChannelRead` is not a
  Python error, it crashes Modo. Call `test()` after every `lx.object` cast.

### Writing
- Route A: `channel.set(v, time=t, key=True, action=name)` writes real keys,
  also into inactive actions (~30k keys/s). Internally this is
  `ChannelWrite.DoubleKey(item, channel, value, create)` — the time comes
  from the ChannelWrite itself (`scene.Channels(action, time)`), it is
  **not** an argument.
- Route B (fallback): `SetActive(1)` → `set(..., key=True)` →
  `lx.eval('edit.apply')` → restore. Without `edit.apply` the values stay
  in the edit layer.
- `Envelope.Clear()` needs a WRITE context:
  `ChannelWrite(ActionClip.Action(0.0)).Envelope(...)`. From a read context
  it raises `NOACCESS`.
- Keys at the same time overwrite each other cleanly.
- `ChannelWrite.Double` writes a constant and destroys the curve.
- Keyframe tangents (from the lx module): `SetSlopeType(integer type,
  integer side)`, `SetSlope(float slope, integer side)`,
  `GetSlope(integer side)`; sides are `lx.symbol.iENVSIDE_IN/OUT/BOTH`,
  types `lx.symbol.iSLOPE_*` (documented in `modo/channel.py`).
- `Item.setTag(name, None)` removes a tag (SDK docstring).

### Rotation
- Never do Euler math yourself; delegate to `modo.Matrix4.fromEuler` /
  `asEuler` (YT Bridge pattern), implemented in `clips.modo_euler_bridge()`.
- `modo.Quaternion` is indexed `(x, y, z, w)`; qkNLA tuples are `(w, x, y, z)`.
- **Decode via `modo.Matrix4(q.toMatrix3()).asEuler(order=...)`.**
  `q.toMatrix3().asEuler()` returns the inverse rotation (fixed in 0.17.0,
  covered by `tests/test_offline.py` and a runtime self-check).
- Modo's quaternion equals the offline reference with convention RTL
  (Hamilton product).
- Unwrap Euler series after sampling (`clips.unwrap_series`), otherwise
  Modo interpolates the long way across ±180°.

### Modo 16 vs. 17
- Kit gate in `index.cfg`: `and="rel]1600"` = Modo 16.0 or newer
  (same syntax as other kits, e.g. Render Monkey's `rel]900`).
- Modo 17: Python 3.10 / PySide6 (Qt 6). Modo 16: Python 3.9 / PySide2
  (Qt 5). Code must stay Python 3.9 compatible.
- Qt differences that matter here: `QMouseEvent.position()` is Qt 6 only
  (Qt 5: `localPos()`), and PySide2 only has `exec_()` on dialogs/menus.
  Use `timeline._evpos()` and `timeline._exec()`.
- The Euler bridge self-check also guards against `modo.mathutils`
  behaving differently on Modo 16.

### Commands, context, UI
- Writes from Qt callbacks do not work (`SetActive`, `channel.set` silently
  fail). The UI only calls `lx.eval('qknla.*')`.
- JSON through `lx.eval` is always Base64-encoded with a `b64:` prefix.
- Create an action: `group.layer group:{actor} name:{X} grpType:actr`.
  (The TD SDK also offers `modo.item.Actor.addAction()`, untested here.)
- Add an action layer: `actionLayer.add type:additive`.
- Activate an action: `layer.active <ident> type:actr`.
- macOS: the physical Control key does not reach embedded views; Command
  arrives as `ControlModifier`, Option as `AltModifier`.
- Custom view: `lxifc.CustomView`, `CustomPane.GetParent` → `lx.getQWidget`,
  strong references in `_LIVE_WIDGETS`, headless guard, error widget
  instead of an empty panel.

## Strip data model

Stored as JSON in the `QKNL` tag on the actor (tweak state: `QKTW`).
Times are in **frames**.

```json
{
  "action": "ClipA",
  "track": 0,
  "start": 0,
  "speed": 1.0,
  "weight": 1.0,
  "blend_in": 0, "blend_out": 0,
  "mode": "replace | add | multiply | subtract",
  "extrapolation": "none | hold | loop | loop_offset",
  "mute": false,
  "trim_in": 0, "trim_out": 0,
  "offset": 0,
  "duration": 60,
  "reverse": false,
  "color": "#4f7ca6",
  "channels": ["Position*"],
  "weight_curve": [[0, 0], [30, 1]],
  "weight_channel": "NLA_Ctrl:blendA",
  "speed_channel": "NLA_Ctrl:tempo"
}
```

- Higher tracks win; overlap across two tracks is the crossfade.
- `duration` only applies to loop modes (free timeline length).
- `channels`: fnmatch patterns against `Item.channel`; empty = all.
- Weight priority: `weight_channel` > `weight_curve` > `weight`.
- `speed_channel` is integrated over time (trapezoid rule).

## Design decisions

- No transition strips: overlap is the crossfade primitive.
- No same-track overlap; strips abut. Crossfades use two tracks.
- No automatic trimming on overlap.
- No custom Euler math.
- No second layer system: layers are strips with blend modes.
- No blend trees / state machines, no clip library.
- Sparse keying is not exposed in the UI.

## Open issues

1. **Stress test on a real rig** (1000+ channels): performance of
   `refresh_extents` and compile, rotation quality on real joints,
   loop_offset on a real walk cycle.
2. ~~Rotation fix needs confirmation in Modo~~ -- confirmed in 0.17.2
   (Wave strip: Arm_R rot.Z matches the source action, sign included).
3. **Adjustment layer on the result:** does an additive action layer on
   `NLA_Result` survive a recompile? Expected yes (Clear only empties the
   base). If so, document it as the official fine-tuning workflow.
4. **Sparse keying** (`keys:sparse`): tangent calls fixed in 0.17.0 but
   untested in Modo.
5. **Live EvalModifier** (optional stage 2): open questions are the time
   dependency from Python, write dependencies on foreign items, and
   channel index contiguity. At 30k keys/s the benefit is small.
6. **Time-warp edge cases:** bar length stays nominal; key ticks are
   hidden for warped strips; `hold` before the strip start is not covered.
7. **Modo 16 in Modo itself:** UI verified headless against PySide2
   5.15; compile, tweak and the Euler bridge not yet run in Modo 16.
8. The work area is session state, not saved with the scene.
9. Commands never set a `FAILED` message code on errors, so scripts calling
   them always see success. Results are in `qknla.bridge`.

## Working rules

- Don't guess what you can measure: unverified SDK assumptions get a probe
  command run in a throwaway scene.
- Every write is read back (`_verify`, tag read-back).
- Patches check their anchors for uniqueness.
- Errors must never die silently: dialogs and callbacks log tracebacks to
  the Event Log.
- Before building: run `tests/test_offline.py`; `build_lpk.py`
  byte-compiles every file.
