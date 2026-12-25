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

# 11. Round 2 blind-spot hardening regressions (P0/P1/P2):
# 11a. verify() requires manifest_hash, reflection_path+reflection_sha256, ncnn-compat execution bindings,
#      strict effective_options/target_env parity, and rejects rogue extra files & symlinks in pack.
p_no_mhash = OUT / "r2-no-mhash"
shutil.copytree(OUT / "pack", p_no_mhash)
mm = json.loads((p_no_mhash / "manifest.json").read_text(encoding="utf-8"))
mm.pop("manifest_hash")
put(p_no_mhash / "manifest.json", mm)
run("verify", "--pack", p_no_mhash, code=4)

p_no_refl = OUT / "r2-no-refl"
shutil.copytree(OUT / "pack", p_no_refl)
mm = json.loads((p_no_refl / "manifest.json").read_text(encoding="utf-8"))
mm["artifacts"][0].pop("reflection_path")
mm["artifacts"][0].pop("reflection_sha256")
mm.pop("manifest_hash")
mm["manifest_hash"] = digest(canonical(mm).encode("utf-8"))
put(p_no_refl / "manifest.json", mm)
run("verify", "--pack", p_no_refl, code=4)

p_ncnn_no_exec = OUT / "r2-ncnn-no-exec"
shutil.copytree(OUT / "ncnn-pack", p_ncnn_no_exec)
mm = json.loads((p_ncnn_no_exec / "manifest.json").read_text(encoding="utf-8"))
for k in ("effective_options", "target_facts", "target_facts_hash"):
    mm["artifacts"][0].pop(k)
mm.pop("manifest_hash")
mm["manifest_hash"] = digest(canonical(mm).encode("utf-8"))
put(p_ncnn_no_exec / "manifest.json", mm)
run("verify", "--pack", p_ncnn_no_exec, code=4)

p_ncnn_bad_eo = OUT / "r2-ncnn-bad-eo"
shutil.copytree(OUT / "ncnn-pack", p_ncnn_bad_eo)
mm = json.loads((p_ncnn_bad_eo / "manifest.json").read_text(encoding="utf-8"))
mm["artifacts"][0]["effective_options"] = {"unknown_option": 999}
mm["artifacts"][0]["effective_options_hash"] = digest(canonical(mm["artifacts"][0]["effective_options"]).encode("utf-8"))
mm.pop("manifest_hash")
mm["manifest_hash"] = digest(canonical(mm).encode("utf-8"))
put(p_ncnn_bad_eo / "manifest.json", mm)
run("verify", "--pack", p_ncnn_bad_eo, code=4)

p_ncnn_env_mis = OUT / "r2-ncnn-env-mismatch"
shutil.copytree(OUT / "ncnn-pack", p_ncnn_env_mis)
mm = json.loads((p_ncnn_env_mis / "manifest.json").read_text(encoding="utf-8"))
mm["artifacts"][0]["target_facts"]["maintenance4_enabled"] = True
mm["artifacts"][0]["target_facts_hash"] = digest(canonical(mm["artifacts"][0]["target_facts"]).encode("utf-8"))
mm.pop("manifest_hash")
mm["manifest_hash"] = digest(canonical(mm).encode("utf-8"))
put(p_ncnn_env_mis / "manifest.json", mm)
run("verify", "--pack", p_ncnn_env_mis, code=3)

p_rogue = OUT / "r2-pack-rogue"
shutil.copytree(OUT / "pack", p_rogue)
(p_rogue / "blobs/rogue.spv").write_bytes(b"ROGUE")
run("verify", "--pack", p_rogue, code=8)
run("pack", "--index", case / "index.json", "--artifacts", OUT / "artifacts", "--out-dir", p_rogue, "--reuse", code=8)

# 11b. ncnn-compat rejects non-main entry point in validate/lint-abi and duplicate OpName "parameter".
run("validate", "--spirv", OUT / "artifacts/vk12/shader.spv", "--target-env", "vulkan1.2", "--profile", case / "ncnn-profile.json", code=7)
run("lint-abi", "--spirv", OUT / "artifacts/vk12/shader.spv", "--target-env", "vulkan1.2", "--profile", case / "ncnn-profile.json", "--expect", case / "expect.json", code=7)
dup_param_src = case / "r2-dup-param.comp"
dup_param_src.write_text("#version 450\nlayout(local_size_x=1) in;\nlayout(binding=0) buffer B { float d[]; } parameter;\nlayout(push_constant) uniform parameter { int a; } p;\nvoid main(){ parameter.d[0]=float(p.a); }\n", encoding="utf-8")
q_dup_param = copy.deepcopy(ncnn)
q_dup_param["includes"] = []
q_dup_param["source"] = {"path": dup_param_src.name, "sha256": digest(dup_param_src.read_bytes())}
put(case / "r2-dup-param.json", q_dup_param)
run("compile", "--request", case / "r2-dup-param.json", "--out-dir", OUT / "r2-dup-param", code=7)

