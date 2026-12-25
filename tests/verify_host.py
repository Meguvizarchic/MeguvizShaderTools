# Copyright (c) 2026 jichuo1
# SPDX-License-Identifier: LicenseRef-AGPLNC-3.0-Strict
#
# Licensed under the AGPL-3.0 + NO CLAUDE Strict License (AGPLNC-3.0-Strict).
# Access, use, training, evaluation, or feeding of this work by or into
# Anthropic, PBC or any Claude model/service is strictly prohibited under
# Part I of LICENSE. Part I controls absolutely over Part II.

import copy
import concurrent.futures
import hashlib
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import time

EXE = pathlib.Path(sys.argv[1]).resolve()
OUT = pathlib.Path(sys.argv[2]).resolve() / ("run-" + str(time.time_ns()))
OUT.mkdir(parents=True)
RECORDS = []


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical(value) + "\n", encoding="utf-8")


def run(*args, code=0):
    completed = subprocess.run([str(EXE), *map(str, args)], capture_output=True, text=True, encoding="utf-8")
    record = {"argv": [str(EXE), *map(str, args)], "exit_code": completed.returncode,
              "stdout": completed.stdout, "stderr": completed.stderr, "expected_exit": code}
    RECORDS.append(record)
    put(OUT / "commands.json", RECORDS)
    if completed.returncode != code:
        raise AssertionError(record)
    if completed.stdout.startswith("{"):
        return json.loads(completed.stdout)


ver = run("--version-json")["result"]
LOCKHASH = ver["toolchain_lock_hash"]
root = pathlib.Path(__file__).resolve().parents[1]
run("doctor", "--lock", root / "deps.lock.json", "--offline")

# SHA-256 expected values are independently produced by CPython hashlib.
for index, value in enumerate([b"", b"abc", bytes(range(256)), b"a" * 55, b"a" * 56,
                               b"a" * 63, b"a" * 64, b"a" * 65, b"a" * 1000000]):
    path = OUT / f"nist-{index}.data"
    path.write_bytes(value)
    assert run("hash", "--file", path)["result"]["sha256"] == digest(value)

shader = """#version 450
#extension GL_GOOGLE_include_directive : require
#include "a.glsl"
layout(local_size_x=8,local_size_y=1,local_size_z=1) in;
layout(set=0,binding=0) buffer Data { float values[]; } data;
layout(push_constant) uniform parameter {
FIELDS
} p;
layout(constant_id=0) const uint factor=1;
void main(){data.values[gl_GlobalInvocationID.x]=f(data.values[gl_GlobalInvocationID.x])+float(p.p0)*float(factor);}
""".replace("FIELDS", "\n".join(f"uint p{i};" for i in range(20)))
case = OUT / "fixture"
case.mkdir()
(case / "shader.comp").write_text(shader, encoding="utf-8")
(case / "a.glsl").write_text('#include "b.glsl"\nfloat f(float x){return g(x);}\n', encoding="utf-8")
(case / "b.glsl").write_text("float g(float x){return x+1.0;}\n", encoding="utf-8")
request = {"schema_version": 1, "logical_shader_id": "fixture/convert", "owner": {"repository": "fixture", "revision": "test-v1"},
           "source": {"path": "shader.comp", "sha256": digest((case / "shader.comp").read_bytes())},
           "includes": [{"name": n, "path": n, "sha256": digest((case / n).read_bytes())} for n in ["a.glsl", "b.glsl"]],
           "profile_id": "native-vulkan", "profile_version": "1", "entry_point": "main", "target_env": "vulkan1.0",
           "effective_options": {}, "numeric_profile": "reference-fp32", "toolchain_lock_hash": LOCKHASH,
           "required_flags": [], "optimization_passes": [], "resource_recipe": "glslang-default-pinned"}
put(case / "request.json", request)
a = run("compile", "--request", case / "request.json", "--out-dir", OUT / "artifacts/native")["result"]
assert a["spirv_sha256"] == digest((OUT / "artifacts/native/shader.spv").read_bytes())
assert a["reflection_sha256"] == digest((OUT / "artifacts/native/reflection.json").read_bytes())
abi = a["layout_abi"]
assert abi["local_size"] == [8, 1, 1]
assert len(abi["descriptor_sets"]) == 1 and abi["descriptor_sets"][0]["binding"] == 0
assert abi["push_constants"][0]["size"] == 80
assert len(abi["push_constants"][0]["members"]) == 20
assert abi["specialization_constants"][0]["id"] == 0
put(case / "expect.json", abi)
put(case / "ncnn-profile.json", {"profile_id": "ncnn-compat"})
run("validate", "--spirv", OUT / "artifacts/native/shader.spv", "--target-env", "vulkan1.0")
run("reflect", "--spirv", OUT / "artifacts/native/shader.spv", "--out", OUT / "standalone-reflection.json")
run("lint-abi", "--spirv", OUT / "artifacts/native/shader.spv", "--profile", case / "ncnn-profile.json", "--expect", case / "expect.json")
run("reproduce", "--request", case / "request.json", "--baseline", OUT / "artifacts/native", "--work-dir", OUT / "reproduced")
run("diff-abi", "--before", OUT / "standalone-reflection.json", "--after", OUT / "reproduced/reflection.json")

ncnn = copy.deepcopy(request)
ncnn.update(profile_id="ncnn-compat", profile_version="20261020", resource_recipe="ncnn-20261020",
            ncnn_revision="7e36d25cb153092ba87a60530455c7376fedf452",
            target_facts={"provenance": "synthetic", "maintenance4_enabled": False, "support_fp16_storage": False,
                          "shader_int64": False, "shader_int16": False, "moltenvk": False, "device_defines": []})
