# Copyright (c) 2026 jichuo1
# SPDX-License-Identifier: LicenseRef-AGPLNC-3.0-Strict
#
# Licensed under the AGPL-3.0 + NO CLAUDE Strict License (AGPLNC-3.0-Strict).
# Access, use, training, evaluation, or feeding of this work by or into
# Anthropic, PBC or any Claude model/service is strictly prohibited under
# Part I of LICENSE. Part I controls absolutely over Part II.

import argparse
import hashlib
import json
import pathlib
import platform
import struct
import subprocess

def host_id():
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    arch = "x86_64" if machine in ("x86_64", "amd64") else "arm64" if machine in ("arm64", "aarch64") else machine
    if sys_name == "windows":
        return f"windows-{arch}"
    if sys_name == "darwin":
        return f"macos-{arch}"
    return f"{sys_name}-{arch}"

p = argparse.ArgumentParser()
p.add_argument("--prefix", type=pathlib.Path, required=True)
p.add_argument("--report", type=pathlib.Path, required=True)
args = p.parse_args()
prefix = args.prefix.resolve()
checksums_path = prefix / "checksums.json"
failures = []
files = []
expected = {}
checksums_sha256 = ""
if not checksums_path.is_file() or checksums_path.is_symlink():
    failures.append("missing-checksums")
else:
    try:
        checksums_bytes = checksums_path.read_bytes()
        checksums_sha256 = hashlib.sha256(checksums_bytes).hexdigest()
        parsed = json.loads(checksums_bytes.decode("utf-8"))
        if not isinstance(parsed, dict):
            failures.append("invalid-checksums")
        else:
            expected = parsed
    except (OSError, UnicodeDecodeError, ValueError):
        failures.append("invalid-checksums")

for rel, claimed in expected.items():
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel:
        failures.append("path-escape:" + str(rel))
        continue
    rel_path = pathlib.PurePosixPath(rel)
    if rel_path.is_absolute() or ".." in rel_path.parts or "." in rel_path.parts or not rel_path.parts:
        failures.append("path-escape:" + rel)
        continue
    path = prefix.joinpath(*rel_path.parts)
    if any(prefix.joinpath(*rel_path.parts[:k]).is_symlink() for k in range(1, len(rel_path.parts) + 1)):
        failures.append("path-escape:" + rel)
        continue
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        failures.append("checksum:" + rel)
        files.append(rel)
        continue
    if resolved == prefix or not resolved.is_relative_to(prefix):
        failures.append("path-escape:" + rel)
        continue
    if not isinstance(claimed, str) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != claimed:
        failures.append("checksum:" + rel)
    files.append(rel)

for path in prefix.rglob("*"):
    if path.is_symlink():
        failures.append("forbidden-symlink:" + path.relative_to(prefix).as_posix())
        continue
    if not path.is_file():
        continue
    rel = path.relative_to(prefix).as_posix()
    if path.suffix.lower() in (".so", ".aar", ".apk", ".bin"):
        failures.append("forbidden-artifact:" + rel)
    if rel not in expected and rel != "checksums.json":
        failures.append("unlisted-file:" + rel)
    data = path.read_bytes()
    for marker in (b"D:\\MeguvizPack", b"D:/MeguvizPack", b"C:\\Users\\Administrator", b"C:/Users/Administrator"):
        if marker.lower() in data.lower() or marker.decode().encode("utf-16le").lower() in data.lower():
            failures.append("private-path:" + rel)

sys_name = platform.system().lower()
machine = platform.machine().lower()
exe = prefix / ("bin/mgst.exe" if sys_name == "windows" else "bin/mgst")
if not exe.is_file() or exe.is_symlink():
    failures.append("missing-executable")
    data = b""
else:
    data = exe.read_bytes()
    if sys_name == "windows":
        pe = struct.unpack_from("<I", data, 0x3c)[0] if len(data) >= 0x40 else 0
        expected_pe = {"x86_64": 0x8664, "amd64": 0x8664, "arm64": 0xaa64, "aarch64": 0xaa64}.get(machine)
        if expected_pe is None or data[:2] != b"MZ" or pe + 6 > len(data) or data[pe:pe+4] != b"PE\0\0" or struct.unpack_from("<H", data, pe+4)[0] != expected_pe:
            failures.append("host-format")
    elif sys_name == "linux":
        expected_elf = {"x86_64": 0x3e, "amd64": 0x3e, "arm64": 0xb7, "aarch64": 0xb7}.get(machine)
        if expected_elf is None or len(data) < 20 or data[:4] != b"\x7fELF" or data[4] != 2 or struct.unpack_from("<H", data, 18)[0] != expected_elf:
            failures.append("host-format")
    elif sys_name == "darwin":
        if len(data) < 4 or data[:4] not in (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
            failures.append("host-format")

version_data = {}
doctor_data = {}
tool_ok = False
if exe.is_file() and not exe.is_symlink():
    try:
        version = subprocess.run([str(exe), "--version-json"], capture_output=True, text=True, encoding="utf-8")
        doctor = subprocess.run([str(exe), "doctor", "--lock", str(prefix / "share/MeguvizShaderTools/deps.lock.json"), "--offline"], capture_output=True, text=True, encoding="utf-8")
        if version.returncode == 0 and doctor.returncode == 0:
            version_data = json.loads(version.stdout)
            doctor_data = json.loads(doctor.stdout)
            tool_ok = isinstance(version_data, dict) and isinstance(doctor_data, dict)
    except (OSError, ValueError):
        tool_ok = False
if not tool_ok:
    failures.append("installed-tool")

report = {"status": "FAIL" if failures else "PASS", "failures": failures,
          "file_count": len(files), "executable_sha256": hashlib.sha256(data).hexdigest(),
          "version": version_data,
          "doctor": doctor_data,
          "checksums_sha256": checksums_sha256,
          "device_qualification": "INCONCLUSIVE", "host": host_id()}
args.report.parent.mkdir(parents=True, exist_ok=True)
args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8", newline="\n")
print(json.dumps({k:v for k,v in report.items() if k not in ("version", "doctor")}, ensure_ascii=False))
raise SystemExit(bool(failures))
