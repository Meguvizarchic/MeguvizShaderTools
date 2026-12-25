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
import shutil
import subprocess
import sys
import time

def host_id():
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    arch = "x86_64" if machine in ("x86_64", "amd64") else "arm64" if machine in ("arm64", "aarch64") else machine
    if sys_name == "windows":
        return f"windows-{arch}"
    if sys_name == "darwin":
        return f"macos-{arch}"
    return f"{sys_name}-{arch}"

root=pathlib.Path(__file__).resolve().parents[1]
sys_name=platform.system().lower()
is_win=sys_name=='windows'
default_build=root/('build/host-windows-release' if is_win else 'build/host-macos-release' if sys_name=='darwin' else 'build/host-linux-release')
p=argparse.ArgumentParser()
p.add_argument('--cmake',default=shutil.which('cmake') or 'cmake')
p.add_argument('--ninja',default=shutil.which('ninja') or 'ninja')
p.add_argument('--dumpbin',default=shutil.which('dumpbin') if is_win else '')
p.add_argument('--build-dir',type=pathlib.Path,default=default_build)
p.add_argument('--generation',default='rc1')
args=p.parse_args()
host=host_id()
prefix=root/'out/install'/(host+'-'+args.generation)
if prefix.exists():raise SystemExit('immutable install generation already exists')
if not shutil.which(args.ninja) and not pathlib.Path(args.ninja).is_file():raise SystemExit('ninja executable not found; pass --ninja')
evidence=root/'verification/installation'/('run-'+str(time.time_ns()))
evidence.mkdir(parents=True)
records=[]
def run(argv):
 r=subprocess.run(list(map(str,argv)),capture_output=True,text=True,encoding='utf-8',errors='replace')
 records.append({'argv':list(map(str,argv)),'exit_code':r.returncode,'stdout':r.stdout,'stderr':r.stderr})
 (evidence/'commands.json').write_text(json.dumps(records,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
 if r.returncode:raise SystemExit(json.dumps(records[-1],ensure_ascii=False))
 return r.stdout
run([args.cmake,'--install',args.build_dir,'--prefix',prefix])
consumer=evidence/'独立 consumer build'
run([args.cmake,'-S',prefix/'share/MeguvizShaderTools/examples/external_consumer','-B',consumer,'-G','Ninja','-DCMAKE_MAKE_PROGRAM='+args.ninja,'-DCMAKE_PREFIX_PATH='+str(prefix)])
run([args.cmake,'--build',consumer,'--target','verify'])
repeat=run([args.cmake,'--build',consumer,'--target','verify'])
if 'Generating identity-pack' in repeat:raise SystemExit('unchanged consumer unexpectedly rebuilt immutable output')
exe=prefix/('bin/mgst.exe' if is_win else 'bin/mgst')
dep_lines=[]
if is_win:
 if not args.dumpbin:raise SystemExit('--dumpbin is required on Windows')
 dependencies=run([args.dumpbin,'/DEPENDENTS',exe])
 dep_lines=[line.strip() for line in dependencies.splitlines() if line.strip().lower().endswith('.dll')]
elif platform.system().lower()=='darwin':
 dependencies=run(['otool','-L',exe])
 dep_lines=[line.strip().split()[0] for line in dependencies.splitlines()[1:] if line.strip()]
else:
 inspector=shutil.which('readelf') or shutil.which('llvm-readelf') or shutil.which('ldd')
 if not inspector:raise SystemExit('readelf/llvm-readelf/ldd not found')
 if 'readelf' in pathlib.Path(inspector).name:
  dependencies=run([inspector,'-d',exe])
  dep_lines=[line for line in dependencies.splitlines() if '(NEEDED)' in line]
 else:
  dependencies=run([inspector,exe])
  dep_lines=[line.strip().split()[0] for line in dependencies.splitlines() if line.strip()]
if any('vulkan' in line.lower() for line in dep_lines):raise SystemExit('unexpected Vulkan runtime import')
(evidence/'dependents.txt').write_text(dependencies,encoding='utf-8')
archive=root/'out'/('MeguvizShaderTools-0.1.0-'+args.generation+'-'+host+'.zip')
run([sys.executable,root/'tools/package_candidate.py','--prefix',prefix,'--out',archive])
run([sys.executable,root/'tools/verify_release.py','--prefix',prefix,'--report',evidence/'release-check.json'])
pack_dir=pathlib.Path((consumer/'current-pack.txt').read_text(encoding='utf-8').strip())
summary={'status':'PASS','host':host,'prefix':str(prefix),'archive':str(archive),'archive_bytes':archive.stat().st_size,'archive_sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'executable_sha256':hashlib.sha256(exe.read_bytes()).hexdigest(),'consumer_manifest_sha256':hashlib.sha256((pack_dir/'manifest.json').read_bytes()).hexdigest(),'commands_sha256':hashlib.sha256((evidence/'commands.json').read_bytes()).hexdigest(),'output':str(evidence),'device_qualification':'INCONCLUSIVE'}
(evidence/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps(summary,ensure_ascii=False))
