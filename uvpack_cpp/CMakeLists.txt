cmake_minimum_required(VERSION 3.18)
project(uvpack VERSION 1.3.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
option(UVPACK_ENABLE_CUDA "Build the optional CUDA candidate scanner" OFF)
set(UVPACK_CUDA_ARCHITECTURES "75;80;86;89" CACHE STRING "CUDA architectures included in the optional scanner")

add_library(uvpack SHARED uvpack.cpp uvpack_cuda_bridge.cpp uvpack.h uvpack_cuda_bridge.h)
find_package(OpenMP)

if(MSVC)
    target_compile_options(uvpack PRIVATE /O2 /GL /EHsc /arch:AVX2)
    target_link_options(uvpack PRIVATE /LTCG)
    set_target_properties(uvpack PROPERTIES OUTPUT_NAME "lib_uvpack")
else()
    target_compile_options(uvpack PRIVATE -O3 -march=native -fvisibility=hidden)
    if(APPLE)
        set_target_properties(uvpack PROPERTIES
            OUTPUT_NAME "lib_uvpack" PREFIX "lib" SUFFIX ".dylib")
    else()
        set_target_properties(uvpack PROPERTIES
            OUTPUT_NAME "lib_uvpack" PREFIX "lib" SUFFIX ".so")
    endif()
    if(CMAKE_DL_LIBS)
        target_link_libraries(uvpack PRIVATE ${CMAKE_DL_LIBS})
    endif()
endif()

if(OpenMP_CXX_FOUND)
    target_link_libraries(uvpack PRIVATE OpenMP::OpenMP_CXX)
endif()

set(UVPACK_CUDA_TARGET_AVAILABLE OFF)
if(UVPACK_ENABLE_CUDA)
    include(CheckLanguage)
    check_language(CUDA)
    if(CMAKE_CUDA_COMPILER)
        enable_language(CUDA)
        find_package(CUDAToolkit QUIET)
        if(CUDAToolkit_FOUND)
            add_library(uvpack_cuda SHARED uvpack_cuda.cu)
            set_target_properties(uvpack_cuda PROPERTIES
                CUDA_STANDARD 17
                CUDA_STANDARD_REQUIRED ON
                CUDA_ARCHITECTURES "${UVPACK_CUDA_ARCHITECTURES}"
                OUTPUT_NAME "lib_uvpack_cuda"
                PREFIX ""
            )
            target_link_libraries(uvpack_cuda PRIVATE CUDA::cudart)
            set(UVPACK_CUDA_TARGET_AVAILABLE ON)
        else()
            message(WARNING "CUDA Toolkit libraries were not found; building the CPU packer only.")
        endif()
    else()
        message(WARNING "NVCC was not found; building the CPU packer only.")
    endif()
endif()

set(ADDON_LIB_DIR "${CMAKE_SOURCE_DIR}/../uvpack_lib"
    CACHE PATH "Destination for the addon native libraries")
install(TARGETS uvpack
    LIBRARY DESTINATION "${ADDON_LIB_DIR}"
    RUNTIME DESTINATION "${ADDON_LIB_DIR}")
if(UVPACK_CUDA_TARGET_AVAILABLE)
    install(TARGETS uvpack_cuda
        LIBRARY DESTINATION "${ADDON_LIB_DIR}"
        RUNTIME DESTINATION "${ADDON_LIB_DIR}")
endif()
