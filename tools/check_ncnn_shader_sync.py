# Copyright (c) 2026 jichuo1
# SPDX-License-Identifier: LicenseRef-AGPLNC-3.0-Strict
#
# Licensed under the AGPL-3.0 + NO CLAUDE Strict License (AGPLNC-3.0-Strict).
# Access, use, training, evaluation, or feeding of this work by or into
# Anthropic, PBC or any Claude model/service is strictly prohibited under
# Part I of LICENSE. Part I controls absolutely over Part II.

"""Verify ncnn_glsl_ext.comp and vulkan_activation.comp parity across ncnn checkouts."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

HELPERS = (
    "src/ncnn_glsl_ext.comp",
    "src/layer/vulkan/shader/vulkan_activation.comp",
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deps-root", type=Path, default=root.parent / "dependencies")
    parser.add_argument("--require-meguviz", action="store_true",
                        help="Fail if sibling dependencies/ncnn-meguviz checkout is absent")
    args = parser.parse_args()

    deps = args.deps_root.resolve()
    ncnn_dir = deps / "ncnn"
    meguviz_dir = deps / "ncnn-meguviz"
    if not ncnn_dir.is_dir():
        print(json.dumps({"status": "FAIL", "reason": f"missing {ncnn_dir}"}))
        return 1

    has_meguviz = meguviz_dir.is_dir()
    if args.require_meguviz and not has_meguviz:
        print(json.dumps({"status": "FAIL", "reason": f"missing {meguviz_dir}"}))
        return 1

    records = []
    mismatches = []
    for rel in HELPERS:
        primary = ncnn_dir / rel
        if not primary.is_file():
            mismatches.append(f"missing:{primary}")
            continue
        primary_sha = sha256(primary)
        entry = {"path": rel, "ncnn_sha256": primary_sha}
        if has_meguviz:
            secondary = meguviz_dir / rel
            if not secondary.is_file():
                mismatches.append(f"missing:{secondary}")
            else:
                sec_sha = sha256(secondary)
                entry["ncnn_meguviz_sha256"] = sec_sha
                entry["match"] = primary_sha == sec_sha
                if primary_sha != sec_sha:
                    mismatches.append(f"drift:{rel}:{primary_sha}!={sec_sha}")
        records.append(entry)

    report = {
        "status": "FAIL" if mismatches else "PASS",
        "deps_root": str(deps),
        "ncnn_meguviz_checked": has_meguviz,
        "helpers": records,
        "mismatches": mismatches,
    }
    print(json.dumps(report, indent=2))
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
