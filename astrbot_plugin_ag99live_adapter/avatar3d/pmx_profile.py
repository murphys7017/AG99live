from __future__ import annotations

import hashlib
import json
import re
import struct
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict

AVATAR3D_PROFILE_SCHEMA_VERSION = "avatar3d_profile.v1"
PMX_PROFILE_GENERATOR_VERSION = "pmx-profile-scanner.v1"
PROFILE_FILENAME = "3d_profile.json"
PROFILE_DIRECTORY = "ag99"


class Avatar3dProfileError(ValueError):
    """Raised when a PMX model cannot produce a valid 3D profile."""


class PmxBone(TypedDict):
    index: int
    name: str
    english_name: str
    parent_index: int
    flags: int
    is_ik: bool


class PmxMorph(TypedDict):
    index: int
    name: str
    english_name: str
    morph_type: int
    offset_count: int


class ProfileMappingCandidate(TypedDict):
    target_name: str
    target_index: int
    confidence: float
    matched_tokens: list[str]


class Avatar3dProfile(TypedDict):
    schema_version: str
    profile_id: str
    model_id: str
    model_kind: str
    source_hash: str
    profile_revision: int
    status: str
    requires_review: bool
    generated_at: str
    updated_at: str
    generator_version: str
    asset: dict[str, Any]
    capabilities: dict[str, Any]
    bones: list[PmxBone]
    morphs: list[PmxMorph]
    mappings: dict[str, list[ProfileMappingCandidate]]
    diagnostics: dict[str, Any]


class _PmxReader:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._offset = 0

    @property
    def offset(self) -> int:
        return self._offset

    def read(self, size: int) -> bytes:
        if size < 0 or self._offset + size > len(self._data):
            raise Avatar3dProfileError(
                f"Unexpected end of PMX data at offset {self._offset}; "
                f"requested {size} bytes."
            )
        result = self._data[self._offset : self._offset + size]
        self._offset += size
        return result

    def u8(self) -> int:
        return self.read(1)[0]

    def i8(self) -> int:
        return struct.unpack("<b", self.read(1))[0]

    def u16(self) -> int:
        return struct.unpack("<H", self.read(2))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.read(4))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.read(4))[0]

    def f32(self) -> float:
        return struct.unpack("<f", self.read(4))[0]

    def skip_f32(self, count: int) -> None:
        self.read(4 * count)

    def skip_vec(self, count: int) -> None:
        self.read(4 * count)

    def read_index(self, size: int, *, signed: bool = True) -> int:
        if size == 1:
            return self.i8() if signed else self.u8()
        if size == 2:
            return struct.unpack("<h" if signed else "<H", self.read(2))[0]
        if size == 4:
            return self.i32() if signed else self.u32()
        raise Avatar3dProfileError(f"Unsupported PMX index size: {size}.")

    def read_text(self, encoding: str) -> str:
        size = self.i32()
        if size < 0 or size > 10_000_000:
            raise Avatar3dProfileError(
                f"Invalid PMX text length {size} at offset {self._offset - 4}."
            )
        return self.read(size).decode(encoding, errors="replace")


