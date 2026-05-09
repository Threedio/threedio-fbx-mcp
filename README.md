# fbx-diagnostics MCP server

A FastMCP server for analysing exported FBX files.  It contains a pure-Python
binary FBX parser (no Autodesk FBX SDK needed) and tools for diagnosing
animation baking failures, comparing exports, and detecting pipeline artefacts
leaked into the file.

Built to support the BlendUnity Blender→Unity export pipeline, where Rigify's
multi-layer constraint chain (control → MCH → CON → DEF) can silently produce
flat (zero-spread) DEF-bone animations if `visual_keying` is not applied
correctly.

## Requirements

- Python 3.10+
- `mcp[cli]>=1.0.0` — install with `pip install "mcp[cli]"`
- No other dependencies.  The FBX parser is self-contained in `fbx_parser.py`.

## Registration

Run from this directory:

```
claude mcp add fbx-diagnostics -- python server.py
```

Tools appear as `mcp__fbx-diagnostics__<tool_name>`.

## FBX format support

The parser handles **binary FBX 7400** (32-bit offsets, Blender default) and
**7500** (64-bit offsets).  ASCII FBX is not supported.  Compressed property
arrays (zlib) are decompressed automatically.

## Tools

### `fbx_summary(path)`

High-level file stats: version, size, counts of every object type
(`Model`, `AnimationStack`, `AnimationCurveNode`, …), connection count, and
the full list of animation stack names.

Use this first to get oriented — the stack names tell you what animation clips
Unity will see.

---

### `fbx_list_bones(path)`

List all `Model` node names present in the file.  In a Blender FBX export
these include every exported bone and mesh object.

---

### `fbx_animation_coverage(path, channel="Lcl Rotation", threshold_deg=0.1)`

For every `(animation stack, bone)` pair, compute the total spread (max−min)
of the requested channel across all axes.  Entries whose total spread is below
`threshold_deg` are flagged as `flat: true`.

Flat rotation entries indicate a baking failure — the bone has keyframes but
they're all the same value, meaning the exporter evaluated the bone at rest
pose for every frame instead of following the animation.  This is the classic
symptom when `visual_keying=False` was used (or when `nla.bake` couldn't
capture a locked or constraint-driven bone correctly).

`channel` options: `"Lcl Rotation"` | `"Lcl Translation"` | `"Lcl Scaling"`

---

### `fbx_bone_curves(path, bone_name, stack_name="", channel="Lcl Rotation")`

Detailed keyframe info for a specific bone: key count, min, max, spread, and
the first 10 values per axis.  Leave `stack_name` empty to query all stacks.

Use this to verify that a specific DEF bone (e.g. `DEF-nose.L`) has
meaningful animation data after a fix, or to compare the actual keyframe
values between two exports.

---

### `fbx_find_issues(path, threshold_deg=0.1)`

Scan every animation stack and return all bones whose total rotation spread is
at or below `threshold_deg`.  Zero-spread bones are almost always a baking
failure.

Returns `{total_issues, flat_threshold_deg, flat_bones: [{stack, bone, total_rotation_spread_deg}]}`.

This is the quickest way to answer "did the export break any animations?"
after a pipeline change.

---

### `fbx_compare_files(path_a, path_b, channel="Lcl Rotation")`

Diff two FBX files bone-by-bone:

- Bones/stacks present in one file but not the other
- Bones whose rotation spread changed between the files, with a `fixed: true`
  flag when spread increased (indicating an improvement)

Use this to verify a fix worked — compare the broken export against the fixed
one and confirm all previously flat DEF bones now have non-zero spread.

---

### `fbx_unexpected_stacks(path, prefixes=["__BU_ORIG_", "__BU_BAKED_", "__BU_DEL_", "__"])`

Scan all animation stack names for internal pipeline prefixes that should
never appear in a final export.  Returns each suspicious stack with its
matched prefix and bone count.

Default prefixes and what they mean:

| Prefix | Cause |
|--------|-------|
| `__BU_ORIG_` | BlendUnity renames original actions to `__BU_ORIG_<name>` during the bake-swap cycle.  If NLA strips still reference these actions by pointer, the FBX exporter includes them alongside the baked versions — Unity sees duplicate clips with internal names. |
| `__BU_BAKED_` | Temporary baked actions that should be deleted before the FBX export runs.  Presence means `swap_to_baked_actions` was skipped or failed. |
| `__BU_DEL_` | Actions in mid-deletion state, leaked if the export pipeline crashed before cleanup. |

Pass a custom `prefixes` list to check for other naming patterns specific to
your pipeline.

---

## File layout

```
fbx_mcp/
  server.py       — FastMCP server, tool definitions
  fbx_parser.py   — Binary FBX parser + FbxAnalyzer analysis layer
  requirements.txt
  README.md
```

### `fbx_parser.py` internals

`FbxParser` reads the binary FBX node tree into a hierarchy of `FbxNode`
objects.  `FbxAnalyzer` wraps the parser and builds:

- An object index keyed by FBX object ID
- A connection list `(type, src_id, dst_id, prop_name)`
- On-demand traversal of AnimationStack → AnimationLayer →
  AnimationCurveNode → AnimationCurve chains, resolving bone names via the
  Model connection for each CurveNode

`CurveData` stores decoded keyframe times (converted from FBX ticks at
46,186,158,000 ticks/second) and float values, with `min_val`, `max_val`,
`spread`, and `key_count` properties.

## Typical diagnostic workflow

1. **After any export:** run `fbx_find_issues` to check for flat DEF bones.
2. **If issues found:** use `fbx_animation_coverage` to see which stacks and
   bones are affected, then `fbx_bone_curves` to inspect the raw values.
3. **After a fix:** run `fbx_compare_files` against the broken export to
   confirm the spread improved for all previously flat bones.
4. **Spot-check pipeline hygiene:** run `fbx_unexpected_stacks` to confirm no
   `__BU_ORIG_*` or other internal action names leaked into the file.
