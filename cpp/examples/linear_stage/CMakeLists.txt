cmake_minimum_required(VERSION 3.24)
project(rotkey_linear_stage LANGUAGES CXX)

find_package(rotkey CONFIG REQUIRED)
if(NOT TARGET rotkey::openfhe)
    message(FATAL_ERROR "rotkey was installed without ROTKEY_WITH_OPENFHE=ON")
endif()

add_executable(linear_stage main.cpp)
target_link_libraries(linear_stage PRIVATE rotkey::openfhe)
if(OpenFHE_LIBDIR)
    set_target_properties(linear_stage PROPERTIES BUILD_RPATH "${OpenFHE_LIBDIR}")
endif()