def scan_pmx_profile(model_path: Path) -> Avatar3dProfile:
    """Read a PMX model and create a reviewable generated profile.

    The scanner records facts from the asset and produces mapping candidates.
    It does not claim that a name-based candidate is a final semantic mapping.
    """

    model_path = model_path.expanduser().resolve()
    if model_path.suffix.lower() != ".pmx":
        raise Avatar3dProfileError(f"Expected a PMX file, got `{model_path}`.")
    if not model_path.is_file():
        raise FileNotFoundError(model_path)

    data = model_path.read_bytes()
    reader = _PmxReader(data)
    parsed = _parse_pmx(reader)
    if reader.offset != len(data):
        raise Avatar3dProfileError(
            f"PMX parser left {len(data) - reader.offset} unread bytes."
        )

    model_root = model_path.parent
    source_hash = build_pmx_asset_hash(model_root)
    profile_id = _build_profile_id(model_path.stem)
    generated_at = _utc_now()
    texture_refs = parsed["texture_refs"]
    texture_resolutions, missing_textures, ambiguous_textures = (
        _resolve_texture_references(model_root, texture_refs)
    )

    bones: list[PmxBone] = parsed["bones"]
    morphs: list[PmxMorph] = parsed["morphs"]
    mappings = _build_mapping_candidates(bones, morphs)
    diagnostics = {
        "mapping_policy": "name_candidates_only",
        "missing_texture_refs": missing_textures,
        "ambiguous_texture_refs": ambiguous_textures,
        "unknown_weight_types": parsed["unknown_weight_types"],
        "unsupported_morph_types": parsed["unsupported_morph_types"],
    }
    requires_review = True

    return {
        "schema_version": AVATAR3D_PROFILE_SCHEMA_VERSION,
        "profile_id": profile_id,
        "model_id": model_path.stem,
        "model_kind": "pmx",
        "source_hash": source_hash,
        "profile_revision": 1,
        "status": "generated",
        "requires_review": requires_review,
        "generated_at": generated_at,
        "updated_at": generated_at,
        "generator_version": PMX_PROFILE_GENERATOR_VERSION,
        "asset": {
            "path_name": model_path.name,
            "relative_model_path": model_path.name,
            "format": "pmx",
            "pmx_version": parsed["pmx_version"],
            "encoding": parsed["encoding"],
            "texture_references": texture_refs,
            "texture_resolutions": texture_resolutions,
        },
        "capabilities": {
            "vertex_count": parsed["vertex_count"],
            "triangle_count": parsed["triangle_count"],
            "material_count": parsed["material_count"],
            "bone_count": parsed["bone_count"],
            "morph_count": parsed["morph_count"],
            "rigid_body_count": parsed["rigid_body_count"],
            "joint_count": parsed["joint_count"],
            "ik_bone_count": parsed["ik_bone_count"],
            "weight_types": parsed["weight_types"],
            "morph_type_counts": parsed["morph_type_counts"],
            "supports_body_bones": bool(bones),
            "supports_morphs": bool(morphs),
            "supports_ik": parsed["ik_bone_count"] > 0,
            "supports_physics": parsed["rigid_body_count"] > 0
            and parsed["joint_count"] > 0,
        },
        "bones": bones,
        "morphs": morphs,
        "mappings": mappings,
        "diagnostics": diagnostics,
    }


def write_pmx_profile(
    profile: Mapping[str, Any],
    *,
    model_directory: Path,
) -> Path:
    """Write a generated profile beside a model without changing the PMX asset."""

    normalized = _validate_profile_shape(profile)
    output_path = model_directory / PROFILE_DIRECTORY / PROFILE_FILENAME
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_suffix(f"{output_path.suffix}.tmp")
    temporary_path.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temporary_path.replace(output_path)
    return output_path


def build_pmx_asset_hash(model_root: Path) -> str:
    """Build a stable hash for PMX package assets, excluding AG99 metadata."""

    return _build_asset_hash(model_root.expanduser().resolve())


