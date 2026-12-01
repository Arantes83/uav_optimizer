#pragma once

#include <cstdint>

int uvpack_cuda_backend_available();
int uvpack_cuda_try_find_position(
    const std::uint8_t* atlas,
    const std::uint8_t* mask,
    int resolution,
    int mask_width,
    int mask_height,
    int y_limit,
    int* out_x,
    int* out_y
);