# 11c. logical_shader_id length <= 256 and no control chars/NUL; whitespace-only device_defines token; native optional field types.
for bad_id_tag, bad_id in [("too-long", "x" * 257), ("nul", "a\x00b"), ("ctrl", "a\x01b")]:
    q_bid = copy.deepcopy(request)
    q_bid["logical_shader_id"] = bad_id
    put(case / f"r2-id-{bad_id_tag}.json", q_bid)
    run("compile", "--request", case / f"r2-id-{bad_id_tag}.json", "--out-dir", OUT / f"r2-id-{bad_id_tag}", code=4)

q_ws_tok = copy.deepcopy(ncnn)
q_ws_tok["target_facts"]["device_defines"] = [{"name": "vendorID", "token": "   "}]
put(case / "r2-ws-tok.json", q_ws_tok)
run("compile", "--request", case / "r2-ws-tok.json", "--out-dir", OUT / "r2-ws-tok", code=4)

q_nat_bad_tf = copy.deepcopy(request)
q_nat_bad_tf["target_facts"] = 12345
put(case / "r2-nat-bad-tf.json", q_nat_bad_tf)
run("compile", "--request", case / "r2-nat-bad-tf.json", "--out-dir", OUT / "r2-nat-bad-tf", code=4)

# 11d. compile --reuse rejects tampered receipt, poisoned expected_abi, missing/tampered source.d, rendered.comp, render.json, and symlinks;
#      render-ncnn --reuse rejected with code 2.
run("render-ncnn", "--request", case / "ncnn.json", "--out-dir", OUT / "rendered", "--reuse", code=2)
for rfield, rval, exp_rc in [
    ("profile_id", "native-vulkan", 8),
    ("profile_version", "999", 8),
    ("numeric_profile", "tampered", 8),
    ("effective_source_hash", "1" * 64, 8),
    ("extra_key", "bad", 4),
]:
    d_rt = OUT / f"r2-reuse-rec-{rfield}"
    shutil.copytree(OUT / "artifacts/ncnn", d_rt)
    rec = json.loads((d_rt / "receipt.json").read_text(encoding="utf-8"))
    rec[rfield] = rval
    put(d_rt / "receipt.json", rec)
    run("compile", "--request", case / "ncnn.json", "--out-dir", d_rt, "--reuse", code=exp_rc)

d_reuse_ok = OUT / "r2-reuse-in-place"
run("compile", "--request", case / "ncnn.json", "--out-dir", d_reuse_ok)
assert run("compile", "--request", case / "ncnn.json", "--out-dir", d_reuse_ok, "--reuse")["reused_existing"]
(d_reuse_ok / "source.d").write_text("tampered\n", encoding="utf-8")
run("compile", "--request", case / "ncnn.json", "--out-dir", d_reuse_ok, "--reuse", code=8)

# Poisoned expected_abi under --reuse (tampered spv+refl+artifact keeping receipt) rejected with code 7.
q_exp = copy.deepcopy(request)
q_exp["expected_abi"] = abi
put(case / "r2-exp.json", q_exp)
d_exp = OUT / "r2-reuse-exp"
run("compile", "--request", case / "r2-exp.json", "--out-dir", d_exp)
shutil.copy2(OUT / "set-one/shader.spv", d_exp / "shader.spv")
shutil.copy2(OUT / "set-one/reflection.json", d_exp / "reflection.json")
ea = json.loads((d_exp / "artifact.json").read_text(encoding="utf-8"))
va = json.loads((OUT / "set-one/artifact.json").read_text(encoding="utf-8"))
for k in ("spirv_sha256", "spirv_size", "reflection_sha256", "layout_abi", "required_caps"):
    ea[k] = va[k]
put(d_exp / "artifact.json", ea)
run("compile", "--request", case / "r2-exp.json", "--out-dir", d_exp, "--reuse", code=7)

# Forged native artifact (missing execution bindings) with ncnn-compat receipt rejected by pack().
forged_dir = OUT / "r2-forged-arts/f0"
shutil.copytree(OUT / "artifacts/native", forged_dir)
frec = json.loads((forged_dir / "receipt.json").read_text(encoding="utf-8"))
frec["profile_id"] = "ncnn-compat"
frec["profile_version"] = "20261020"
put(forged_dir / "receipt.json", frec)
put(case / "r2-forged-idx.json", {"schema_version": 1, "profile_id": "ncnn-compat", "profile_version": "20261020", "artifacts": ["f0"]})
run("pack", "--index", case / "r2-forged-idx.json", "--artifacts", OUT / "r2-forged-arts", "--out-dir", OUT / "r2-forged-pack", code=4)

