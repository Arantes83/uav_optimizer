// SPDX-License-Identifier: GPL-3.0-only
// MeshForge UAV command-line frontend for the pinned AutoRemesher algorithm.

#include <AutoRemesher/AutoRemesher>
#include <AutoRemesher/Vector3>

#define TINYOBJLOADER_IMPLEMENTATION
#include <tiny_obj_loader.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <locale>
#include <string>
#include <utility>
#include <vector>

namespace {

constexpr const char* kVersion = "1.2.0";

struct Options {
    std::string input;
    std::string output;
    std::string report;
    int targetQuads = 50000;
    double edgeScaling = 1.0;
    double sharpEdgeDegrees = 90.0;
    double smoothNormalDegrees = 0.0;
    double adaptivity = 1.0;
    double anisotropy = 1.0;
};

void printHelp()
{
    std::cout
        << "AutoRemesher - Automatic quad remeshing tool\n\n"
        << "Usage: meshforge_autoremesher --input file.obj --output output.obj [options]\n\n"
        << "Options:\n"
        << "  -i, --input <file.obj>       Input Wavefront OBJ mesh\n"
        << "  -o, --output <output.obj>    Output Wavefront OBJ mesh\n"
        << "      --report <report.txt>    Write remeshing statistics\n"
        << "      --target-quads <count>   Target number of quads (default: 50000)\n"
        << "      --edge-scaling <value>   Edge scaling factor (default: 1.0)\n"
        << "      --sharp-edge <degrees>   Sharp edge threshold (default: 90.0)\n"
        << "      --smooth-normal <degrees> Smooth normal threshold (default: 0.0)\n"
        << "      --adaptivity <value>     Curvature adaptivity (default: 1.0)\n"
        << "      --anisotropy <value>     Curvature anisotropy (default: 1.0)\n"
        << "  -h, --help                   Show this help\n"
        << "  -v, --version                Show version\n";
}

bool parseInteger(const std::string& text, int& value)
{
    try {
        size_t consumed = 0;
        const int parsed = std::stoi(text, &consumed);
        if (consumed != text.size())
            return false;
        value = parsed;
        return true;
    } catch (...) {
        return false;
    }
}

bool parseNumber(const std::string& text, double& value)
{
    try {
        size_t consumed = 0;
        const double parsed = std::stod(text, &consumed);
        if (consumed != text.size() || !std::isfinite(parsed))
            return false;
        value = parsed;
        return true;
    } catch (...) {
        return false;
    }
}

bool assignOption(Options& options, const std::string& name, const std::string& value)
{
    if (name == "--input" || name == "-i") {
        options.input = value;
    } else if (name == "--output" || name == "-o") {
        options.output = value;
    } else if (name == "--report") {
        options.report = value;
    } else if (name == "--target-quads") {
        if (!parseInteger(value, options.targetQuads))
            return false;
    } else if (name == "--edge-scaling") {
        if (!parseNumber(value, options.edgeScaling))
            return false;
    } else if (name == "--sharp-edge") {
        if (!parseNumber(value, options.sharpEdgeDegrees))
            return false;
    } else if (name == "--smooth-normal") {
        if (!parseNumber(value, options.smoothNormalDegrees))
            return false;
    } else if (name == "--adaptivity") {
        if (!parseNumber(value, options.adaptivity))
            return false;
    } else if (name == "--anisotropy") {
        if (!parseNumber(value, options.anisotropy))
            return false;
    } else {
        return false;
    }
    return true;
}

int parseArguments(int argc, char** argv, Options& options)
{
    for (int index = 1; index < argc; ++index) {
        std::string name = argv[index];
        if (name == "--help" || name == "-h" || name == "-?") {
            printHelp();
            return 1;
        }
        if (name == "--version" || name == "-v") {
            std::cout << "AutoRemesher " << kVersion << std::endl;
            return 1;
        }

        std::string value;
        const size_t equals = name.find('=');
        if (equals != std::string::npos) {
            value = name.substr(equals + 1);
            name.resize(equals);
        } else {
            if (index + 1 >= argc) {
                std::cerr << "Error: missing value for " << name << std::endl;
                return -1;
            }
            value = argv[++index];
        }

        if (!assignOption(options, name, value)) {
            std::cerr << "Error: invalid option or value: " << name << " " << value << std::endl;
            return -1;
        }
    }

    if (options.input.empty()) {
        std::cerr << "Error: --input is required" << std::endl;
        return -1;
    }
    if (options.output.empty()) {
        std::cerr << "Error: --output is required when --input is specified" << std::endl;
        return -1;
    }
    if (options.targetQuads < 1) {
        std::cerr << "Error: --target-quads must be greater than zero" << std::endl;
        return -1;
    }
    return 0;
}

bool loadObj(const std::string& filename,
    std::vector<AutoRemesher::Vector3>& vertices,
    std::vector<std::vector<size_t>>& triangles)
{
    tinyobj::attrib_t attributes;
    std::vector<tinyobj::shape_t> shapes;
    std::vector<tinyobj::material_t> materials;
    std::string warning;
    std::string error;

    if (!tinyobj::LoadObj(&attributes, &shapes, &materials, &warning, &error, filename.c_str())) {
        if (!warning.empty())
            std::cerr << "Warning: " << warning;
        if (!error.empty())
            std::cerr << error;
        return false;
    }
    if (!warning.empty())
        std::cerr << "Warning: " << warning;

    if (attributes.vertices.size() % 3 != 0) {
        std::cerr << "Error: invalid vertex array in OBJ file" << std::endl;
        return false;
    }

    vertices.resize(attributes.vertices.size() / 3);
    for (size_t vertex = 0, offset = 0; vertex < vertices.size(); ++vertex) {
        vertices[vertex].setX(attributes.vertices[offset++]);
        vertices[vertex].setY(attributes.vertices[offset++]);
        vertices[vertex].setZ(attributes.vertices[offset++]);
    }

    triangles.clear();
    for (const auto& shape : shapes) {
        const auto& indices = shape.mesh.indices;
        if (indices.size() % 3 != 0) {
            std::cerr << "Error: OBJ triangulation returned a non-triangle face" << std::endl;
            return false;
        }
        for (size_t index = 0; index < indices.size(); index += 3) {
            std::vector<size_t> triangle;
            triangle.reserve(3);
            for (size_t corner = 0; corner < 3; ++corner) {
                const int vertexIndex = indices[index + corner].vertex_index;
                if (vertexIndex < 0 || static_cast<size_t>(vertexIndex) >= vertices.size()) {
                    std::cerr << "Error: OBJ face contains an invalid vertex index" << std::endl;
                    return false;
                }
                triangle.push_back(static_cast<size_t>(vertexIndex));
            }
            triangles.push_back(std::move(triangle));
        }
    }

    if (vertices.empty() || triangles.empty()) {
        std::cerr << "Error: input OBJ has no triangle mesh" << std::endl;
        return false;
    }
    return true;
}

void reportProgress(void*, float progress, const char* status)
{
    const int percent = static_cast<int>(std::max(0.0f, std::min(1.0f, progress)) * 100.0f);
    if (status != nullptr && status[0] != '\0')
        std::cout << percent << "% done. " << status << std::endl;
    else
        std::cout << percent << "% done." << std::endl;
    std::cout.flush();
}

bool saveObj(const std::string& filename,
    const std::vector<AutoRemesher::Vector3>& vertices,
    const std::vector<std::vector<size_t>>& faces)
{
    std::ofstream file(filename, std::ios::out | std::ios::binary);
    if (!file)
        return false;
    file.imbue(std::locale::classic());
    file << "# AutoRemesher " << kVersion << "\n"
         << "# https://autoremesher.dust3d.org/\n";
    for (const auto& vertex : vertices)
        file << "v " << vertex.x() << " " << vertex.y() << " " << vertex.z() << "\n";
    for (const auto& face : faces) {
        file << "f";
        for (const size_t index : face)
            file << " " << (index + 1);
        file << "\n";
    }
    return static_cast<bool>(file);
}

bool saveReport(const std::string& filename, const Options& options,
    size_t quadCount, size_t nonQuadCount, size_t vertexCount, double elapsedSeconds)
{
    if (filename.empty())
        return true;
    std::ofstream file(filename, std::ios::out | std::ios::binary);
    if (!file)
        return false;
    file.imbue(std::locale::classic());
    file << "AutoRemesher Report\n"
         << "===================\n\n"
         << "Input file: " << options.input << "\n"
         << "Output file: " << options.output << "\n"
         << "Target quads: " << options.targetQuads << "\n"
         << "Edge scaling: " << options.edgeScaling << "\n"
         << "Sharp edge degrees: " << options.sharpEdgeDegrees << "\n"
         << "Smooth normal degrees: " << options.smoothNormalDegrees << "\n"
         << "Adaptivity: " << options.adaptivity << "\n"
         << "Anisotropy: " << options.anisotropy << "\n\n"
         << "Results:\n"
         << "  Quads: " << quadCount << "\n"
         << "  Non-quads: " << nonQuadCount << "\n"
         << "  Vertices: " << vertexCount << "\n"
         << "  Total time: " << elapsedSeconds << " seconds\n";
    return static_cast<bool>(file);
}

} // namespace

