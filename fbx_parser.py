"""
Binary FBX 7400/7500 parser for animation diagnostics.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Low-level readers
# ---------------------------------------------------------------------------

def _u8(data: bytes, o: int) -> tuple[int, int]:  return data[o], o + 1
def _u32(data: bytes, o: int) -> tuple[int, int]: return struct.unpack_from("<I", data, o)[0], o + 4
def _u64(data: bytes, o: int) -> tuple[int, int]: return struct.unpack_from("<Q", data, o)[0], o + 8
def _i16(data: bytes, o: int) -> tuple[int, int]: return struct.unpack_from("<h", data, o)[0], o + 2
def _i32(data: bytes, o: int) -> tuple[int, int]: return struct.unpack_from("<i", data, o)[0], o + 4
def _i64(data: bytes, o: int) -> tuple[int, int]: return struct.unpack_from("<q", data, o)[0], o + 8
def _f32(data: bytes, o: int) -> tuple[float, int]: return struct.unpack_from("<f", data, o)[0], o + 4
def _f64(data: bytes, o: int) -> tuple[float, int]: return struct.unpack_from("<d", data, o)[0], o + 8


def _read_array(data: bytes, offset: int, fmt: str) -> tuple[list, int]:
    count, offset = _u32(data, offset)
    encoding, offset = _u32(data, offset)
    comp_len, offset = _u32(data, offset)
    raw = data[offset: offset + comp_len]
    offset += comp_len
    if encoding == 1:
        raw = zlib.decompress(raw)
    result = list(struct.unpack_from(f"<{count}{fmt}", raw))
    return result, offset


def _read_property(data: bytes, offset: int) -> tuple[Any, int]:
    tc = chr(data[offset])
    offset += 1
    if tc == 'Y': return _i16(data, offset)
    if tc == 'C': v, o = _u8(data, offset); return bool(v), o
    if tc == 'I': return _i32(data, offset)
    if tc == 'F': return _f32(data, offset)
    if tc == 'D': return _f64(data, offset)
    if tc == 'L': return _i64(data, offset)
    if tc == 'R':
        n, offset = _u32(data, offset)
        return data[offset: offset + n], offset + n
    if tc == 'S':
        n, offset = _u32(data, offset)
        return data[offset: offset + n].decode("utf-8", errors="replace"), offset + n
    if tc == 'f': return _read_array(data, offset, 'f')
    if tc == 'd': return _read_array(data, offset, 'd')
    if tc == 'l': return _read_array(data, offset, 'q')
    if tc == 'i': return _read_array(data, offset, 'i')
    if tc == 'b': return _read_array(data, offset, 'B')
    raise ValueError(f"Unknown property type {tc!r} at offset {offset - 1}")


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------

@dataclass
class FbxNode:
    name: str
    props: list[Any]
    children: list["FbxNode"] = field(default_factory=list)

    def get(self, name: str) -> "FbxNode | None":
        for c in self.children:
            if c.name == name:
                return c
        return None

    def get_all(self, name: str) -> "list[FbxNode]":
        return [c for c in self.children if c.name == name]


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class FbxParser:
    MAGIC = b"Kaydara FBX Binary  \x00\x1a\x00"

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._data = self.path.read_bytes()
        self.version = 0
        self._is64 = False
        self.root: FbxNode = FbxNode("", [], [])

    def parse(self) -> "FbxParser":
        data = self._data
        if not data.startswith(self.MAGIC):
            raise ValueError("Not a binary FBX file")
        self.version = struct.unpack_from("<I", data, 23)[0]
        self._is64 = self.version >= 7500
        offset = 27
        while True:
            node, offset = self._read_node(offset)
            if node is None:
                break
            self.root.children.append(node)
        return self

    @property
    def _null_size(self) -> int:
        return 25 if self._is64 else 13

    def _read_node(self, offset: int) -> tuple[FbxNode | None, int]:
        data = self._data
        if self._is64:
            end_offset, offset = _u64(data, offset)
            num_props, offset = _u64(data, offset)
            _pll, offset = _u64(data, offset)
        else:
            end_offset, offset = _u32(data, offset)
            num_props, offset = _u32(data, offset)
            _pll, offset = _u32(data, offset)
        name_len, offset = _u8(data, offset)

        if name_len == 0:
            return None, offset

        name = data[offset: offset + name_len].decode("ascii", errors="replace")
        offset += name_len

        props: list[Any] = []
        for _ in range(num_props):
            v, offset = _read_property(data, offset)
            props.append(v)

        node = FbxNode(name, props)

        while offset < end_offset - self._null_size:
            child, offset = self._read_node(offset)
            if child is None:
                break
            node.children.append(child)

        return node, end_offset


# ---------------------------------------------------------------------------
# Analysis layer
# ---------------------------------------------------------------------------

FBX_TICKS_PER_SEC = 46_186_158_000


@dataclass
class CurveData:
    times_sec: list[float]
    values: list[float]

    @property
    def min_val(self) -> float: return min(self.values) if self.values else 0.0
    @property
    def max_val(self) -> float: return max(self.values) if self.values else 0.0
    @property
    def spread(self) -> float: return self.max_val - self.min_val if self.values else 0.0
    @property
    def key_count(self) -> int: return len(self.values)


@dataclass
class StackInfo:
    name: str
    # bones[bone_name][channel][axis] = CurveData
    bones: dict[str, dict[str, dict[str, CurveData]]] = field(default_factory=dict)


class FbxAnalyzer:
    def __init__(self, parser: FbxParser):
        self.parser = parser
        self._objects: dict[int, FbxNode] = {}
        # (type, src_id, dst_id, prop_name)
        self._conns: list[tuple[str, int, int, str]] = []
        self._stacks: list[StackInfo] | None = None
        self._build_index()

    def _build_index(self) -> None:
        objs = self.parser.root.get("Objects")
        if objs:
            for child in objs.children:
                if child.props and isinstance(child.props[0], int):
                    self._objects[child.props[0]] = child

        conns = self.parser.root.get("Connections")
        if conns:
            for c in conns.get_all("C"):
                if len(c.props) >= 3:
                    self._conns.append((
                        str(c.props[0]),
                        int(c.props[1]),
                        int(c.props[2]),
                        str(c.props[3]) if len(c.props) > 3 else "",
                    ))

    def _type(self, oid: int) -> str:
        n = self._objects.get(oid)
        return n.name if n else ""

    def _label(self, oid: int) -> str:
        n = self._objects.get(oid)
        if n and len(n.props) > 1:
            return str(n.props[1]).split("\x00")[0]
        return ""

    def _children_of(self, parent_id: int, child_type: str = "") -> list[int]:
        return [
            src for (_, src, dst, _) in self._conns
            if dst == parent_id and (not child_type or self._type(src) == child_type)
        ]

    def _parents_of(self, child_id: int, parent_type: str = "") -> list[tuple[int, str]]:
        return [
            (dst, prop) for (_, src, dst, prop) in self._conns
            if src == child_id and (not parent_type or self._type(dst) == parent_type)
        ]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def summary(self) -> dict:
        counts: dict[str, int] = {}
        for n in self._objects.values():
            counts[n.name] = counts.get(n.name, 0) + 1
        return {
            "file": self.parser.path.name,
            "size_mb": round(self.parser.path.stat().st_size / 1_048_576, 2),
            "fbx_version": self.parser.version,
            "object_counts": counts,
            "connection_count": len(self._conns),
        }

    def stack_names(self) -> list[str]:
        return [
            self._label(oid)
            for oid, n in self._objects.items()
            if n.name == "AnimationStack"
        ]

    def bone_list(self) -> list[str]:
        names = {
            self._label(oid)
            for oid, n in self._objects.items()
            if n.name == "Model"
        }
        return sorted(names - {""})

    def animation_stacks(self) -> list[StackInfo]:
        if self._stacks is not None:
            return self._stacks

        # Build a fast lookup: dst_id → list of (src_id, prop)
        by_dst: dict[int, list[tuple[int, str]]] = {}
        for _, src, dst, prop in self._conns:
            by_dst.setdefault(dst, []).append((src, prop))

        result: list[StackInfo] = []
        for oid, node in self._objects.items():
            if node.name != "AnimationStack":
                continue
            info = StackInfo(name=self._label(oid))

            for layer_id, _ in by_dst.get(oid, []):
                if self._type(layer_id) != "AnimationLayer":
                    continue

                for cn_id, _ in by_dst.get(layer_id, []):
                    if self._type(cn_id) != "AnimationCurveNode":
                        continue

                    # What bone + channel does this curve node drive?
                    # Connection: src=curvenode, dst=model, prop=channel
                    for _, src, dst, channel in self._conns:
                        if src != cn_id or self._type(dst) != "Model":
                            continue
                        bone = self._label(dst)
                        if not bone:
                            continue
                        ch_map = info.bones.setdefault(bone, {}).setdefault(channel, {})

                        # Curves: src=animcurve, dst=curvenode, prop="d|X" etc.
                        for curve_id, axis_prop in by_dst.get(cn_id, []):
                            if self._type(curve_id) != "AnimationCurve":
                                continue
                            axis = axis_prop.replace("d|", "")
                            cd = self._read_curve(curve_id)
                            if cd:
                                ch_map[axis] = cd

            result.append(info)

        self._stacks = result
        return result

    def _read_curve(self, curve_id: int) -> CurveData | None:
        node = self._objects.get(curve_id)
        if not node:
            return None
        t_node = node.get("KeyTime")
        v_node = node.get("KeyValueFloat")
        if not t_node or not v_node:
            return None
        times_raw = t_node.props[0] if t_node.props else []
        vals_raw = v_node.props[0] if v_node.props else []
        if not isinstance(times_raw, list) or not isinstance(vals_raw, list):
            return None
        return CurveData(
            times_sec=[t / FBX_TICKS_PER_SEC for t in times_raw],
            values=list(vals_raw),
        )

    def flat_bones(self, threshold_deg: float = 0.1) -> list[dict]:
        issues = []
        for stack in self.animation_stacks():
            for bone, channels in stack.bones.items():
                rot = channels.get("Lcl Rotation", {})
                if not rot:
                    continue
                total = sum(c.spread for c in rot.values())
                if total < threshold_deg:
                    issues.append({
                        "stack": stack.name,
                        "bone": bone,
                        "total_rotation_spread_deg": round(total, 5),
                    })
        return issues