def _parse_pmx(reader: _PmxReader) -> dict[str, Any]:
    if reader.read(4) != b"PMX ":
        raise Avatar3dProfileError("The asset is not a PMX file.")

    pmx_version = reader.f32()
    header_size = reader.u8()
    header = reader.read(header_size)
    if len(header) < 8:
        raise Avatar3dProfileError("PMX header does not contain all index sizes.")
    encoding = "utf-16-le" if header[0] == 0 else "utf-8"
    additional_uv_count = header[1]
    vertex_size, texture_size, material_size, bone_size, morph_size, rigid_size = (
        header[2:8]
    )

    reader.read_text(encoding)
    reader.read_text(encoding)
    reader.read_text(encoding)
    reader.read_text(encoding)

    vertex_count, weight_types = _read_vertices(
        reader,
        vertex_size=vertex_size,
        bone_size=bone_size,
        additional_uv_count=additional_uv_count,
    )
    triangle_count = _read_faces(reader, vertex_size)
    texture_refs = _read_textures(reader, encoding)
    material_count = _read_materials(
        reader,
        encoding=encoding,
        texture_size=texture_size,
    )
    bones, ik_bone_count = _read_bones(reader, encoding=encoding, bone_size=bone_size)
    morphs, morph_type_counts, unsupported_morph_types = _read_morphs(
        reader,
        encoding=encoding,
        vertex_size=vertex_size,
        material_size=material_size,
        bone_size=bone_size,
        morph_size=morph_size,
        rigid_size=rigid_size,
    )
    _read_display_frames(
        reader,
        encoding=encoding,
        bone_size=bone_size,
        morph_size=morph_size,
    )
    rigid_body_count = _skip_rigid_bodies(
        reader,
        encoding=encoding,
        bone_size=bone_size,
    )
    joint_count = _skip_joints(
        reader,
        encoding=encoding,
        rigid_size=rigid_size,
    )
    if pmx_version >= 2.1:
        raise Avatar3dProfileError(
            "PMX 2.1 soft-body parsing is not supported by this profile scanner."
        )

    return {
        "pmx_version": pmx_version,
        "encoding": encoding,
        "vertex_count": vertex_count,
        "triangle_count": triangle_count,
        "texture_refs": texture_refs,
        "material_count": material_count,
        "bone_count": len(bones),
        "bones": bones,
        "morph_count": len(morphs),
        "morphs": morphs,
        "morph_type_counts": dict(morph_type_counts),
        "unsupported_morph_types": sorted(unsupported_morph_types),
        "rigid_body_count": rigid_body_count,
        "joint_count": joint_count,
        "ik_bone_count": ik_bone_count,
        "weight_types": dict(weight_types),
        "unknown_weight_types": [],
    }


def _read_vertices(
    reader: _PmxReader,
    *,
    vertex_size: int,
    bone_size: int,
    additional_uv_count: int,
) -> tuple[int, Counter[int]]:
    count = reader.i32()
    if count < 0:
        raise Avatar3dProfileError("PMX vertex count cannot be negative.")
    weight_types: Counter[int] = Counter()
    for _ in range(count):
        reader.skip_vec(3)
        reader.skip_vec(3)
        reader.skip_vec(2)
        reader.skip_vec(4 * additional_uv_count)
        weight_type = reader.u8()
        weight_types[weight_type] += 1
        if weight_type == 0:
            reader.read_index(bone_size)
        elif weight_type == 1:
            reader.read_index(bone_size)
            reader.read_index(bone_size)
            reader.f32()
        elif weight_type in {2, 4}:
            for _ in range(4):
                reader.read_index(bone_size)
            reader.skip_f32(4)
        elif weight_type == 3:
            reader.read_index(bone_size)
            reader.read_index(bone_size)
            reader.f32()
            reader.skip_vec(3)
            reader.skip_vec(3)
            reader.skip_vec(3)
        else:
            raise Avatar3dProfileError(f"Unsupported PMX vertex weight type {weight_type}.")
        reader.f32()
    return count, weight_types


def _read_faces(reader: _PmxReader, vertex_size: int) -> int:
    index_count = reader.i32()
    if index_count < 0 or index_count % 3:
        raise Avatar3dProfileError("PMX face index count must be a non-negative multiple of 3.")
    for _ in range(index_count):
        reader.read_index(vertex_size, signed=False)
    return index_count // 3


def _read_textures(reader: _PmxReader, encoding: str) -> list[str]:
    count = reader.i32()
    if count < 0:
        raise Avatar3dProfileError("PMX texture count cannot be negative.")
    return [reader.read_text(encoding) for _ in range(count)]


def _read_materials(
    reader: _PmxReader,
    *,
    encoding: str,
    texture_size: int,
) -> int:
    count = reader.i32()
    if count < 0:
        raise Avatar3dProfileError("PMX material count cannot be negative.")
    for _ in range(count):
        reader.read_text(encoding)
        reader.read_text(encoding)
        reader.skip_vec(4)
        reader.skip_vec(3)
        reader.f32()
        reader.skip_vec(3)
        reader.u8()
        reader.skip_vec(4)
        reader.f32()
        reader.read_index(texture_size)
        reader.read_index(texture_size)
        reader.u8()
        toon_is_shared = reader.u8()
        if toon_is_shared:
            reader.u8()
        else:
            reader.read_index(texture_size)
        reader.read_text(encoding)
        face_vertex_count = reader.i32()
        if face_vertex_count < 0:
            raise Avatar3dProfileError("PMX material face count cannot be negative.")
    return count


