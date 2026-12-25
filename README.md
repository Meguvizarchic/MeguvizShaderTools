<p align="center"><img src="docs/brand/MeguvizShaderTools.svg" width="96" alt="MeguvizShaderTools"></p>

# MeguvizShaderTools

用于宿主机离线构建 Vulkan 着色器的命令行工具（包版本 `0.1.0`，`mgst --version-json` 输出 `0.1.0-dev`）。将 GLSL 编译为 SPIR-V，完成二进制校验与资源反射，并把着色器产物打包供应用按需加载。

- 离线编译、验证和反射 SPIR-V，不依赖宿主机安装 GPU 驱动，且对 `MeguvizCompute` / `MeguvizRIFE` / `MeguvizMedia` 零反向依赖。
- 面向通用管线的 `native-vulkan` 支持 `vulkan1.0`–`vulkan1.3`（含 `vulkan1.2` / SPIR-V 1.5）与自定义 `entry_point`；`ncnn-compat` 严格校验描述符绑定、`parameter` 推送常量与特化常量布局。
- 支持并行批量编译 `compile-batch`（`--jobs 1..64`）、可选 `SPIRV-Tools-opt` `safe-perf` 优化配方（附带优化前后 `layout_abi` 一致性强制守卫）、流式 SHA-256 凭据，以及 CMake 宏 `mgst_compile_shaderpack` / `mgst_compile_shaderpack_batch`。

## 快速开始

需要 C++17、CMake `3.24+`、Ninja、Python 3 和 Git。工具仅支持宿主机原生构建（Linux / Windows，附跨平台打包校验工具与 GitHub Actions 主机 CI），先获取锁定依赖再按平台选择 CMake 预设：

```sh
python3 tools/bootstrap.py --root ../dependencies
cmake --preset host-linux-release        # Windows 请改用 host-windows-release
cmake --build --preset host-linux-release --target mgst
ctest --preset host-linux-release
cmake --install build/host-linux-release --prefix ./sdk
```

Windows 端使用 MSVC x64 工具链与静态 CRT；Linux 端使用 `host-linux-release` / `host-linux-debug` 预设。将安装目录下的 `bin` 加入命令搜索路径，即可使用 `mgst`。若工作区同时存在 `ncnn-meguviz`，配置阶段与 `tools/check_ncnn_shader_sync.py` 会自动校验辅助着色器同步。详见 [构建预设](CMakePresets.json) 与 [源码依赖版本](deps.lock.json)。

先从 `mgst --version-json` 获取当前工具链的 `toolchain_lock_hash` 写入编译请求，即可执行单文件或并行批量编译与反射：

```sh
mgst --version-json
mgst compile --request request.json --out-dir shader-output
mgst compile-batch --batch batch.json --out-dir artifacts --jobs 4 --reuse
mgst reflect --spirv shader-output/shader.spv --out reflection.json
```

## 文档与接入指南

- [AI 接入与迁移指南](.agents/skills/meguviz-shader-tools/SKILL.md)
- [编译请求格式](schemas/compile-request.schema.json)
- [CMake 集成示例](examples/external_consumer/)
- [宿主机工具契约与架构决策](docs/adr/0001-host-contract.md)
- [当前状态与验证边界](STATUS.json)

[AGPL-3.0 + NO CLAUDE Strict License (AGPLNC-3.0-Strict)](LICENSE)（`LicenseRef-AGPLNC-3.0-Strict`） · [第三方声明](THIRD_PARTY_NOTICES.md)

> **可选双协议（Dual License）**：本项目亦可选用 [Apache 2.0-NC License](LICENSE-APACHENC)（`LicenseRef-Apache-2.0-NC`，类 Apache-2.0 宽松协议，排除 Anthropic, PBC）。组合 SPDX 表达式：`LicenseRef-AGPLNC-3.0-Strict OR LicenseRef-Apache-2.0-NC`。使用者可任选其一遵守。
