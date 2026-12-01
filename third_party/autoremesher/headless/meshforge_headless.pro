TEMPLATE = app
TARGET = meshforge_autoremesher
CONFIG += console release c++14 object_parallel_to_source
CONFIG -= app_bundle
QT =

TBB_BUILD_DIR = thirdparty/tbb/build2

DESTDIR = headless-release
OBJECTS_DIR = headless-obj

INCLUDEPATH += \
    include \
    src \
    thirdparty/eigen \
    thirdparty/isotropicremesher \
    thirdparty/meshoptimizer/src \
    thirdparty/tbb/include

SOURCES += \
    meshforge_headless.cpp \
    src/AutoRemesher/autoremesher.cpp \
    src/AutoRemesher/isotropicremesher.cpp \
    thirdparty/isotropicremesher/isotropicremesher.cpp \
    thirdparty/isotropicremesher/isotropichalfedgemesh.cpp \
    thirdparty/isotropicremesher/axisalignedboundingboxtree.cpp \
    thirdparty/meshoptimizer/src/simplifier.cpp \
    thirdparty/meshoptimizer/src/indexgenerator.cpp \
    src/AutoRemesher/parameterizer.cpp \
    src/AutoRemesher/surfacemesh.cpp \
    src/AutoRemesher/singularitysimplifier.cpp \
    src/AutoRemesher/constrainedleastsquares.cpp \
    src/AutoRemesher/mixedintegerleastsquares.cpp \
    src/AutoRemesher/framefield.cpp \
    src/AutoRemesher/quadparameterizer.cpp \
    src/AutoRemesher/quadextractor.cpp \
    src/AutoRemesher/positionkey.cpp \
    src/AutoRemesher/meshseparator.cpp

win32-msvc* {
    DEFINES += _USE_MATH_DEFINES NOMINMAX
    QMAKE_CXXFLAGS_RELEASE += /O2 /GL /fp:fast /bigobj
    QMAKE_LFLAGS_RELEASE += /LTCG /OPT:REF /INCREMENTAL:NO /SUBSYSTEM:CONSOLE
    LIBS += -L$$TBB_BUILD_DIR/Release -ltbb
}