def _read_bones(
    reader: _PmxReader,
    *,
    encoding: str,
    bone_size: int,
) -> tuple[list[PmxBone], int]:
    count = reader.i32()
    if count < 0:
        raise Avatar3dProfileError("PMX bone count cannot be negative.")
    bones: list[PmxBone] = []
    ik_bone_count = 0
    for index in range(count):
        name = reader.read_text(encoding)
        english_name = reader.read_text(encoding)
        reader.skip_vec(3)
        parent_index = reader.read_index(bone_size)
        reader.i32()
        flags = reader.u16()
        if flags & 0x0001:
            reader.read_index(bone_size)
        else:
            reader.skip_vec(3)
        if flags & (0x0100 | 0x0200):
            reader.read_index(bone_size)
            reader.f32()
        if flags & 0x0400:
            reader.skip_vec(3)
        if flags & 0x0800:
            reader.skip_vec(3)
            reader.skip_vec(3)
        if flags & 0x2000:
            reader.i32()
        is_ik = bool(flags & 0x0020)
        if is_ik:
            ik_bone_count += 1
            reader.read_index(bone_size)
            reader.i32()
            reader.f32()
            link_count = reader.i32()
            if link_count < 0:
                raise Avatar3dProfileError("PMX IK link count cannot be negative.")
            for _ in range(link_count):
                reader.read_index(bone_size)
                has_limit = reader.u8()
                if has_limit:
                    reader.skip_vec(3)
                    reader.skip_vec(3)
        bones.append(
            {
                "index": index,
                "name": name,
                "english_name": english_name,
                "parent_index": parent_index,
                "flags": flags,
                "is_ik": is_ik,
            }
        )
    return bones, ik_bone_count


def _read_morphs(
    reader: _PmxReader,
    *,
    encoding: str,
    vertex_size: int,
    material_size: int,
    bone_size: int,
    morph_size: int,
    rigid_size: int,
) -> tuple[list[PmxMorph], Counter[int], set[int]]:
    count = reader.i32()
    if count < 0:
        raise Avatar3dProfileError("PMX morph count cannot be negative.")
    morphs: list[PmxMorph] = []
    type_counts: Counter[int] = Counter()
    unsupported_types: set[int] = set()
    for index in range(count):
        name = reader.read_text(encoding)
        english_name = reader.read_text(encoding)
        reader.u8()
        morph_type = reader.u8()
        offset_count = reader.i32()
        if offset_count < 0:
            raise Avatar3dProfileError("PMX morph offset count cannot be negative.")
        type_counts[morph_type] += 1
        for _ in range(offset_count):
            if morph_type == 0:
                reader.read_index(morph_size)
                reader.f32()
            elif morph_type == 1:
                reader.read_index(vertex_size)
                reader.skip_vec(3)
            elif morph_type == 2:
                reader.read_index(bone_size)
                reader.skip_vec(3)
                reader.skip_vec(4)
            elif morph_type in {3, 4, 5, 6, 7}:
                reader.read_index(vertex_size)
                reader.skip_vec(4)
            elif morph_type == 8:
                reader.read_index(material_size)
                reader.u8()
                reader.skip_vec(4)
                reader.skip_vec(3)
                reader.f32()
                reader.skip_vec(3)
                reader.skip_vec(4)
                reader.f32()
                reader.skip_vec(4)
                reader.skip_vec(4)
                reader.skip_vec(4)
            elif morph_type == 9:
                reader.read_index(morph_size)
                reader.f32()
            elif morph_type == 10:
                reader.read_index(rigid_size)
                reader.u8()
                reader.skip_vec(3)
                reader.skip_vec(3)
            else:
                unsupported_types.add(morph_type)
                raise Avatar3dProfileError(
                    f"Unsupported PMX morph type {morph_type} at morph {index}."
                )
        morphs.append(
            {
                "index": index,
                "name": name,
                "english_name": english_name,
                "morph_type": morph_type,
                "offset_count": offset_count,
            }
        )
    return morphs, type_counts, unsupported_types


