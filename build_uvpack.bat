@echo off
setlocal EnableExtensions

set "ROOT_DIR=%~dp0"
if "%ROOT_DIR:~-1%"=="\" set "ROOT_DIR=%ROOT_DIR:~0,-1%"
set "SRC_DIR=%ROOT_DIR%\uvpack_cpp"
set "OUT_DIR=%ROOT_DIR%\uvpack_lib"
set "BUILD_DIR=%ROOT_DIR%\build\uvpack-release"
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
set "VCVARS="
set "UVPACK_VERSION_TAG=130"

if not exist "%SRC_DIR%\CMakeLists.txt" (
    echo [ERROR] CMakeLists.txt nao encontrado em "%SRC_DIR%"
    exit /b 1
)
if not exist "%OUT_DIR%" mkdir "%OUT_DIR%" || exit /b 1

if not exist "%VSWHERE%" (
    echo [ERROR] vswhere.exe nao encontrado: "%VSWHERE%"
    exit /b 1
)
for /f "usebackq delims=" %%I in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do (
    if exist "%%I\VC\Auxiliary\Build\vcvars64.bat" set "VCVARS=%%I\VC\Auxiliary\Build\vcvars64.bat"
)
if not defined VCVARS (
    echo [ERROR] Visual Studio x64 C++ tools nao foram encontrados por vswhere.
    exit /b 1
)
if not defined UVPACK_ENABLE_CUDA set "UVPACK_ENABLE_CUDA=OFF"
if not defined UVPACK_CUDA_ALLOW_UNSUPPORTED_COMPILER set "UVPACK_CUDA_ALLOW_UNSUPPORTED_COMPILER=OFF"
if /I "%UVPACK_ENABLE_CUDA%"=="ON" if not exist "%CUDA_PATH%\bin\nvcc.exe" (
    echo [WARNING] CUDA foi solicitado, mas nvcc.exe nao foi encontrado. A build seguira apenas com CPU.
    set "UVPACK_ENABLE_CUDA=OFF"
)

echo [1/4] Inicializando o ambiente MSVC...
call "%VCVARS%" >nul
if errorlevel 1 (
    echo [ERROR] Falha ao inicializar o ambiente MSVC.
    exit /b 1
)
where cmake >nul 2>nul || (
    echo [ERROR] cmake nao esta disponivel neste terminal.
    exit /b 1
)

echo [2/4] Configurando uvpack Release x64 (CUDA: %UVPACK_ENABLE_CUDA%)...
if /I "%UVPACK_ENABLE_CUDA%"=="ON" (
    if /I "%UVPACK_CUDA_ALLOW_UNSUPPORTED_COMPILER%"=="ON" (
        cmake -S "%SRC_DIR%" -B "%BUILD_DIR%" -G "NMake Makefiles" -DCMAKE_BUILD_TYPE=Release -DUVPACK_ENABLE_CUDA=ON "-DCMAKE_CUDA_COMPILER=%CUDA_PATH%/bin/nvcc.exe" -DCMAKE_CUDA_FLAGS=--allow-unsupported-compiler -DADDON_LIB_DIR="%OUT_DIR%"
    ) else (
        cmake -S "%SRC_DIR%" -B "%BUILD_DIR%" -G "NMake Makefiles" -DCMAKE_BUILD_TYPE=Release -DUVPACK_ENABLE_CUDA=ON "-DCMAKE_CUDA_COMPILER=%CUDA_PATH%/bin/nvcc.exe" -DADDON_LIB_DIR="%OUT_DIR%"
    )
) else (
    cmake -S "%SRC_DIR%" -B "%BUILD_DIR%" -G "NMake Makefiles" -DCMAKE_BUILD_TYPE=Release -DUVPACK_ENABLE_CUDA=OFF -DADDON_LIB_DIR="%OUT_DIR%"
)
if errorlevel 1 (
    echo [ERROR] Configuracao CMake falhou.
    exit /b 1
)

echo [3/4] Compilando e instalando as DLLs...
cmake --build "%BUILD_DIR%" --config Release
if errorlevel 1 (
    echo [ERROR] Compilacao falhou.
    exit /b 1
)
cmake --install "%BUILD_DIR%" --config Release
if errorlevel 1 (
    echo [ERROR] Instalacao das DLLs falhou.
    exit /b 1
)

echo [4/4] Criando nomes de DLL versionados...
if exist "%OUT_DIR%\lib_uvpack.dll" (
    copy /Y "%OUT_DIR%\lib_uvpack.dll" "%OUT_DIR%\lib_uvpack_%UVPACK_VERSION_TAG%.dll" >nul || exit /b 1
) else (
    echo [ERROR] lib_uvpack.dll nao foi gerada.
    exit /b 1
)
if exist "%OUT_DIR%\lib_uvpack_cuda.dll" (
    copy /Y "%OUT_DIR%\lib_uvpack_cuda.dll" "%OUT_DIR%\lib_uvpack_cuda_%UVPACK_VERSION_TAG%.dll" >nul || exit /b 1
)

echo [OK] Build Release concluida.
echo      CPU: "%OUT_DIR%\lib_uvpack.dll"
if exist "%OUT_DIR%\lib_uvpack_cuda.dll" echo      CUDA opcional: "%OUT_DIR%\lib_uvpack_cuda.dll"
echo      Para solicitar CUDA, defina UVPACK_ENABLE_CUDA=ON antes de executar.
exit /b 0
