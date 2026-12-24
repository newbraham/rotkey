cmake_minimum_required(VERSION 3.24)
project(rotkey LANGUAGES CXX)

option(ROTKEY_FETCH_JSON "Download the pinned nlohmann/json release" OFF)
if(ROTKEY_FETCH_JSON)
    include(FetchContent)
    FetchContent_Declare(nlohmann_json
        URL https://github.com/nlohmann/json/releases/download/v3.12.0/json.tar.xz
        URL_HASH SHA256=42f6e95cad6ec532fd372391373363b62a14af6d771056dbfc86160e6dfff7aa)
    FetchContent_MakeAvailable(nlohmann_json)
else()
    find_package(nlohmann_json 3.11 CONFIG REQUIRED)
endif()

add_library(rotkey_plan src/plan.cpp)
add_library(rotkey::plan ALIAS rotkey_plan)
target_compile_features(rotkey_plan PUBLIC cxx_std_17)
target_include_directories(rotkey_plan PUBLIC include)
target_link_libraries(rotkey_plan PRIVATE nlohmann_json::nlohmann_json)

if(PROJECT_IS_TOP_LEVEL)
    include(CTest)
    if(BUILD_TESTING)
        add_executable(test_plan tests/plan.cpp)
        target_link_libraries(test_plan PRIVATE rotkey::plan nlohmann_json::nlohmann_json)
        add_test(NAME plan COMMAND test_plan)

        find_package(Python3 3.10 COMPONENTS Interpreter REQUIRED)
        add_test(NAME exports COMMAND Python3::Interpreter
            ${CMAKE_CURRENT_SOURCE_DIR}/tests/exports.py $<TARGET_FILE:test_plan>)
    endif()
endif()