def _read_display_frames(
    reader: _PmxReader,
    *,
    encoding: str,
    bone_size: int,
    morph_size: int,
) -> None:
    count = reader.i32()
    if count < 0:
        raise Avatar3dProfileError("PMX display frame count cannot be negative.")
    for _ in range(count):
        reader.read_text(encoding)
        reader.read_text(encoding)
        reader.u8()
        element_count = reader.i32()
        if element_count < 0:
            raise Avatar3dProfileError("PMX display frame element count cannot be negative.")
        for _ in range(element_count):
            element_type = reader.u8()
            reader.read_index(bone_size if element_type == 0 else morph_size)


def _skip_rigid_bodies(
    reader: _PmxReader,
    *,
    encoding: str,
    bone_size: int,
) -> int:
    count = reader.i32()
    if count < 0:
        raise Avatar3dProfileError("PMX rigid body count cannot be negative.")
    for _ in range(count):
        reader.read_text(encoding)
        reader.read_text(encoding)
        reader.read_index(bone_size)
        reader.u8()
        reader.u16()
        reader.u8()
        reader.skip_vec(3)
        reader.skip_vec(3)
        reader.skip_vec(3)
        reader.skip_f32(5)
        reader.u8()
    return count


def _skip_joints(
    reader: _PmxReader,
    *,
    encoding: str,
    rigid_size: int,
) -> int:
    count = reader.i32()
    if count < 0:
        raise Avatar3dProfileError("PMX joint count cannot be negative.")
    for _ in range(count):
        reader.read_text(encoding)
        reader.read_text(encoding)
        reader.u8()
        reader.read_index(rigid_size)
        reader.read_index(rigid_size)
        for _ in range(8):
            reader.skip_vec(3)
    return count


def _build_mapping_candidates(
    bones: list[PmxBone],
    morphs: list[PmxMorph],
) -> dict[str, list[ProfileMappingCandidate]]:
    bone_roles = {
        "root": ("全ての親", "センター", "center", "root"),
        "pelvis": ("腰", "下半身", "pelvis", "hip"),
        "spine": ("上半身", "胸", "spine", "chest"),
        "neck": ("首", "neck"),
        "head": ("頭", "head"),
        "left_shoulder": ("左肩", "shoulderl", "leftshoulder"),
        "right_shoulder": ("右肩", "shoulderr", "rightshoulder"),
        "left_upper_arm": ("左腕", "leftarm", "arml"),
        "right_upper_arm": ("右腕", "rightarm", "armr"),
        "left_forearm": ("左ひじ", "左肘", "leftelbow", "leftforearm"),
        "right_forearm": ("右ひじ", "右肘", "rightelbow", "rightforearm"),
        "left_hand": ("左手首", "左手", "lefthand", "leftwrist"),
        "right_hand": ("右手首", "右手", "righthand", "rightwrist"),
        "left_thigh": ("左足", "左腿", "leftleg", "leftthigh"),
        "right_thigh": ("右足", "右腿", "rightleg", "rightthigh"),
        "left_foot": ("左足首", "左つま先", "leftankle", "leftfoot"),
        "right_foot": ("右足首", "右つま先", "rightankle", "rightfoot"),
    }
    morph_roles = {
        "viseme_a": ("viseme_a", "あ"),
        "viseme_e": ("viseme_e", "え"),
        "viseme_i": ("viseme_i", "い"),
        "viseme_o": ("viseme_o", "お"),
        "viseme_u": ("viseme_u", "う"),
        "blink": ("まばたき", "blink", "eyeclose"),
        "smile": ("笑い", "smile", "にこり"),
        "wink_left": ("ウィンク", "winkl", "wink_left"),
        "wink_right": ("ウィンク右", "winkr", "wink_right"),
        "mouth_corner_up": ("口角上げ", "mouthcornerup"),
        "mouth_corner_down": ("口角下げ", "mouthcornerdown"),
    }
    return {
        **{
            role: _rank_candidates(
                (
                    (bone["name"], bone["english_name"], bone["index"])
                    for bone in bones
                ),
                tokens,
            )
            for role, tokens in bone_roles.items()
        },
        **{
            role: _rank_candidates(
                (
                    (morph["name"], morph["english_name"], morph["index"])
                    for morph in morphs
                ),
                tokens,
            )
            for role, tokens in morph_roles.items()
        },
    }