put(case / "ncnn.json", ncnn)
run("render-ncnn", "--request", case / "ncnn.json", "--out-dir", OUT / "rendered")
run("compile", "--request", case / "ncnn.json", "--out-dir", OUT / "artifacts/ncnn")

unicode_case = OUT / "空格 Unicode consumer"
shutil.copytree(case, unicode_case)
assert run("compile", "--request", unicode_case / "request.json", "--out-dir", unicode_case / "产物")["result"]["variant_key"] == a["variant_key"]

# Different output generations can compile concurrently without a shared mutable cache.
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
    futures = [pool.submit(subprocess.run, [str(EXE), "compile", "--request", str(case / "request.json"),
                "--out-dir", str(OUT / f"parallel-{i}")], capture_output=True, text=True, encoding="utf-8") for i in range(3)]
    for i, future in enumerate(futures):
        r = future.result()
        RECORDS.append({"case": f"parallel-{i}", "exit_code": r.returncode, "stdout": r.stdout, "stderr": r.stderr})
        assert r.returncode == 0 and json.loads(r.stdout)["result"]["spirv_sha256"] == a["spirv_sha256"]

# Native Vulkan accepts layouts that ncnn's deliberately narrow parser cannot consume.
for tag, source in [("set-one", shader.replace("set=0", "set=1")),
                    ("sparse-binding", shader.replace("binding=0", "binding=2")),
                    ("sparse-spec", shader.replace("constant_id=0", "constant_id=2"))]:
    q = copy.deepcopy(request)
    (case / f"{tag}.comp").write_text(source, encoding="utf-8")
    q["source"] = {"path": f"{tag}.comp", "sha256": digest((case / f"{tag}.comp").read_bytes())}
    put(case / f"{tag}.json", q)
    run("compile", "--request", case / f"{tag}.json", "--out-dir", OUT / tag)
    run("validate", "--spirv", OUT / tag / "shader.spv", "--target-env", "vulkan1.0")
    run("lint-abi", "--spirv", OUT / tag / "shader.spv", "--profile", case / "ncnn-profile.json", "--expect", case / "expect.json", code=7)

