#include <cuda_runtime.h>

#include <cstdint>
#include <limits>

#ifdef _WIN32
#  define UVPACK_CUDA_API extern "C" __declspec(dllexport)
#else
#  define UVPACK_CUDA_API extern "C" __attribute__((visibility("default")))
#endif

__global__ static void scan_positions_kernel(
    const std::uint8_t* atlas,
    const std::uint8_t* mask,
    int resolution,
    int mask_width,
    int mask_height,
    int x_count,
    int y_count,
    unsigned int* first_valid
) {
    const unsigned int candidate = blockIdx.x * blockDim.x + threadIdx.x;
    const unsigned int candidate_count = static_cast<unsigned int>(x_count * y_count);
    if (candidate >= candidate_count) {
        return;
    }

    const int x = static_cast<int>(candidate % static_cast<unsigned int>(x_count));
    const int y = static_cast<int>(candidate / static_cast<unsigned int>(x_count));
    bool fits = true;
    for (int row = 0; row < mask_height && fits; ++row) {
        const int mask_row = row * resolution;
        const int atlas_row = (y + row) * resolution + x;
        for (int col = 0; col < mask_width; ++col) {
            if (mask[mask_row + col] != 0 && atlas[atlas_row + col] != 0) {
                fits = false;
                break;
            }
        }
    }
    if (fits) {
        atomicMin(first_valid, candidate);
    }
}

struct DeviceCache {
    std::uint8_t* atlas = nullptr;
    std::uint8_t* mask = nullptr;
    unsigned int* first_valid = nullptr;
    std::size_t atlas_capacity = 0;
    std::size_t mask_capacity = 0;

    ~DeviceCache() {
        if (atlas) cudaFree(atlas);
        if (mask) cudaFree(mask);
        if (first_valid) cudaFree(first_valid);
    }

    bool ensure(std::size_t bytes, std::uint8_t** buffer, std::size_t* capacity) {
        if (*capacity >= bytes) {
            return true;
        }
        if (*buffer) {
            cudaFree(*buffer);
            *buffer = nullptr;
            *capacity = 0;
        }
        if (cudaMalloc(reinterpret_cast<void**>(buffer), bytes) != cudaSuccess) {
            return false;
        }
        *capacity = bytes;
        return true;
    }

    bool ensure_result() {
        if (first_valid) {
            return true;
        }
        return cudaMalloc(reinterpret_cast<void**>(&first_valid), sizeof(unsigned int)) == cudaSuccess;
    }
};

static thread_local DeviceCache device_cache;

UVPACK_CUDA_API int uvpack_cuda_backend_available() {
    int device_count = 0;
    const cudaError_t result = cudaGetDeviceCount(&device_count);
    if (result != cudaSuccess) {
        cudaGetLastError();
        return 0;
    }
    return device_count > 0 ? 1 : 0;
}

UVPACK_CUDA_API int uvpack_cuda_find_position(
    const std::uint8_t* atlas,
    const std::uint8_t* mask,
    int resolution,
    int mask_width,
    int mask_height,
    int y_limit,
    int* out_x,
    int* out_y
) {
    if (!atlas || !mask || !out_x || !out_y || resolution <= 0 ||
        mask_width <= 0 || mask_height <= 0 || mask_width > resolution ||
        mask_height > resolution) {
        return -1;
    }
    if (!uvpack_cuda_backend_available()) {
        return -1;
    }

    const int x_count = resolution - mask_width + 1;
    const int max_y = resolution - mask_height;
    const int y_count = (y_limit < 0 ? 0 : (y_limit > max_y ? max_y : y_limit)) + 1;
    if (x_count <= 0 || y_count <= 0) {
        return 0;
    }

    const std::size_t atlas_bytes = static_cast<std::size_t>(resolution) * resolution;
    const std::size_t mask_bytes = atlas_bytes;
    if (!device_cache.ensure(atlas_bytes, &device_cache.atlas, &device_cache.atlas_capacity) ||
        !device_cache.ensure(mask_bytes, &device_cache.mask, &device_cache.mask_capacity) ||
        !device_cache.ensure_result()) {
        cudaGetLastError();
        return -1;
    }
    if (cudaMemcpy(device_cache.atlas, atlas, atlas_bytes, cudaMemcpyHostToDevice) != cudaSuccess ||
        cudaMemcpy(device_cache.mask, mask, mask_bytes, cudaMemcpyHostToDevice) != cudaSuccess ||
        cudaMemset(device_cache.first_valid, 0xff, sizeof(unsigned int)) != cudaSuccess) {
        cudaGetLastError();
        return -1;
    }

    const unsigned int candidate_count = static_cast<unsigned int>(x_count * y_count);
    constexpr int threads_per_block = 128;
    const int block_count = static_cast<int>((candidate_count + threads_per_block - 1) / threads_per_block);
    scan_positions_kernel<<<block_count, threads_per_block>>>(
        device_cache.atlas,
        device_cache.mask,
        resolution,
        mask_width,
        mask_height,
        x_count,
        y_count,
        device_cache.first_valid
    );
    if (cudaGetLastError() != cudaSuccess) {
        cudaGetLastError();
        return -1;
    }

    unsigned int first_valid = std::numeric_limits<unsigned int>::max();
    if (cudaMemcpy(&first_valid, device_cache.first_valid, sizeof(unsigned int), cudaMemcpyDeviceToHost) != cudaSuccess) {
        cudaGetLastError();
        return -1;
    }
    if (first_valid == std::numeric_limits<unsigned int>::max()) {
        return 0;
    }
    *out_x = static_cast<int>(first_valid % static_cast<unsigned int>(x_count));
    *out_y = static_cast<int>(first_valid / static_cast<unsigned int>(x_count));
    return 1;
}
