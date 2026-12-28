cmake_minimum_required(VERSION 3.24)
project(rotkey_v07_bench LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

if(NOT DEFINED ROTKEY_CPP_DIR)
    message(FATAL_ERROR "Set -DROTKEY_CPP_DIR=/path/to/rotkey/cpp")
endif()

set(ROTKEY_FETCH_JSON ON CACHE BOOL "" FORCE)
set(ROTKEY_WITH_OPENFHE ON CACHE BOOL "" FORCE)
set(ROTKEY_WITH_SEAL ON CACHE BOOL "" FORCE)
set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
add_subdirectory("${ROTKEY_CPP_DIR}" rotkey-build)

add_executable(openfhe_client openfhe_client.cpp)
target_link_libraries(openfhe_client PRIVATE rotkey::openfhe)

add_executable(seal_client seal_client.cpp)
target_link_libraries(seal_client PRIVATE rotkey::seal)