int main(int argc, char** argv)
{
    std::cout.imbue(std::locale::classic());
    std::cerr.imbue(std::locale::classic());

    Options options;
    const int parseStatus = parseArguments(argc, argv, options);
    if (parseStatus != 0)
        return parseStatus > 0 ? 0 : 1;

    const auto start = std::chrono::steady_clock::now();
    std::vector<AutoRemesher::Vector3> inputVertices;
    std::vector<std::vector<size_t>> inputTriangles;
    if (!loadObj(options.input, inputVertices, inputTriangles)) {
        std::cerr << "Error: Failed to load " << options.input << std::endl;
        return 1;
    }

    AutoRemesher::AutoRemesher remesher(inputVertices, inputTriangles);
    if (options.edgeScaling > 0.0)
        remesher.setScaling(options.edgeScaling);
    remesher.setTargetTriangleCount(static_cast<size_t>(options.targetQuads) * 2);
    remesher.setModelType(AutoRemesher::ModelType::Organic);
    remesher.setGradientAdaptivity(options.adaptivity);
    remesher.setAnisotropy(options.anisotropy);
    remesher.setSharpEdgeDegrees(options.sharpEdgeDegrees);
    remesher.setSmoothNormalDegrees(options.smoothNormalDegrees);
    remesher.setProgressHandler(reportProgress);

    if (!remesher.remesh()) {
        std::cerr << "Error: AutoRemesher failed to generate a mesh" << std::endl;
        return 1;
    }

    const auto& outputVertices = remesher.remeshedVertices();
    const auto& outputFaces = remesher.remeshedQuads();
    if (outputVertices.empty() || outputFaces.empty()) {
        std::cerr << "Error: AutoRemesher returned an empty mesh" << std::endl;
        return 1;
    }
    if (!saveObj(options.output, outputVertices, outputFaces)) {
        std::cerr << "Error: Could not write output file " << options.output << std::endl;
        return 1;
    }

    size_t quadCount = 0;
    size_t nonQuadCount = 0;
    for (const auto& face : outputFaces) {
        if (face.size() == 4)
            ++quadCount;
        else
            ++nonQuadCount;
    }
    const double elapsedSeconds = std::chrono::duration<double>(
        std::chrono::steady_clock::now() - start).count();

    if (!saveReport(options.report, options, quadCount, nonQuadCount,
            outputVertices.size(), elapsedSeconds)) {
        std::cerr << "Error: Could not write report file " << options.report << std::endl;
        return 1;
    }

    std::cout << "=== AutoRemesher Report ===\n"
              << "Input: " << options.input << "\n"
              << "Output: " << options.output << "\n"
              << "Quads: " << quadCount << "\n"
              << "Non-quads: " << nonQuadCount << "\n"
              << "Vertices: " << outputVertices.size() << "\n"
              << "Time: " << elapsedSeconds << " seconds\n"
              << "===========================\n";
    return 0;
}