# Removing OpName and OpMemberName keeps valid SPIR-V but breaks the ncnn layout protocol.
words = list(struct.unpack("<" + "I" * ((OUT / "artifacts/native/shader.spv").stat().st_size // 4),
                           (OUT / "artifacts/native/shader.spv").read_bytes()))
stripped = words[:5]
i = 5
while i < len(words):
    count, opcode = words[i] >> 16, words[i] & 65535
    assert count and i + count <= len(words)
    if opcode not in (5, 6):
        stripped.extend(words[i:i+count])
    i += count
(OUT / "stripped.spv").write_bytes(struct.pack("<" + "I" * len(stripped), *stripped))
run("validate", "--spirv", OUT / "stripped.spv", "--target-env", "vulkan1.0")
run("lint-abi", "--spirv", OUT / "stripped.spv", "--profile", case / "ncnn-profile.json", "--expect", case / "expect.json", code=7)

put(case / "index.json", {"schema_version": 1, "profile_id": "native-vulkan", "profile_version": "1", "artifacts": ["native"]})
run("pack", "--index", case / "index.json", "--artifacts", OUT / "artifacts", "--out-dir", OUT / "pack")
manifest = run("verify", "--pack", OUT / "pack")["result"]
run("inspect", "--pack", OUT / "pack", "--format", "json")
for entry in manifest["artifacts"]:
    assert entry["reflection_sha256"] == digest((OUT / "pack" / entry["reflection_path"]).read_bytes())
claimed = manifest.pop("manifest_hash")
assert claimed == digest(canonical(manifest).encode())
put(case / "catalog.json", {"variants": [{"variant_key": a["variant_key"], "declared_conditions": ["synthetic-only"]}]})
put(case / "trace.json", {"requests": [{"variant_key": a["variant_key"], "conditions": ["synthetic-only"]}]})
run("coverage", "--catalog", case / "catalog.json", "--requests", case / "trace.json", "--pack", OUT / "pack", "--strict")
put(case / "missing.json", {"variants": [{"variant_key": "1" * 64, "declared_conditions": []}]})
run("coverage", "--catalog", case / "missing.json", "--requests", case / "trace.json", "--pack", OUT / "pack", "--strict", code=10)
(case / "trace.jsonl").write_text(canonical({"variant_key": a["variant_key"], "conditions": ["synthetic-only"]}) + "\n", encoding="utf-8")
run("coverage", "--catalog", case / "catalog.json", "--requests", case / "trace.jsonl", "--pack", OUT / "pack", "--strict")
put(case / "no-conditions.json", {"requests": [{"variant_key": a["variant_key"]}]})
run("coverage", "--catalog", case / "catalog.json", "--requests", case / "no-conditions.json", "--pack", OUT / "pack", "--strict", code=10)
run("inspect", "--pack", OUT / "pack", "--format", "text")
run("inspect", "--pack", OUT / "pack", "--format", "invalid", code=2)
run("doctor", "--lock", root / "deps.lock.json", "--jobs", "1x", code=2)
run("doctor", "--lock", root / "deps.lock.json", "--unknown-option", "value", code=2)
empty_output = OUT / "cmake-precreated-empty-directory"
empty_output.mkdir()
run("compile", "--request", case / "request.json", "--out-dir", empty_output)

# Stable schema failures, Unicode, complexity and bounded parser errors.
negative_json = [("duplicate", '{"schema_version":1,"schema_version":1}', 4),
                 ("float", '{"x":1.5}', 4), ("unsafe", '{"x":9007199254740992}', 4),
                 ("surrogate", '{"x":"\\ud800"}', 4), ("leading-zero", '{"x":01}', 4),
                 ("trailing", '{} garbage', 4), ("depth", '['*66+'0'+']'*66, 4)]
for tag, content, code in negative_json:
    f = case / (tag + ".json")
    f.write_text(content, encoding="utf-8")
    run("compile", "--request", f, "--out-dir", OUT / ("bad-" + tag), code=code)
bad = case / "invalid-utf8.json"
bad.write_bytes(b'{"x":"\xff"}')
run("compile", "--request", bad, "--out-dir", OUT / "bad-utf8", code=4)
for tag, key, value, code in [("source-hash", "source", {"path": "shader.comp", "sha256": "1" * 64}, 8),
                             ("traversal", "source", {"path": "../shader.comp", "sha256": "1" * 64}, 4),
                             ("unknown", "unknown", 1, 4), ("major", "schema_version", 2, 4),
                             ("flags", "required_flags", ["new-required"], 3),
                             ("lock", "toolchain_lock_hash", "2" * 64, 8),
                             ("env", "target_env", "vulkan9.0", 3)]:
    q = copy.deepcopy(request); q[key] = value
    put(case / f"{tag}.json", q)
    run("compile", "--request", case / f"{tag}.json", "--out-dir", OUT / tag, code=code)
for tag, source in [("syntax", "#version 450\nnot a shader"), ("include", shader.replace('"a.glsl"', '"missing.glsl"'))]:
    q = copy.deepcopy(request)
    (case / f"{tag}.comp").write_text(source, encoding="utf-8")
    q["source"] = {"path": f"{tag}.comp", "sha256": digest((case / f"{tag}.comp").read_bytes())}
    put(case / f"{tag}.json", q)
    run("compile", "--request", case / f"{tag}.json", "--out-dir", OUT / tag, code=5)
for tag, data in [("magic", b'not a shader'*8), ("truncated", (OUT / "artifacts/native/shader.spv").read_bytes()[:-1])]:
    f = OUT / (tag + ".spv"); f.write_bytes(data)
    run("validate", "--spirv", f, "--target-env", "vulkan1.0", code=6)
shutil.copytree(OUT / "pack", OUT / "corrupted-pack")
blob = next((OUT / "corrupted-pack/blobs").iterdir())
blob.write_bytes(blob.read_bytes() + b'bad')
run("verify", "--pack", OUT / "corrupted-pack", code=8)
run("compile", "--request", case / "request.json", "--out-dir", OUT / "artifacts/native", code=9)
assert digest((OUT / "artifacts/native/shader.spv").read_bytes()) == a["spirv_sha256"]
run("compile", "--request", case / "request.json", "--source", "ignored.comp", "--out-dir", OUT / "override", code=2)

# Include changes alter the key, reverting restores the original content identity.
original = (case / "b.glsl").read_bytes()
(case / "b.glsl").write_bytes(original.replace(b'1.0', b'2.0'))
run("compile", "--request", case / "request.json", "--out-dir", OUT / "stale-include", code=8)
changed = copy.deepcopy(request)
changed["includes"][1]["sha256"] = digest((case / "b.glsl").read_bytes())
put(case / "changed-include.json", changed)
assert run("compile", "--request", case / "changed-include.json", "--out-dir", OUT / "changed-include")["result"]["variant_key"] != a["variant_key"]
(case / "b.glsl").write_bytes(original)
assert run("compile", "--request", case / "request.json", "--out-dir", OUT / "reverted-include")["result"]["variant_key"] == a["variant_key"]

# Independent regressions for rejected versions, final diagnostic state and verified reuse.
shutil.copytree(OUT / "pack", OUT / "unknown-version-pack")
unknown = json.loads((OUT / "unknown-version-pack/manifest.json").read_text(encoding="utf-8"))
unknown["profile_version"] = "unknown"
unknown.pop("manifest_hash", None)
unknown["manifest_hash"] = digest(canonical(unknown).encode("utf-8"))
put(OUT / "unknown-version-pack/manifest.json", unknown)
run("verify", "--pack", OUT / "unknown-version-pack", code=3)
report_failure = run("--version-json", "--report", OUT, code=9)
assert report_failure["status"] == "FAIL" and report_failure["exit_code"] == 9
mixed = run("--version-json", "--report", OUT / "mixed-report.json", "--diagnostics-json", OUT, code=9)
assert mixed["status"] == "FAIL" and mixed["exit_code"] == 9
mixed_file = json.loads((OUT / "mixed-report.json").read_text(encoding="utf-8"))
assert mixed_file["status"] == "FAIL" and mixed_file["exit_code"] == 9
reused = run("compile", "--request", case / "request.json", "--out-dir", OUT / "artifacts/native", "--reuse")
assert reused["reused_existing"] and reused["result"]["spirv_sha256"] == a["spirv_sha256"]
reused_pack = run("pack", "--index", case / "index.json", "--artifacts", OUT / "artifacts", "--out-dir", OUT / "pack", "--reuse")
assert reused_pack["reused_existing"]
other_identity = copy.deepcopy(request)
other_identity["logical_shader_id"] = "fixture/different-owner"
put(case / "different-owner.json", other_identity)
run("compile", "--request", case / "different-owner.json", "--out-dir", OUT / "artifacts/native", "--reuse", code=8)
shutil.copytree(OUT / "artifacts/native", OUT / "corrupt-reuse")
(OUT / "corrupt-reuse/shader.spv").write_bytes((OUT / "corrupt-reuse/shader.spv").read_bytes() + b"bad")
run("compile", "--request", case / "request.json", "--out-dir", OUT / "corrupt-reuse", "--reuse", code=8)
assert digest((OUT / "artifacts/native/shader.spv").read_bytes()) == a["spirv_sha256"]

# ncnn-compat artifacts emit full execution bindings (effective_options, target_facts, target_facts_hash)
# and survive pack + verify + reuse; tampering or partial triplets are rejected.
ncnn_artifact = json.loads((OUT / "artifacts/ncnn/artifact.json").read_text(encoding="utf-8"))
assert ncnn_artifact["effective_options"] == ncnn["effective_options"]
assert ncnn_artifact["target_facts"] == ncnn["target_facts"]
assert ncnn_artifact["target_facts_hash"] == digest(canonical(ncnn["target_facts"]).encode("utf-8"))
ncnn_mixed = copy.deepcopy(ncnn)
ncnn_mixed["effective_options"] = {"use_fp16_storage": True, "use_fp16_packed": True, "use_fp16_arithmetic": False}
ncnn_mixed["target_facts"]["support_fp16_storage"] = True
ncnn_mixed["numeric_profile"] = "fp16-storage-fp32-arithmetic"
put(case / "ncnn-mixed.json", ncnn_mixed)
mixed_art = run("compile", "--request", case / "ncnn-mixed.json", "--out-dir", OUT / "artifacts/ncnn-mixed")["result"]
assert mixed_art["effective_options"] == ncnn_mixed["effective_options"]
assert mixed_art["target_facts"] == ncnn_mixed["target_facts"]
assert mixed_art["target_facts_hash"] == digest(canonical(ncnn_mixed["target_facts"]).encode("utf-8"))
put(case / "ncnn-index.json", {"schema_version": 1, "profile_id": "ncnn-compat", "profile_version": "20261020",
                               "artifacts": ["ncnn", "ncnn-mixed"]})
run("pack", "--index", case / "ncnn-index.json", "--artifacts", OUT / "artifacts", "--out-dir", OUT / "ncnn-pack")
ncnn_manifest = run("verify", "--pack", OUT / "ncnn-pack")["result"]
assert len(ncnn_manifest["artifacts"]) == 2
assert run("compile", "--request", case / "ncnn.json", "--out-dir", OUT / "artifacts/ncnn", "--reuse")["reused_existing"]
assert run("pack", "--index", case / "ncnn-index.json", "--artifacts", OUT / "artifacts", "--out-dir", OUT / "ncnn-pack", "--reuse")["reused_existing"]
shutil.copytree(OUT / "ncnn-pack", OUT / "ncnn-pack-tampered-facts")
tampered = json.loads((OUT / "ncnn-pack-tampered-facts/manifest.json").read_text(encoding="utf-8"))
tampered["artifacts"][0]["target_facts_hash"] = "1" * 64
tampered.pop("manifest_hash", None)
tampered["manifest_hash"] = digest(canonical(tampered).encode("utf-8"))
put(OUT / "ncnn-pack-tampered-facts/manifest.json", tampered)
run("verify", "--pack", OUT / "ncnn-pack-tampered-facts", code=8)
shutil.copytree(OUT / "ncnn-pack", OUT / "ncnn-pack-partial-binding")
partial = json.loads((OUT / "ncnn-pack-partial-binding/manifest.json").read_text(encoding="utf-8"))
partial["artifacts"][0].pop("target_facts_hash")
partial.pop("manifest_hash", None)
partial["manifest_hash"] = digest(canonical(partial).encode("utf-8"))
put(OUT / "ncnn-pack-partial-binding/manifest.json", partial)
run("verify", "--pack", OUT / "ncnn-pack-partial-binding", code=4)
shutil.copytree(OUT / "ncnn-pack", OUT / "ncnn-pack-bad-macro")
bad_macro = json.loads((OUT / "ncnn-pack-bad-macro/manifest.json").read_text(encoding="utf-8"))
bad_macro["artifacts"][0]["target_facts"]["device_defines"] = [{"name": "123 bad!", "token": "1"}]
bad_macro["artifacts"][0]["target_facts_hash"] = digest(canonical(bad_macro["artifacts"][0]["target_facts"]).encode("utf-8"))
bad_macro.pop("manifest_hash", None)
bad_macro["manifest_hash"] = digest(canonical(bad_macro).encode("utf-8"))
put(OUT / "ncnn-pack-bad-macro/manifest.json", bad_macro)
run("verify", "--pack", OUT / "ncnn-pack-bad-macro", code=4)

# Phase 3: native-vulkan vulkan1.2 + custom entry_point and parallel compile-batch (--jobs).
vk12 = copy.deepcopy(request)
vk12["target_env"] = "vulkan1.2"
vk12["entry_point"] = "custom_entry"
vk12["logical_shader_id"] = "fixture/vk12-custom"
put(case / "vk12.json", vk12)
vk12_art = run("compile", "--request", case / "vk12.json", "--out-dir", OUT / "artifacts/vk12")["result"]
assert vk12_art["target_env"] == "vulkan1.2" and vk12_art["entry_point"] == "custom_entry"
run("validate", "--spirv", OUT / "artifacts/vk12/shader.spv", "--target-env", "vulkan1.2")
assert run("compile", "--request", case / "vk12.json", "--out-dir", OUT / "artifacts/vk12", "--reuse")["reused_existing"]
ncnn_bad_entry = copy.deepcopy(ncnn)
ncnn_bad_entry["entry_point"] = "custom_entry"
put(case / "ncnn-bad-entry.json", ncnn_bad_entry)
run("compile", "--request", case / "ncnn-bad-entry.json", "--out-dir", OUT / "ncnn-bad-entry", code=3)
bad_entry = copy.deepcopy(request)
bad_entry["entry_point"] = "123invalid"
put(case / "bad-entry.json", bad_entry)
run("compile", "--request", case / "bad-entry.json", "--out-dir", OUT / "bad-entry", code=3)

batch_manifest = {
    "schema_version": 1,
    "items": [
        {"request": str(case / "request.json"), "out_dir": "item0"},
        {"request": str(case / "vk12.json"), "out_dir": "item1"},
        {"request": str(case / "ncnn.json"), "out_dir": "item2"},
        {"request": str(case / "ncnn-mixed.json"), "out_dir": "item3"},
    ],
}
put(case / "batch.json", batch_manifest)
batch_res = run("compile-batch", "--batch", case / "batch.json", "--out-dir", OUT / "batch-out", "--jobs", "4")
assert not batch_res["reused_existing"]
assert batch_res["result"]["compiled_count"] == 4 and batch_res["result"]["reused_count"] == 0
assert batch_res["result"]["items"][0]["spirv_sha256"] == a["spirv_sha256"]
assert batch_res["result"]["items"][1]["spirv_sha256"] == vk12_art["spirv_sha256"]
assert batch_res["result"]["items"][2]["spirv_sha256"] == ncnn_artifact["spirv_sha256"]
assert batch_res["result"]["items"][3]["spirv_sha256"] == mixed_art["spirv_sha256"]
batch_reused = run("compile-batch", "--batch", case / "batch.json", "--out-dir", OUT / "batch-out", "--jobs", "4", "--reuse")
assert batch_reused["reused_existing"] and batch_reused["result"]["reused_count"] == 4 and batch_reused["result"]["compiled_count"] == 0
dup_batch = {"schema_version": 1, "items": [{"request": "request.json", "out_dir": "dup"}, {"request": "vk12.json", "out_dir": "dup"}]}
put(case / "dup-batch.json", dup_batch)
run("compile-batch", "--batch", case / "dup-batch.json", "--out-dir", OUT / "dup-out", "--jobs", "2", code=4)
nested_batch = {"schema_version": 1, "items": [{"request": "request.json", "out_dir": "nest"}, {"request": "vk12.json", "out_dir": "nest/sub"}]}
put(case / "nested-batch.json", nested_batch)
run("compile-batch", "--batch", case / "nested-batch.json", "--out-dir", OUT / "nested-out", "--jobs", "2", code=4)
broken_src = case / "broken.comp"
broken_src.write_text("#version 450\nvoid main() { syntax error; }\n", encoding="utf-8")
broken_req = copy.deepcopy(request)
broken_req["source"] = {"path": "broken.comp", "sha256": digest(broken_src.read_bytes())}
put(case / "broken-req.json", broken_req)
run("compile", "--request", case / "broken-req.json", "--out-dir", OUT / "broken-out/item", code=5)
assert not any(p.name.startswith("item.tmp-") for p in (OUT / "broken-out").iterdir()) if (OUT / "broken-out").exists() else True

# Phase 4: opt-in SPIRV-Tools-opt safe-perf recipe preserving interface & OpName/OpMemberName.
opt_native = copy.deepcopy(request)
opt_native["optimization_passes"] = ["safe-perf"]
put(case / "opt-native.json", opt_native)
opt_native_art = run("compile", "--request", case / "opt-native.json", "--out-dir", OUT / "artifacts/opt-native")["result"]
assert opt_native_art["variant_key"] != a["variant_key"]
assert opt_native_art["layout_abi"] == a["layout_abi"]
assert run("compile", "--request", case / "opt-native.json", "--out-dir", OUT / "artifacts/opt-native", "--reuse")["reused_existing"]
# --reuse must reject mismatched optimization_passes ([] vs ["safe-perf"]) with exit 8.
run("compile", "--request", case / "request.json", "--out-dir", OUT / "artifacts/opt-native", "--reuse", code=8)
# Repeat compile determinism check for safe-perf.
opt_native_repeat = run("compile", "--request", case / "opt-native.json", "--out-dir", OUT / "artifacts/opt-native-repeat")["result"]
assert opt_native_repeat["spirv_sha256"] == opt_native_art["spirv_sha256"]
for opt_env in ("vulkan1.1", "vulkan1.2", "vulkan1.3"):
    q_env = copy.deepcopy(opt_native)
    q_env["target_env"] = opt_env
    put(case / f"opt-{opt_env}.json", q_env)
    r_env = run("compile", "--request", case / f"opt-{opt_env}.json", "--out-dir", OUT / f"artifacts/opt-{opt_env}")["result"]
    assert r_env["layout_abi"] == a["layout_abi"]
opt_ncnn = copy.deepcopy(ncnn)
opt_ncnn["optimization_passes"] = ["safe-perf"]
put(case / "opt-ncnn.json", opt_ncnn)
opt_ncnn_art = run("compile", "--request", case / "opt-ncnn.json", "--out-dir", OUT / "artifacts/opt-ncnn")["result"]
assert opt_ncnn_art["variant_key"] != ncnn_artifact["variant_key"]
assert opt_ncnn_art["layout_abi"] == ncnn_artifact["layout_abi"]
# Unused PushConstant block on vulkan1.0: if ADCE eliminates it, mgst must fail closed (exit 7) rather than silently altering layout_abi.
unused_pc_src = case / "unused_pc.comp"
unused_pc_src.write_text("#version 450\nlayout(local_size_x=1) in;\nlayout(binding=0) buffer B { float d[]; };\nlayout(push_constant) uniform parameter { int unused_v; } p;\nvoid main() { d[gl_GlobalInvocationID.x] = 1.0; }\n", encoding="utf-8")
unused_pc_req = copy.deepcopy(opt_native)
unused_pc_req["target_env"] = "vulkan1.0"
unused_pc_req["source"] = {"path": "unused_pc.comp", "sha256": digest(unused_pc_src.read_bytes())}
put(case / "unused-pc-opt.json", unused_pc_req)
run("compile", "--request", case / "unused-pc-opt.json", "--out-dir", OUT / "unused-pc-opt", code=7)
for bad_passes, tag in [(["strip-debug"], "bad-opt-strip"), (["safe-perf", "safe-perf"], "bad-opt-dup"), ([123], "bad-opt-int"), ([None], "bad-opt-null")]:
    q_bad = copy.deepcopy(request)
    q_bad["optimization_passes"] = bad_passes
    put(case / f"{tag}.json", q_bad)
    run("compile", "--request", case / f"{tag}.json", "--out-dir", OUT / tag, code=3)

# Edge-case hardening regressions (P0/P1/P2):
# 1. renderer() O(1)-stack #version lexer: large leading trivia & #version inside comments.
for tag, src_text, exp_code in [
    ("lead-ws-16k", " " * 16384 + shader, 0),
    ("lead-blk-64k", "/*" + "a" * 65536 + "*/\n" + shader, 0),
    ("lead-line-ver", "// Requires #version 450\n" + shader, 0),
    ("lead-blk-ver", "/* Uses #version 450 */\n" + shader, 0),
    ("lead-space-hash-ver", shader.replace("#version 450", "#   version 450", 1), 0),
    ("lead-unclosed-blk", "/* #version 450\n" + shader, 4),
    ("lead-ver-ident", "#versionfoo\n" + shader, 4),
]:
    p_src = case / f"edge-{tag}.comp"
    p_src.write_text(src_text, encoding="utf-8")
    q_edge = copy.deepcopy(ncnn)
    q_edge["source"] = {"path": p_src.name, "sha256": digest(p_src.read_bytes())}
    put(case / f"edge-{tag}.json", q_edge)
    run("compile", "--request", case / f"edge-{tag}.json", "--out-dir", OUT / f"edge-{tag}", code=exp_code)

# 2. verify() logical_shader_id / reflection_path / abi_version strictness & inspect --format text safety.
for tag, mutate in [
    ("id-int", lambda mm: mm["artifacts"][0].__setitem__("logical_shader_id", 123)),
    ("id-empty", lambda mm: mm["artifacts"][0].__setitem__("logical_shader_id", "")),
    ("id-missing", lambda mm: mm["artifacts"][0].pop("logical_shader_id")),
    ("refl-partial", lambda mm: mm["artifacts"][0].pop("reflection_path")),
    ("abi-extra", lambda mm: mm["abi_version"].__setitem__("extra", 1)),
]:
    p_bad = OUT / f"edge-manifest-{tag}"
    shutil.copytree(OUT / "pack", p_bad)
    mm = json.loads((p_bad / "manifest.json").read_text(encoding="utf-8"))
    mutate(mm)
    mm.pop("manifest_hash", None)
    mm["manifest_hash"] = digest(canonical(mm).encode("utf-8"))
    put(p_bad / "manifest.json", mm)
    run("verify", "--pack", p_bad, code=4)
    run("inspect", "--pack", p_bad, "--format", "text", code=4)

# 3. write() flush/close error detection (/dev/full) and read() unreadable 0-byte file detection.
if os.name == "posix" and pathlib.Path("/dev/full").exists():
    full_rep = run("--version-json", "--report", "/dev/full", code=9)
    assert full_rep["status"] == "FAIL" and full_rep["exit_code"] == 9
if os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0:
    empty_unreadable = OUT / "empty-000.bin"
    empty_unreadable.write_bytes(b"")
    os.chmod(empty_unreadable, 0)
    try:
        run("hash", "--file", empty_unreadable, code=9)
    finally:
        os.chmod(empty_unreadable, 0o644)

# 4. Trailing slashes on compile / pack / compile-batch, broken-symlink TempDir, and within() symlink confinement.
run("compile", "--request", case / "request.json", "--out-dir", str(OUT / "trailing-compile") + "/")
run("pack", "--index", case / "index.json", "--artifacts", OUT / "artifacts", "--out-dir", str(OUT / "trailing-pack") + "/")
put(case / "trailing-batch.json", {"schema_version": 1, "items": [{"request": "request.json", "out_dir": "item0/"}]})
run("compile-batch", "--batch", case / "trailing-batch.json", "--out-dir", str(OUT / "trailing-batch") + "/", "--jobs", "2")
try:
    broken_out = OUT / "broken-out-symlink"
    os.symlink(OUT / "nonexistent-target-xyz", broken_out)
    broken_res = run("compile", "--request", case / "request.json", "--out-dir", broken_out, code=9)
    assert broken_res["cause_code"] == "immutable_output_exists"
    self_batch_dir = OUT / "self-symlink-batch"
    self_batch_dir.mkdir()
    os.symlink(".", self_batch_dir / "self_link")
    put(case / "self-link-batch.json", {"schema_version": 1, "items": [{"request": str(case / "request.json"), "out_dir": "self_link"}]})
    self_res = run("compile-batch", "--batch", case / "self-link-batch.json", "--out-dir", self_batch_dir, code=4)
    assert self_res["cause_code"] == "path_escape"
    sib_a = OUT / "sib_foo"
    sib_b = OUT / "sib_foobar"
    sib_a.mkdir()
    sib_b.mkdir()
    (sib_b / "secret.comp").write_text("#version 450\nlayout(local_size_x=1) in;\nvoid main(){}\n", encoding="utf-8")
    os.symlink(sib_b / "secret.comp", sib_a / "escape.comp")
    q_sib = copy.deepcopy(request)
    q_sib["includes"] = []
    q_sib["source"] = {"path": "escape.comp", "sha256": digest((sib_b / "secret.comp").read_bytes())}
    put(sib_a / "req.json", q_sib)
    sib_res = run("compile", "--request", sib_a / "req.json", "--out-dir", OUT / "sib-out", code=4)
    assert sib_res["cause_code"] == "path_escape"
    esc_pack = OUT / "manifest-symlink-escape-pack"
    shutil.copytree(OUT / "pack", esc_pack)
    (esc_pack / "manifest.json").unlink()
    os.symlink((OUT / "pack/manifest.json").resolve(), esc_pack / "manifest.json")
    esc_manifest_res = run("verify", "--pack", esc_pack, code=4)
    assert esc_manifest_res["cause_code"] == "path_escape"
except OSError:
    pass

# 5. coverage --strict --report preserves full breakdown in result on exit 10.
cov_fail_file = OUT / "cov-fail-report.json"
cov_fail_stdout = run("coverage", "--catalog", case / "catalog.json", "--requests", case / "no-conditions.json",
                      "--pack", OUT / "pack", "--strict", "--report", cov_fail_file, code=10)
cov_fail_disk = json.loads(cov_fail_file.read_text(encoding="utf-8"))
assert cov_fail_stdout["result"] and cov_fail_stdout["result"]["declared_conditions_untested"]
assert cov_fail_disk["exit_code"] == 10 and cov_fail_disk["result"] == cov_fail_stdout["result"]

# 6. source.d target escaping for spaces, '#', and '$'.
dep_dir = OUT / "dep space #hash $d"
run("compile", "--request", case / "request.json", "--out-dir", dep_dir)
dep_text = (dep_dir / "source.d").read_text(encoding="utf-8")
dep_target = dep_text.split(": ", 1)[0]
assert "dep\\ space\\ \\#hash\\ $$d/shader.spv" in dep_target, dep_text

# 7. Reserved vulkan_activation.comp include rejected on ncnn-compat.
(case / "user_act.comp").write_text("#error SHOULD_NOT_BE_OVERRIDDEN\n", encoding="utf-8")
q_res_act = copy.deepcopy(ncnn)
q_res_act["includes"] = list(q_res_act["includes"]) + [
    {"name": "vulkan_activation.comp", "path": "user_act.comp", "sha256": digest((case / "user_act.comp").read_bytes())}
]
put(case / "reserved-act.json", q_res_act)
assert run("compile", "--request", case / "reserved-act.json", "--out-dir", OUT / "reserved-act", code=4)["cause_code"] == "reserved_include_name"

# 8. Strict request typing: eager target_facts/effective_options booleans, native effective_options object, non-empty include name.
q_sc_tf = copy.deepcopy(ncnn)
q_sc_tf["target_facts"]["support_fp16_storage"] = "not-a-bool"
put(case / "sc-tf.json", q_sc_tf)
run("compile", "--request", case / "sc-tf.json", "--out-dir", OUT / "sc-tf", code=4)

q_sc_eo = copy.deepcopy(ncnn)
q_sc_eo["effective_options"] = {"use_bf16_storage": True, "use_fp16_packed": "not-a-bool"}
put(case / "sc-eo.json", q_sc_eo)
run("compile", "--request", case / "sc-eo.json", "--out-dir", OUT / "sc-eo", code=4)

q_nat_eo = copy.deepcopy(request)
q_nat_eo["effective_options"] = 123
put(case / "nat-eo.json", q_nat_eo)
run("compile", "--request", case / "nat-eo.json", "--out-dir", OUT / "nat-eo", code=4)

for inc_tag, bad_inc in [
    ("inc-missing-name", [{"path": "a.glsl", "sha256": digest((case / "a.glsl").read_bytes())}]),
    ("inc-empty-name", [{"name": "", "path": "a.glsl", "sha256": digest((case / "a.glsl").read_bytes())}]),
]:
    q_inc = copy.deepcopy(request)
    q_inc["includes"] = bad_inc
    put(case / f"{inc_tag}.json", q_inc)
    run("compile", "--request", case / f"{inc_tag}.json", "--out-dir", OUT / inc_tag, code=4)

# 9. Empty --jobs "", duplicate OpCapability deduplication, lint-abi strict profile keys, diff-abi object requirement.
run("doctor", "--lock", root / "deps.lock.json", "--jobs", "", code=2)

spv_words = list(struct.unpack("<" + "I" * ((OUT / "artifacts/native/shader.spv").stat().st_size // 4),
                               (OUT / "artifacts/native/shader.spv").read_bytes()))
dup_cap_words = spv_words[:5] + [(2 << 16) | 17, 1] + spv_words[5:]
(OUT / "dup-cap.spv").write_bytes(struct.pack("<" + "I" * len(dup_cap_words), *dup_cap_words))
dup_cap_refl = run("reflect", "--spirv", OUT / "dup-cap.spv", "--out", OUT / "dup-cap-refl.json")["result"]
assert len(dup_cap_refl["required_caps"]) == len(set(dup_cap_refl["required_caps"]))

put(case / "extra-profile.json", {"profile_id": "native-vulkan", "unexpected": 1})
run("lint-abi", "--spirv", OUT / "artifacts/native/shader.spv", "--profile", case / "extra-profile.json", "--expect", case / "expect.json", code=4)
(case / "null.json").write_text("null\n", encoding="utf-8")
(case / "null-abi.json").write_text('{"layout_abi":null}\n', encoding="utf-8")
run("diff-abi", "--before", case / "null.json", "--after", case / "null-abi.json", code=4)

# 10. Release packaging & verification hardening (package_candidate.py & verify_release.py).
rel_prefix = OUT / "rel-prefix"
(rel_prefix / "bin").mkdir(parents=True)
(rel_prefix / "share/MeguvizShaderTools").mkdir(parents=True)
shutil.copy2(EXE, rel_prefix / "bin" / EXE.name)
shutil.copy2(root / "deps.lock.json", rel_prefix / "share/MeguvizShaderTools/deps.lock.json")
(rel_prefix / "share/MeguvizShaderTools/checksums.json").write_text("{}\n", encoding="utf-8")
r_self_zip = subprocess.run([sys.executable, "-B", str(root / "tools/package_candidate.py"),
                             "--prefix", str(rel_prefix), "--out", str(rel_prefix / "self.zip")],
                            capture_output=True, text=True, encoding="utf-8")
assert r_self_zip.returncode != 0
try:
    broken_zip_target = OUT / "broken-zip-target.zip"
    broken_zip_link = OUT / "broken-zip-link.zip"
    os.symlink(broken_zip_target, broken_zip_link)
    r_broken_zip = subprocess.run([sys.executable, "-B", str(root / "tools/package_candidate.py"),
                                   "--prefix", str(rel_prefix), "--out", str(broken_zip_link)],
                                  capture_output=True, text=True, encoding="utf-8")
    assert r_broken_zip.returncode != 0 and not broken_zip_target.exists()
except OSError:
    pass
r_pkg = subprocess.run([sys.executable, "-B", str(root / "tools/package_candidate.py"),
                        "--prefix", str(rel_prefix), "--out", str(OUT / "candidate.zip")],
                       capture_output=True, text=True, encoding="utf-8")
assert r_pkg.returncode == 0, r_pkg.stderr
assert b"\r\n" not in (rel_prefix / "checksums.json").read_bytes()
r_ver_ok = subprocess.run([sys.executable, "-B", str(root / "tools/verify_release.py"),
                           "--prefix", str(rel_prefix), "--report", str(OUT / "rel-ok.json")],
                          capture_output=True, text=True, encoding="utf-8")
assert r_ver_ok.returncode == 0, r_ver_ok.stdout + r_ver_ok.stderr
outside_file = OUT / "outside-secret.txt"
outside_file.write_text("secret\n", encoding="utf-8")
tampered_checks = json.loads((rel_prefix / "checksums.json").read_text(encoding="utf-8"))
tampered_checks["../outside-secret.txt"] = digest(outside_file.read_bytes())
tampered_checks[outside_file.resolve().as_posix()] = digest(outside_file.read_bytes())
(rel_prefix / "checksums.json").write_text(json.dumps(tampered_checks, sort_keys=True, indent=2) + "\n", encoding="utf-8")
r_ver_esc = subprocess.run([sys.executable, "-B", str(root / "tools/verify_release.py"),
                            "--prefix", str(rel_prefix), "--report", str(OUT / "rel-esc.json")],
                           capture_output=True, text=True, encoding="utf-8")
assert r_ver_esc.returncode != 0
esc_rep = json.loads((OUT / "rel-esc.json").read_text(encoding="utf-8"))
assert any(f.startswith("path-escape:") for f in esc_rep["failures"]), esc_rep
(rel_prefix / "checksums.json").unlink()
r_ver_miss = subprocess.run([sys.executable, "-B", str(root / "tools/verify_release.py"),
                             "--prefix", str(rel_prefix), "--report", str(OUT / "rel-miss.json")],
                            capture_output=True, text=True, encoding="utf-8")
assert r_ver_miss.returncode != 0
assert "missing-checksums" in json.loads((OUT / "rel-miss.json").read_text(encoding="utf-8"))["failures"]

summary = {"status": "PASS", "tool_sha256": digest(EXE.read_bytes()), "command_count": len(RECORDS),
           "toolchain_lock_hash": LOCKHASH, "pack": str(OUT / "pack"),
           "pack_manifest_sha256": digest((OUT / "pack/manifest.json").read_bytes()),
           "commands_sha256": digest((OUT / "commands.json").read_bytes()),
           "physical_device_qualification": "INCONCLUSIVE - host fixtures only", "output": str(OUT)}
put(OUT / "summary.json", summary)
print(canonical(summary))