try:
    sym_reuse = OUT / "r2-reuse-symlink"
    os.symlink(OUT / "artifacts/ncnn", sym_reuse)
    run("compile", "--request", case / "ncnn.json", "--out-dir", sym_reuse, "--reuse", code=9)
    d_sym_spv = OUT / "r2-reuse-sym-spv"
    run("compile", "--request", case / "ncnn.json", "--out-dir", d_sym_spv)
    (d_sym_spv / "shader.spv").unlink()
    os.symlink((OUT / "artifacts/ncnn/shader.spv").resolve(), d_sym_spv / "shader.spv")
    run("compile", "--request", case / "ncnn.json", "--out-dir", d_sym_spv, "--reuse", code=4)
except OSError:
    pass

# 11e. Order-independent pack (source_closure_hash & manifest_hash identical regardless of index artifact order).
put(case / "r2-idx-ab.json", {"schema_version": 1, "profile_id": "native-vulkan", "profile_version": "1", "artifacts": ["native", "vk12"]})
put(case / "r2-idx-ba.json", {"schema_version": 1, "profile_id": "native-vulkan", "profile_version": "1", "artifacts": ["vk12", "native"]})
m_ab = run("pack", "--index", case / "r2-idx-ab.json", "--artifacts", OUT / "artifacts", "--out-dir", OUT / "r2-pack-ab")["result"]
m_ba = run("pack", "--index", case / "r2-idx-ba.json", "--artifacts", OUT / "artifacts", "--out-dir", OUT / "r2-pack-ba")["result"]
assert m_ab["source_closure_hash"] == m_ba["source_closure_hash"] and m_ab["manifest_hash"] == m_ba["manifest_hash"]

# 11f. Vulkan 1.3 local_size_x_id resolution & spec-constant deduplication; conflicting duplicate SpecId & non-UTF8 SPIR-V rejected;
#      non-UTF8 GLSL diagnostics emit strictly valid UTF-8 JSON.
lsid_src = case / "r2-lsid.comp"
lsid_src.write_text("#version 450\nlayout(local_size_x_id=0, local_size_y_id=1, local_size_z_id=2) in;\nlayout(set=0,binding=0) buffer B { float d[]; };\nvoid main(){ d[0]=1.0; }\n", encoding="utf-8")
q_lsid = copy.deepcopy(request)
q_lsid["includes"] = []
q_lsid["target_env"] = "vulkan1.3"
q_lsid["source"] = {"path": lsid_src.name, "sha256": digest(lsid_src.read_bytes())}
put(case / "r2-lsid.json", q_lsid)
lsid_art = run("compile", "--request", case / "r2-lsid.json", "--out-dir", OUT / "r2-lsid-art")["result"]
assert lsid_art["layout_abi"]["local_size"] == [1, 1, 1]
assert [s["id"] for s in lsid_art["layout_abi"]["specialization_constants"]] == [0, 1, 2]

def _spv_inst(op, *ops):
    return [((len(ops) + 1) << 16) | op, *ops]

