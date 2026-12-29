"""Generate and validate the first AG99 PMX model profile.

This script is intentionally model-package local. It writes metadata below the
model's ``ag99`` directory and never modifies the PMX file or its textures.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = PLUGIN_ROOT.parent
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from astrbot_plugin_ag99live_adapter.avatar3d import (  # noqa: E402
    Avatar3dProfileError,
    load_pmx_profile,
    scan_pmx_profile,
    write_pmx_profile,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate an AG99 PMX profile beside a model package.",
    )
    parser.add_argument(
        "model_directory",
        type=Path,
        help="Directory containing one PMX file and its textures.",
    )
    parser.add_argument(
        "--require-resolved",
        action="store_true",
        help="Fail unless a matching 3d_profile.override.json resolves the profile.",
    )
    return parser.parse_args()


def _resolve_pmx_path(model_directory: Path) -> Path:
    candidates = sorted(
        path for path in model_directory.iterdir()
        if path.is_file() and path.suffix.lower() == ".pmx"
    )
    if len(candidates) != 1:
        raise Avatar3dProfileError(
            f"Expected exactly one PMX file in `{model_directory}`, found {len(candidates)}."
        )
    return candidates[0]


def main() -> int:
    args = _parse_args()
    model_directory = args.model_directory.expanduser().resolve()
    if not model_directory.is_dir():
        raise Avatar3dProfileError(
            f"PMX model directory does not exist: `{model_directory}`."
        )

    pmx_path = _resolve_pmx_path(model_directory)
    generated = scan_pmx_profile(pmx_path)
    output_path = write_pmx_profile(generated, model_directory=model_directory)
    loaded = load_pmx_profile(
        model_directory,
        require_resolved=args.require_resolved,
    )

    summary = {
        "model_directory": str(model_directory),
        "pmx_path": str(pmx_path),
        "profile_path": str(output_path),
        "profile_id": loaded["profile_id"],
        "model_id": loaded["model_id"],
        "status": loaded["status"],
        "profile_revision": loaded["profile_revision"],
        "requires_review": loaded["requires_review"],
        "source_hash": loaded["source_hash"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Avatar3dProfileError as exc:
        print(f"PMX profile error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
