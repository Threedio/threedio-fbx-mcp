# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "mcp[cli]>=1.0.0",
# ]
# ///
"""
FBX diagnostic MCP server.

Tools:
  fbx_summary              — file stats, object counts, stack names
  fbx_animation_coverage   — bone × stack rotation-spread matrix
  fbx_bone_curves          — keyframe detail for a specific bone
  fbx_find_issues          — scan for flat (zero-spread) bones
  fbx_compare_files        — diff two FBX files bone-by-bone
  fbx_list_bones           — list all Model/bone names

Run with:
  mcp dev server.py
Or install for Claude Code:
  claude mcp add fbx-diagnostics -- python server.py
(Run from the fbx_mcp/ directory.)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# Ensure fbx_parser is importable regardless of working directory
sys.path.insert(0, str(Path(__file__).parent))

from mcp.server.fastmcp import FastMCP

from fbx_parser import FbxAnalyzer, FbxParser

mcp = FastMCP("FBX Diagnostics")


def _load(path: str) -> FbxAnalyzer:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"FBX not found: {path}")
    return FbxAnalyzer(FbxParser(p).parse())


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@mcp.tool()
def fbx_summary(path: str) -> str:
    """
    Return a high-level summary of an FBX file: version, file size, counts of
    every object type (Model, AnimationStack, AnimationCurveNode, …), and the
    full list of animation stack names.
    """
    az = _load(path)
    info = az.summary()
    info["animation_stacks"] = az.stack_names()
    return json.dumps(info, indent=2)


@mcp.tool()
def fbx_animation_coverage(
    path: str,
    channel: str = "Lcl Rotation",
    threshold_deg: float = 0.1,
) -> str:
    """
    For every (animation stack, bone) pair show the total spread of the
    requested channel across all axes.  Entries with spread below
    threshold_deg are flagged as FLAT — likely baking failures.

    channel: "Lcl Rotation" | "Lcl Translation" | "Lcl Scaling"
    """
    az = _load(path)
    rows = []
    for stack in az.animation_stacks():
        for bone, channels in sorted(stack.bones.items()):
            ch = channels.get(channel)
            if not ch:
                continue
            per_axis = {ax: round(c.spread, 3) for ax, c in sorted(ch.items())}
            total = round(sum(per_axis.values()), 3)
            rows.append({
                "stack": stack.name,
                "bone": bone,
                "channel": channel,
                "per_axis_spread": per_axis,
                "total_spread": total,
                "flat": total < threshold_deg,
            })
    return json.dumps(rows, indent=2)


@mcp.tool()
def fbx_bone_curves(
    path: str,
    bone_name: str,
    stack_name: str = "",
    channel: str = "Lcl Rotation",
) -> str:
    """
    Return detailed keyframe info for a specific bone in one or all animation
    stacks.  Shows key count, min/max/spread, and the first 10 values per axis.

    Leave stack_name empty to query all stacks.
    """
    az = _load(path)
    results = []
    for stack in az.animation_stacks():
        if stack_name and stack.name != stack_name:
            continue
        bone_channels = stack.bones.get(bone_name)
        if bone_channels is None:
            results.append({
                "stack": stack.name,
                "bone": bone_name,
                "error": "bone not found in this stack",
            })
            continue
        ch = bone_channels.get(channel, {})
        axes = {
            ax: {
                "key_count": c.key_count,
                "min": round(c.min_val, 4),
                "max": round(c.max_val, 4),
                "spread": round(c.spread, 4),
                "first_10": [round(v, 4) for v in c.values[:10]],
            }
            for ax, c in sorted(ch.items())
        }
        results.append({
            "stack": stack.name,
            "bone": bone_name,
            "channel": channel,
            "axes": axes,
        })
    return json.dumps(results, indent=2)


@mcp.tool()
def fbx_find_issues(path: str, threshold_deg: float = 0.1) -> str:
    """
    Scan every animation stack for bones whose total rotation spread is at or
    below threshold_deg.  Zero-spread rotation bones indicate a baking failure
    (common with Rigify DEF bones when visual_keying was not used).

    Returns a summary with total issue count and a list of
    {stack, bone, total_rotation_spread_deg}.
    """
    az = _load(path)
    issues = az.flat_bones(threshold_deg)
    return json.dumps(
        {
            "total_issues": len(issues),
            "flat_threshold_deg": threshold_deg,
            "flat_bones": issues,
        },
        indent=2,
    )


@mcp.tool()
def fbx_compare_files(
    path_a: str,
    path_b: str,
    channel: str = "Lcl Rotation",
) -> str:
    """
    Compare two FBX files bone-by-bone across all animation stacks.
    Reports bones/stacks only in one file, and bones whose rotation spread
    changed between the two files.  Useful for verifying a bake fix.
    """
    az_a = _load(path_a)
    az_b = _load(path_b)

    bones_a = set(az_a.bone_list())
    bones_b = set(az_b.bone_list())
    stacks_a = set(az_a.stack_names())
    stacks_b = set(az_b.stack_names())

    def spread_map(az: FbxAnalyzer) -> dict[str, dict[str, float]]:
        m: dict[str, dict[str, float]] = {}
        for stack in az.animation_stacks():
            m[stack.name] = {}
            for bone, channels in stack.bones.items():
                ch = channels.get(channel, {})
                m[stack.name][bone] = round(sum(c.spread for c in ch.values()), 3)
        return m

    sm_a = spread_map(az_a)
    sm_b = spread_map(az_b)

    diff_rows = []
    for stack in sorted(stacks_a | stacks_b):
        for bone in sorted(bones_a | bones_b):
            s_a = sm_a.get(stack, {}).get(bone)
            s_b = sm_b.get(stack, {}).get(bone)
            if s_a is None and s_b is None:
                continue
            if s_a != s_b:
                diff_rows.append({
                    "stack": stack,
                    "bone": bone,
                    "spread_a": s_a,
                    "spread_b": s_b,
                    "fixed": s_a is not None and s_b is not None and s_b > s_a,
                })

    return json.dumps(
        {
            "file_a": Path(path_a).name,
            "file_b": Path(path_b).name,
            "bones_only_in_a": sorted(bones_a - bones_b),
            "bones_only_in_b": sorted(bones_b - bones_a),
            "stacks_only_in_a": sorted(stacks_a - stacks_b),
            "stacks_only_in_b": sorted(stacks_b - stacks_a),
            "changed_spreads": diff_rows,
        },
        indent=2,
    )


@mcp.tool()
def fbx_list_bones(path: str) -> str:
    """List all Model/bone names present in the FBX file."""
    return json.dumps({"bones": _load(path).bone_list()}, indent=2)


@mcp.tool()
def fbx_unexpected_stacks(path: str, prefixes: list[str] | None = None) -> str:
    """
    Scan all animation stacks for names that suggest internal pipeline
    artefacts were accidentally exported.

    By default checks for:
      __BU_ORIG_*   — original actions renamed during BlendUnity's bake-swap
                      cycle, indicating NLA strips held references to them
                      so the FBX exporter included them alongside the baked
                      actions.
      __BU_BAKED_*  — pre-bake temporaries that should have been deleted before
                      export.
      __BU_DEL_*    — actions mid-deletion that leaked if the export crashed.

    Pass a custom prefixes list to check for other naming patterns.

    Returns every suspicious stack name together with its bone count so you
    can confirm whether Unity will see duplicate/garbage animation clips.
    """
    if prefixes is None:
        prefixes = ["__BU_ORIG_", "__BU_BAKED_", "__BU_DEL_", "__"]

    az = _load(path)
    all_stacks = az.stack_names()
    suspicious = []
    for name in all_stacks:
        matched = [p for p in prefixes if name.startswith(p)]
        if not matched:
            continue
        # Count bones that have any curve in this stack.
        bone_count = 0
        for stack in az.animation_stacks():
            if stack.name == name:
                bone_count = len(stack.bones)
                break
        suspicious.append({
            "stack": name,
            "matched_prefix": matched[0],
            "bone_count": bone_count,
        })

    return json.dumps(
        {
            "total_stacks": len(all_stacks),
            "suspicious_count": len(suspicious),
            "prefixes_checked": prefixes,
            "suspicious_stacks": suspicious,
            "all_stacks": all_stacks,
        },
        indent=2,
    )


# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
