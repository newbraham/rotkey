cmake_minimum_required(VERSION 3.24)
project(rotkey_v06_bench LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

set(ROTKEY_WITH_OPENFHE ON CACHE BOOL "" FORCE)
set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
add_subdirectory("${ROTKEY_CPP_DIR}" rotkey-build)

find_package(OpenFHE CONFIG REQUIRED)
find_package(OpenMP REQUIRED)

add_executable(rotkey_client rotkey_client.cpp)
target_link_libraries(rotkey_client PRIVATE rotkey::openfhe)

add_executable(manual_client manual_client.cpp)
target_include_directories(manual_client SYSTEM PRIVATE
    "${OpenFHE_INCLUDE}"
    "${OpenFHE_INCLUDE}/third-party/include"
    "${OpenFHE_INCLUDE}/core"
    "${OpenFHE_INCLUDE}/pke"
    "${OpenFHE_INCLUDE}/binfhe"
)
target_link_directories(manual_client PRIVATE "${OpenFHE_LIBDIR}")
target_link_libraries(manual_client PRIVATE ${OpenFHE_SHARED_LIBRARIES} OpenMP::OpenMP_CXX)
if(OpenFHE_LIBDIR)
    set_target_properties(manual_client PROPERTIES BUILD_RPATH "${OpenFHE_LIBDIR}")
endif()
