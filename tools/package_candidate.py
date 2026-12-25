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
import os
import pathlib
import platform
import stat
import subprocess
import zipfile

def host_id():
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    arch = "x86_64" if machine in ("x86_64", "amd64") else "arm64" if machine in ("arm64", "aarch64") else machine
    if sys_name == "windows":
        return f"windows-{arch}"
    if sys_name == "darwin":
        return f"macos-{arch}"
    return f"{sys_name}-{arch}"

p=argparse.ArgumentParser()
p.add_argument("--prefix",type=pathlib.Path,required=True)
p.add_argument("--out",type=pathlib.Path,required=True)
args=p.parse_args()
prefix=args.prefix.resolve()
if args.out.is_symlink():
    raise SystemExit('immutable archive exists')
out_path=args.out.resolve()
if out_path==prefix or out_path.is_relative_to(prefix):
    raise SystemExit('--out must be outside --prefix')
if out_path.exists():
    raise SystemExit('immutable archive exists')
is_win=platform.system().lower()=='windows'
exe=prefix/('bin/mgst.exe' if is_win else 'bin/mgst')
if not exe.is_file():
    raise SystemExit(f'mgst executable not found under {prefix / "bin"}')
version=json.loads(subprocess.check_output([str(exe),'--version-json'],text=True,encoding='utf-8'))['result']
share=prefix/'share/MeguvizShaderTools'
share.mkdir(parents=True,exist_ok=True)
receipt={'schema_version':1,'host':host_id(),'executable_sha256':hashlib.sha256(exe.read_bytes()).hexdigest(),'effective_toolchain_lock':version['dependencies'],'toolchain_lock_hash':version['toolchain_lock_hash'],'qualified_scope':'host static compile/validate/reflect/package only','gpu_qualified':False,'no_runtime_compiler_qualified':False}
(share/'build-receipt.json').write_text(json.dumps(receipt,sort_keys=True,indent=2)+'\n',encoding='utf-8',newline='\n')
sbom={'spdxVersion':'SPDX-2.3','dataLicense':'CC0-1.0','SPDXID':'SPDXRef-DOCUMENT','name':'MeguvizShaderTools-host-candidate','documentNamespace':'urn:meguviz:mgst:'+receipt['executable_sha256'],'creationInfo':{'creators':['Tool: mgst-package-0.1'],'created':'2026-10-28T00:00:00Z'},'packages':[]}
for name,pin in version['dependencies']['libraries'].items():
 sbom['packages'].append({'name':name,'SPDXID':'SPDXRef-'+name.replace('_','-'),'versionInfo':pin,'downloadLocation':{'glslang':'https://github.com/nihui/glslang','ncnn':'https://github.com/Tencent/ncnn','spirv_tools':'https://github.com/KhronosGroup/SPIRV-Tools','spirv_headers':'https://github.com/KhronosGroup/SPIRV-Headers','spirv_reflect':'https://github.com/KhronosGroup/SPIRV-Reflect'}[name],'filesAnalyzed':False})
(share/'sbom.spdx.json').write_text(json.dumps(sbom,sort_keys=True,indent=2)+'\n',encoding='utf-8',newline='\n')
for entry in sorted(prefix.rglob('*')):
 if entry.is_symlink():
  raise SystemExit(f'forbidden symlink inside --prefix: {entry.relative_to(prefix).as_posix()}')
checks={x.relative_to(prefix).as_posix():hashlib.sha256(x.read_bytes()).hexdigest() for x in sorted(prefix.rglob('*')) if x.is_file() and not x.is_symlink() and x.relative_to(prefix).as_posix()!='checksums.json'}
(prefix/'checksums.json').write_text(json.dumps(checks,sort_keys=True,indent=2)+'\n',encoding='utf-8',newline='\n')
out_path.parent.mkdir(parents=True,exist_ok=True)
if args.out.is_symlink() or out_path.exists():raise SystemExit('immutable archive exists')
tmp_out=out_path.with_name(f'{out_path.name}.tmp-{os.getpid()}')
try:
 with zipfile.ZipFile(tmp_out,'x',zipfile.ZIP_DEFLATED,compresslevel=9) as z:
  for file in sorted(prefix.rglob('*')):
   if file.is_symlink():
    raise SystemExit(f'forbidden symlink inside --prefix: {file.relative_to(prefix).as_posix()}')
   if file.is_file():
    mode = 0o755 if file == exe or (not is_win and (file.stat().st_mode & 0o111)) else 0o644
    info=zipfile.ZipInfo(file.relative_to(prefix).as_posix(),date_time=(1980,1,2,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;info.external_attr=(stat.S_IFREG|mode)<<16
    z.writestr(info,file.read_bytes())
 if args.out.is_symlink() or out_path.exists():raise SystemExit('immutable archive exists')
 os.replace(tmp_out,out_path)
except BaseException:
 tmp_out.unlink(missing_ok=True)
 raise
print(json.dumps({'archive':str(args.out),'bytes':out_path.stat().st_size,'sha256':hashlib.sha256(out_path.read_bytes()).hexdigest(),'toolchain_lock_hash':version['toolchain_lock_hash']}))
