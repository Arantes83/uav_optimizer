#include "uvpack_cuda_bridge.h"

#include <string>

#ifdef _WIN32
#  define WIN32_LEAN_AND_MEAN
#  include <windows.h>
#else
#  include <dlfcn.h>
#  include <limits.h>
#  include <stdlib.h>
#endif

using AvailableFn = int (*)();
using FindPositionFn = int (*)(
    const std::uint8_t*, const std::uint8_t*, int, int, int, int, int*, int*
);

struct CudaBackend {
#ifdef _WIN32
    HMODULE module = nullptr;
#else
    void* module = nullptr;
#endif
    AvailableFn available = nullptr;
    FindPositionFn find_position = nullptr;
};

static CudaBackend& cuda_backend() {
    static CudaBackend backend = []() {
        CudaBackend result;
#ifdef _WIN32
        HMODULE current_module = nullptr;
        if (!GetModuleHandleExW(
                GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                    GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                reinterpret_cast<LPCWSTR>(&cuda_backend),
                &current_module)) {
            return result;
        }
        std::wstring module_path(32768, L'\0');
        const DWORD length = GetModuleFileNameW(
            current_module, module_path.data(), static_cast<DWORD>(module_path.size())
        );
        if (length == 0 || length >= module_path.size()) {
            return result;
        }
        module_path.resize(length);
        const auto separator = module_path.find_last_of(L"\\/");
        if (separator == std::wstring::npos) {
            return result;
        }
        module_path.resize(separator + 1);
        module_path += L"lib_uvpack_cuda.dll";
        result.module = LoadLibraryW(module_path.c_str());
        if (result.module) {
            result.available = reinterpret_cast<AvailableFn>(
                GetProcAddress(result.module, "uvpack_cuda_backend_available")
            );
            result.find_position = reinterpret_cast<FindPositionFn>(
                GetProcAddress(result.module, "uvpack_cuda_find_position")
            );
        }
#else
        Dl_info info{};
        if (dladdr(reinterpret_cast<void*>(&cuda_backend), &info) == 0 || !info.dli_fname) {
            return result;
        }
        char* resolved = realpath(info.dli_fname, nullptr);
        std::string library_path = resolved ? resolved : info.dli_fname;
        free(resolved);
        const auto separator = library_path.find_last_of('/');
        if (separator == std::string::npos) {
            return result;
        }
#  ifdef __APPLE__
        library_path.resize(separator + 1);
        library_path += "lib_uvpack_cuda.dylib";
#  else
        library_path.resize(separator + 1);
        library_path += "lib_uvpack_cuda.so";
#  endif
        result.module = dlopen(library_path.c_str(), RTLD_NOW | RTLD_LOCAL);
        if (result.module) {
            result.available = reinterpret_cast<AvailableFn>(
                dlsym(result.module, "uvpack_cuda_backend_available")
            );
            result.find_position = reinterpret_cast<FindPositionFn>(
                dlsym(result.module, "uvpack_cuda_find_position")
            );
        }
#endif
        if (!result.available || !result.find_position) {
#ifdef _WIN32
            if (result.module) {
                FreeLibrary(result.module);
            }
#else
            if (result.module) {
                dlclose(result.module);
            }
#endif
            result.module = nullptr;
            result.available = nullptr;
            result.find_position = nullptr;
        }
        return result;
    }();
    return backend;
}

int uvpack_cuda_backend_available() {
    CudaBackend& backend = cuda_backend();
    if (!backend.available || !backend.find_position) {
        return 0;
    }
    try {
        return backend.available() ? 1 : 0;
    } catch (...) {
        return 0;
    }
}

int uvpack_cuda_try_find_position(
    const std::uint8_t* atlas,
    const std::uint8_t* mask,
    int resolution,
    int mask_width,
    int mask_height,
    int y_limit,
    int* out_x,
    int* out_y
) {
    CudaBackend& backend = cuda_backend();
    if (!backend.available || !backend.find_position || !backend.available()) {
        return -1;
    }
    try {
        return backend.find_position(
            atlas, mask, resolution, mask_width, mask_height, y_limit, out_x, out_y
        );
    } catch (...) {
        return -1;
    }
}