def _spv_str(b):
    b = b + b"\x00"
    while len(b) % 4:
        b += b"\x00"
    return list(struct.unpack("<" + "I" * (len(b) // 4), b))

dup_spec_w = ([0x07230203, 0x00010000, 0, 8, 0] + _spv_inst(17, 1) + _spv_inst(14, 0, 1) +
              _spv_inst(15, 5, 3, *_spv_str(b"main")) + _spv_inst(16, 3, 17, 1, 1, 1) +
              _spv_inst(71, 5, 1, 0) + _spv_inst(71, 6, 1, 0) +
              _spv_inst(19, 1) + _spv_inst(33, 2, 1) + _spv_inst(21, 4, 32, 1) +
              _spv_inst(50, 4, 5, 1) + _spv_inst(50, 4, 6, 2) +
              _spv_inst(54, 1, 3, 0, 2) + _spv_inst(248, 7) + _spv_inst(253) + _spv_inst(56))
(OUT / "r2-dup-spec.spv").write_bytes(struct.pack("<" + "I" * len(dup_spec_w), *dup_spec_w))
run("reflect", "--spirv", OUT / "r2-dup-spec.spv", "--target-env", "vulkan1.0", "--out", OUT / "r2-dup-spec.json", code=7)

nonutf8_spv_w = ([0x07230203, 0x00010000, 0, 5, 0] + _spv_inst(17, 1) + _spv_inst(14, 0, 1) +
                 _spv_inst(15, 5, 3, *_spv_str(b"main\xff")) + _spv_inst(16, 3, 17, 1, 1, 1) +
                 _spv_inst(19, 1) + _spv_inst(33, 2, 1) +
                 _spv_inst(54, 1, 3, 0, 2) + _spv_inst(248, 4) + _spv_inst(253) + _spv_inst(56))
(OUT / "r2-nonutf8.spv").write_bytes(struct.pack("<" + "I" * len(nonutf8_spv_w), *nonutf8_spv_w))
run("reflect", "--spirv", OUT / "r2-nonutf8.spv", "--target-env", "vulkan1.0", "--out", OUT / "r2-nonutf8.json", code=7)

bad_glsl_u = case / "r2-nonutf8.comp"
bad_glsl_u.write_bytes(b"#version 450\nvoid main() { \xff; }\n")
q_bgu = copy.deepcopy(request)
q_bgu["includes"] = []
q_bgu["source"] = {"path": bad_glsl_u.name, "sha256": digest(bad_glsl_u.read_bytes())}
put(case / "r2-nonutf8.json", q_bgu)
bgu_rep = run("compile", "--request", case / "r2-nonutf8.json", "--out-dir", OUT / "r2-nonutf8-out", "--report", OUT / "r2-nonutf8-rep.json", code=5)
assert bgu_rep["exit_code"] == 5 and "\ufffd" in bgu_rep["cause_code"]
assert json.loads((OUT / "r2-nonutf8-rep.json").read_bytes().decode("utf-8"))["exit_code"] == 5

# 11g. reproduce validates baseline reflection/receipt before publishing work-dir; coverage validates fallback enum; reflect --out is immutable; package_candidate rejects symlinks.
repro_bad_base = OUT / "r2-repro-bad-base"
shutil.copytree(OUT / "artifacts/native", repro_bad_base)
(repro_bad_base / "reflection.json").write_text("tampered\n", encoding="utf-8")
run("reproduce", "--request", case / "request.json", "--baseline", repro_bad_base, "--work-dir", OUT / "r2-repro-work-1", code=11)
(repro_bad_base / "receipt.json").unlink()
run("reproduce", "--request", case / "request.json", "--baseline", repro_bad_base, "--work-dir", OUT / "r2-repro-work-2", code=9)
assert not (OUT / "r2-repro-work-2").exists()

put(case / "r2-cov-bad-fb.json", {"variants": [{"variant_key": a["variant_key"], "declared_conditions": ["synthetic-only"], "fallback": "bogus"}]})
run("coverage", "--catalog", case / "r2-cov-bad-fb.json", "--requests", case / "trace.json", "--pack", OUT / "pack", code=4)
put(case / "r2-cov-ok-fb.json", {"variants": [{"variant_key": a["variant_key"], "declared_conditions": ["synthetic-only"], "fallback": "runtime-compiler"}]})
run("coverage", "--catalog", case / "r2-cov-ok-fb.json", "--requests", case / "trace.json", "--pack", OUT / "pack", "--strict")

run("reflect", "--spirv", OUT / "artifacts/native/shader.spv", "--out", OUT / "standalone-reflection.json", code=9)

try:
    sym_pkg_prefix = OUT / "r2-sym-pkg-prefix"
    shutil.copytree(rel_prefix, sym_pkg_prefix)
    os.symlink(outside_file, sym_pkg_prefix / "share/MeguvizShaderTools/leak.txt")
    r_sym_pkg = subprocess.run([sys.executable, "-B", str(root / "tools/package_candidate.py"),
                                "--prefix", str(sym_pkg_prefix), "--out", str(OUT / "r2-sym-cand.zip")],
                               capture_output=True, text=True, encoding="utf-8")
    assert r_sym_pkg.returncode != 0 and not (OUT / "r2-sym-cand.zip").exists()
except OSError:
    pass

summary = {"status": "PASS", "tool_sha256": digest(EXE.read_bytes()), "command_count": len(RECORDS),
           "toolchain_lock_hash": LOCKHASH, "pack": str(OUT / "pack"),
           "pack_manifest_sha256": digest((OUT / "pack/manifest.json").read_bytes()),
           "commands_sha256": digest((OUT / "commands.json").read_bytes()),
           "physical_device_qualification": "INCONCLUSIVE - host fixtures only", "output": str(OUT)}
put(OUT / "summary.json", summary)
print(canonical(summary))