def _rank_candidates(
    entries: Any,
    tokens: tuple[str, ...],
) -> list[ProfileMappingCandidate]:
    normalized_tokens = tuple(_normalize_token(token) for token in tokens)
    candidates: list[ProfileMappingCandidate] = []
    for name, english_name, index in entries:
        normalized_name = _normalize_token(name)
        normalized_english_name = _normalize_token(english_name)
        matched = [
            token
            for token in normalized_tokens
            if token
            and (token in normalized_name or token in normalized_english_name)
        ]
        if not matched:
            continue
        confidence = min(0.98, 0.55 + 0.12 * len(matched))
        candidates.append(
            {
                "target_name": name,
                "target_index": index,
                "confidence": round(confidence, 3),
                "matched_tokens": matched,
            }
        )
    candidates.sort(key=lambda item: (-item["confidence"], item["target_index"]))
    return candidates[:8]


def _normalize_token(value: str) -> str:
    return re.sub(r"[\s_\-－ー]+", "", value.casefold())


def _build_asset_hash(model_root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(_iter_model_asset_files(model_root)):
        relative = path.relative_to(model_root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        content = path.read_bytes()
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


def _resolve_texture_references(
    model_root: Path,
    references: list[str],
) -> tuple[list[dict[str, str | None]], list[str], list[str]]:
    files = list(_iter_model_asset_files(model_root))
    by_relative = {
        path.relative_to(model_root).as_posix().casefold(): path
        for path in files
    }
    by_name: dict[str, list[Path]] = {}
    for path in files:
        by_name.setdefault(path.name.casefold(), []).append(path)

    resolutions: list[dict[str, str | None]] = []
    missing: list[str] = []
    ambiguous: list[str] = []
    for reference in references:
        normalized = reference.replace("\\", "/").lstrip("./")
        exact = by_relative.get(normalized.casefold())
        candidates = by_name.get(Path(normalized).name.casefold(), [])
        selected = exact
        match_kind = "exact"
        if selected is None and len(candidates) == 1:
            selected = candidates[0]
            match_kind = "basename"
        elif selected is None and len(candidates) > 1:
            ambiguous.append(reference)
            match_kind = "ambiguous"
        if selected is None:
            missing.append(reference)
        resolutions.append(
            {
                "requested_path": reference,
                "resolved_path": (
                    selected.relative_to(model_root).as_posix()
                    if selected is not None
                    else None
                ),
                "match_kind": match_kind,
            }
        )
    return resolutions, missing, ambiguous


def _iter_model_asset_files(model_root: Path) -> list[Path]:
    """Return model package files while excluding AG99-generated metadata."""

    return sorted(
        path
        for path in model_root.rglob("*")
        if path.is_file()
        and PROFILE_DIRECTORY not in path.relative_to(model_root).parts
    )


def _build_profile_id(model_id: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9一-龥ぁ-んァ-ン_-]+", "_", model_id).strip("_")
    return f"{normalized or 'pmx_model'}.pmx.profile.v1"


def _validate_profile_shape(profile: Mapping[str, Any]) -> dict[str, Any]:
    required = (
        "schema_version",
        "profile_id",
        "model_id",
        "model_kind",
        "source_hash",
        "profile_revision",
        "status",
        "asset",
        "capabilities",
        "bones",
        "morphs",
        "mappings",
    )
    missing = [field for field in required if field not in profile]
    if missing:
        raise Avatar3dProfileError(
            f"Profile is missing required fields: {', '.join(missing)}."
        )
    if profile["schema_version"] != AVATAR3D_PROFILE_SCHEMA_VERSION:
        raise Avatar3dProfileError("Unsupported 3D avatar profile schema version.")
    if profile["model_kind"] != "pmx":
        raise Avatar3dProfileError("The PMX profile writer only accepts model_kind=pmx.")
    if not isinstance(profile["profile_revision"], int) or profile["profile_revision"] < 1:
        raise Avatar3dProfileError("Profile revision must be a positive integer.")
    return dict(profile)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()
