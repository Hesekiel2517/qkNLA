# Changelog

## 0.20.0

Added (2026-11-19, for the qkCamera Kit retime bake)
- **Scope** of a compile (`qknla.compile ... scope:actor|deep|keyed`,
  `compile_stack(scope=)`): `actor` as before (the actor's items), `deep`
  plus all their descendants, `keyed` plus every item that has keys in one
  of the source actions -- wherever it sits in the scene. Rigs that animate
  children of the actor items (ProdA: 2 of 795 animated channels were on
  actor items) need `keyed`.
- With `keyed` and one source action, **values the action holds without
  keys** (a channel changed while the action was active) are copied into
  the target too (ProdA Montage: 88, rig offsets and visibility).
- Strip field **`time_map`**: `[[scene_frame, source_seconds], ...]` -- the
  strip plays its action at exactly these times (speed curves, reverse,
  freeze from the camera kit). Linear between rows, runs on past the ends.
- `store:false` compiles without storing the strips on the actor (the
  user's own stack stays as it is). `precise=True`: the refine loop runs
  until every frame is within 1e-4 of the channel's range.

Fixed
- **Actions that share their base name** (Modo looks actions up by it:
  `03_Montage_3` and `03_Montage` are both "03_Montage", `02_Design_4` and
  `02_Design` both "02_Design") were read through `Scene.Channels(name)`,
  which can return the OTHER action or fail ("length not readable"). Such
  an action is now read through its own item while it is active; a stack
  with several such sources is refused with a clear message.
- Length of an action whose `Extents()` fails: from its keys.
- Creating the target action left it active (Modo's `group.layer`); the
  action that was active before is active again.
- Sparse keys per channel: a constant or linear stretch gets no keys
  inside it (ProdA Montage: 252,525 -> 40,124 keys plus refinement).

## 0.19.0

Changed (2026-11-19, the qk kits' common timeline mechanics)
- The timeline uses `qknla/tl_input.py`, the input module shared with the
  qkCamera Kit Shot Timeline and the qkLiveBridge compositor (source:
  `qk_Camera_Kit/dev/qkTimeline`, copied by its `sync.py`). Navigation as in
  Modo's Graph Editor: the **wheel zooms** (it panned the time before),
  Cmd+Opt+drag zooms, **Opt+Shift+drag** or middle drag pans (was
  Cmd+Shift+drag), sideways wheel pans.
- Keys: A or F fit, Shift+A fit the selection, + / - zoom at the playhead,
  `,` `.` and Shift+arrows one frame (`,` `.` zoomed before), arrows
  previous / next strip edge, down / up first / last edge, Shift+up / down
  and Home / End start / end, Space play, Esc deselect, Cmd+A all.
- **Split = Cmd+Shift+D** (was S), **reverse = Shift+R** (was R): S and R
  mean speed graph and Ride panel in the camera kit's timeline.
- Shift while dragging a strip also turns snapping off (Cmd as before).

## 0.18.0

Added
- Modo 16 support. The kit gate is lowered to `rel]1600`; the UI falls
  back to PySide2 (Qt 5) when PySide6 is missing. The two Qt-6-only calls
  are wrapped: mouse positions (`position()` vs `localPos()`) and
  `exec()` vs `exec_()` on dialogs/menus -- without these, dragging and
  the context menu would fail on Modo 16.
- `tests/test_ui_headless.py`: offscreen UI smoke test (drag, scrub,
  wheel zoom, split, context menu) for PySide6 and PySide2.

## 0.17.2

Fixed
- loop / loop_offset: at exact cycle boundaries, float rounding could make
  the cycle count and the position inside the cycle disagree by one cycle
  (e.g. 4.0 / 0.8 -> 5, but 4.0 % 0.8 -> 0.79999). With loop_offset this
  produced a one-frame pop of a full cycle's root motion. Found while
  building the example scene.
- Informational notes are logged as `NOTE:` instead of `WARNING: note:`.

Added
- Example scene `examples/qkNLA_Example.lxo` (see README).

## 0.17.1

Fixed
- The timeline failed to load with `LookupError: not found` in
  `clips.actors()`. Actors are `group` items; 'actor' is their group type,
  not an item type. Introduced in 0.17.0.

## 0.17.0 — first public release

Fixed
- **Rotations were compiled inverted.** Decoding quaternions with
  `modo.Quaternion.toMatrix3().asEuler()` returns the inverse rotation
  (`fromMatrix4` transposes, `toMatrix3` does not, `Matrix3.asEuler` does
  not). The bridge now decodes via `modo.Matrix4(...)`, and every rotation
  order is round-trip-checked once per session; a mismatch aborts the
  compile instead of baking wrong rotations.
- Subtract mode on rotations added instead of subtracting.
- Splitting a reversed strip produced wrong halves. Split is now disabled
  for loop_offset strips and time-warped strips.
- Sparse keying tangents used non-existent symbols and fell back to wrong
  envelope sides. Now `iENVSIDE_IN/OUT`, `SetSlopeType(iSLOPE_DIRECT)`
  and `SetSlope(slope, side)` (sparse keying is still only reachable via
  `keys:sparse` and untested in Modo).

Improved
- Time warp no longer samples the evaluated scene over 10,000 frames
  before the real compile range is known.
- Actor lookup uses a typed item list instead of scanning every item
  (the timeline polls it every 2 s). Action poses are no longer treated
  as animated items.

Changed
- All code, UI and log messages in English.
- Probe commands (`qknla.probeWrite`, rotation-order probe) removed from
  the package.
- Split logic moved to `qknla/edit.py` (pure Python, tested offline).

## 0.1 – 0.16
Engine, compile pipeline, timeline UI, tweak mode, trim/slip/split,
loop_offset, channel masks, weight ramps, riggable weight, time warp.
