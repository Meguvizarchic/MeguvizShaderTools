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
expected = json.loads((prefix / "checksums.json").read_text(encoding="utf-8"))
failures = []
files = []
for rel, claimed in expected.items():
    path = prefix / rel
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != claimed:
        failures.append("checksum:" + rel)
    files.append(rel)
for path in prefix.rglob("*"):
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
if not exe.is_file():
    failures.append("missing-executable")
    data = b""
else:
    data = exe.read_bytes()
    if sys_name == "windows":
        pe = struct.unpack_from("<I", data, 0x3c)[0] if len(data) >= 0x40 else 0
        expected_pe = 0xaa64 if machine in ("arm64", "aarch64") else 0x8664
        if data[:2] != b"MZ" or pe + 6 > len(data) or data[pe:pe+4] != b"PE\0\0" or struct.unpack_from("<H", data, pe+4)[0] != expected_pe:
            failures.append("host-format")
    elif sys_name == "linux":
        expected_elf = 0xb7 if machine in ("arm64", "aarch64") else 0x3e
        if len(data) < 20 or data[:4] != b"\x7fELF" or data[4] != 2 or struct.unpack_from("<H", data, 18)[0] != expected_elf:
            failures.append("host-format")
    elif sys_name == "darwin":
        if len(data) < 4 or data[:4] not in (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
            failures.append("host-format")
version = subprocess.run([str(exe), "--version-json"], capture_output=True, text=True, encoding="utf-8") if exe.is_file() else None
doctor = subprocess.run([str(exe), "doctor", "--lock", str(prefix / "share/MeguvizShaderTools/deps.lock.json"), "--offline"], capture_output=True, text=True, encoding="utf-8") if exe.is_file() else None
if not version or not doctor or version.returncode or doctor.returncode:
    failures.append("installed-tool")
report = {"status": "FAIL" if failures else "PASS", "failures": failures,
          "file_count": len(files), "executable_sha256": hashlib.sha256(data).hexdigest(),
          "version": json.loads(version.stdout) if version and not version.returncode else {},
          "doctor": json.loads(doctor.stdout) if doctor and not doctor.returncode else {},
          "checksums_sha256": hashlib.sha256((prefix / "checksums.json").read_bytes()).hexdigest(),
          "device_qualification": "INCONCLUSIVE", "host": host_id()}
args.report.parent.mkdir(parents=True, exist_ok=True)
args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
print(json.dumps({k:v for k,v in report.items() if k not in ("version", "doctor")}, ensure_ascii=False))
raise SystemExit(bool(failures))
