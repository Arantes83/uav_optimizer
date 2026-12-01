# UV packing backends

MeshForge keeps the native CPU packer as the base implementation. CUDA is an optional helper for candidate-position checks in the Pixel Perfect method. It does not run Blender Python or control the packing heuristic.

## Backend behavior

- CPU works without CUDA Toolkit, an NVIDIA device, or a CUDA runtime.
- CUDA is built as a separate companion DLL. The CPU DLL loads it from the same folder at runtime.
- If the companion DLL, CUDA runtime, compatible device, or kernel call is unavailable, the native packer falls back to CPU.
- CUDA currently checks raster candidate positions for Pixel Perfect only. MaxRects, Skyline, and Horizon remain CPU paths.
- Auto requests CUDA only when the island count and mask resolution meet their configured thresholds. The native kernel also skips small candidate searches.
- A CUDA request below those thresholds or on an unsupported method uses CPU and reports that choice.

The GPU checks candidate positions in a bounded lower section of the atlas. The CPU continues the search if that section has no fit. Island ordering, rotation selection, scoring, and UV application stay in the CPU and Blender layers.

## Build

The regular build creates the CPU library. It initializes the x64 MSVC environment through `vswhere.exe` and uses CMake:

```bat
build_uvpack.bat
```

To request the optional CUDA companion, set `UVPACK_ENABLE_CUDA=ON` before running the script. CMake checks for NVCC and the CUDA Toolkit. If they are not available at configure time, it builds the CPU library only.

CUDA 12.4 lists MSVC 193x as supported. MSVC 19.50 is outside that range. The script has an opt-in escape hatch: set `UVPACK_CUDA_ALLOW_UNSUPPORTED_COMPILER=ON` to pass NVCC's `--allow-unsupported-compiler` flag. NVIDIA warns that an unsupported host compiler can cause compile failures or incorrect runtime behavior. A successful build alone does not validate the CUDA backend. See the [CUDA 12.4 Windows installation guide](https://docs.nvidia.com/cuda/archive/12.4.0/cuda-installation-guide-microsoft-windows/) and [NVCC compiler options](https://docs.nvidia.com/cuda/archive/12.4.0/cuda-compiler-driver-nvcc/index.html).

The CUDA companion links the CUDA runtime dynamically. The add-on does not bundle a CUDA runtime DLL. If the runtime is unavailable on another system, the companion fails to load and the CPU backend remains usable.

## Presets and limits

Fast, Balanced, and High Quality set starting values for iterations, search time, rotation step, and pixel-mask resolution. They do not guarantee a better layout. Users can change the values after selecting a preset.

The CUDA path is experimental. No controlled CPU/GPU benchmark was run for this revision. Do not claim a speed increase until equal inputs, margins, rotations, and optimizer settings have been measured across several warm runs. Keep CPU as the fallback for small workloads and machines without a compatible GPU.

The optional GPU code uses NVIDIA CUDA. The standard package remains usable without it. Confirm CUDA and third-party redistribution terms before shipping the companion DLL or runtime to users.
