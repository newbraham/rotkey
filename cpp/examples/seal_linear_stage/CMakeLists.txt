cmake_minimum_required(VERSION 3.24)
project(rotkey_seal_linear_stage LANGUAGES CXX)

find_package(rotkey CONFIG REQUIRED)
if(NOT TARGET rotkey::seal)
    message(FATAL_ERROR "rotkey was installed without ROTKEY_WITH_SEAL=ON")
endif()

add_executable(seal_linear_stage main.cpp)
target_link_libraries(seal_linear_stage PRIVATE rotkey::seal)
