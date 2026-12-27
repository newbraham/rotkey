cmake_minimum_required(VERSION 3.24)
project(rotkey VERSION 0.6.0 LANGUAGES CXX)

include(GNUInstallDirs)
include(CMakePackageConfigHelpers)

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
set_target_properties(rotkey_plan PROPERTIES EXPORT_NAME plan)
target_compile_features(rotkey_plan PUBLIC cxx_std_17)
target_include_directories(rotkey_plan PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>)
target_link_libraries(rotkey_plan PRIVATE $<BUILD_INTERFACE:nlohmann_json::nlohmann_json>)

option(ROTKEY_WITH_OPENFHE "Build the OpenFHE CKKS stage executor" OFF)
if(ROTKEY_WITH_OPENFHE)
    find_package(OpenFHE 1.6.1 CONFIG REQUIRED)
    add_library(rotkey_openfhe src/openfhe.cpp)
    add_library(rotkey::openfhe ALIAS rotkey_openfhe)
    set_target_properties(rotkey_openfhe PROPERTIES EXPORT_NAME openfhe)
    target_link_libraries(rotkey_openfhe PUBLIC rotkey::plan)
    if(OpenFHE_SHARED)
        target_link_libraries(rotkey_openfhe PUBLIC ${OpenFHE_SHARED_LIBRARIES})
    else()
        target_link_libraries(rotkey_openfhe PUBLIC ${OpenFHE_STATIC_LIBRARIES})
    endif()
    target_include_directories(rotkey_openfhe SYSTEM PUBLIC
        $<BUILD_INTERFACE:${OpenFHE_INCLUDE}>
        $<BUILD_INTERFACE:${OpenFHE_INCLUDE}/third-party/include>
        $<BUILD_INTERFACE:${OpenFHE_INCLUDE}/core>
        $<BUILD_INTERFACE:${OpenFHE_INCLUDE}/pke>
        $<BUILD_INTERFACE:${OpenFHE_INCLUDE}/binfhe>)
    if(OpenFHE_LIBDIR)
        target_link_directories(rotkey_openfhe PUBLIC $<BUILD_INTERFACE:${OpenFHE_LIBDIR}>)
    endif()
    if(OpenFHE_OPENMP)
        find_package(OpenMP REQUIRED COMPONENTS CXX)
        target_link_libraries(rotkey_openfhe PUBLIC OpenMP::OpenMP_CXX)
    endif()
endif()

option(ROTKEY_WITH_PLANNER "Build optional C++17 native planner kernels" OFF)
if(ROTKEY_WITH_PLANNER)
    add_library(rotkey_planner SHARED src/planner.cpp)
    add_library(rotkey::planner ALIAS rotkey_planner)
    set_target_properties(rotkey_planner PROPERTIES
        EXPORT_NAME planner
        CXX_VISIBILITY_PRESET hidden
        VISIBILITY_INLINES_HIDDEN ON)
    target_compile_definitions(rotkey_planner PRIVATE ROTKEY_PLANNER_BUILDING)
    target_compile_features(rotkey_planner PUBLIC cxx_std_17)
    target_include_directories(rotkey_planner PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
        $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>)
endif()

option(ROTKEY_WITH_SEAL "Build the Microsoft SEAL CKKS stage executor" OFF)
if(ROTKEY_WITH_SEAL)
    find_package(SEAL 4.7 CONFIG REQUIRED)
    add_library(rotkey_seal src/seal.cpp)
    add_library(rotkey::seal ALIAS rotkey_seal)
    set_target_properties(rotkey_seal PROPERTIES EXPORT_NAME seal)
    target_link_libraries(rotkey_seal PUBLIC rotkey::plan)
    if(TARGET SEAL::seal)
        target_link_libraries(rotkey_seal PUBLIC SEAL::seal)
    else()
        target_link_libraries(rotkey_seal PUBLIC SEAL::seal_shared)
    endif()
endif()

option(ROTKEY_INSTALL "Generate install targets for rotkey C++ libraries" ${PROJECT_IS_TOP_LEVEL})
if(ROTKEY_INSTALL)
    set(rotkey_install_targets rotkey_plan)
    set(rotkey_install_headers include/rotkey/plan.hpp)
    if(ROTKEY_WITH_OPENFHE)
        list(APPEND rotkey_install_targets rotkey_openfhe)
        list(APPEND rotkey_install_headers include/rotkey/openfhe.hpp)
    endif()
    if(ROTKEY_WITH_PLANNER)
        list(APPEND rotkey_install_targets rotkey_planner)
        list(APPEND rotkey_install_headers include/rotkey/planner.h)
    endif()
    if(ROTKEY_WITH_SEAL)
        list(APPEND rotkey_install_targets rotkey_seal)
        list(APPEND rotkey_install_headers include/rotkey/seal.hpp)
    endif()

    install(TARGETS ${rotkey_install_targets}
        EXPORT rotkeyTargets
        ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR}
        LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
        RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})
    install(FILES ${rotkey_install_headers}
        DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}/rotkey)

    set(rotkey_cmake_dir "${CMAKE_INSTALL_LIBDIR}/cmake/rotkey")
    install(EXPORT rotkeyTargets
        FILE rotkeyTargets.cmake
        NAMESPACE rotkey::
        DESTINATION ${rotkey_cmake_dir})

    configure_package_config_file(
        ${CMAKE_CURRENT_SOURCE_DIR}/cmake/rotkeyConfig.cmake.in
        ${CMAKE_CURRENT_BINARY_DIR}/rotkeyConfig.cmake
        INSTALL_DESTINATION ${rotkey_cmake_dir})
    write_basic_package_version_file(
        ${CMAKE_CURRENT_BINARY_DIR}/rotkeyConfigVersion.cmake
        VERSION ${PROJECT_VERSION}
        COMPATIBILITY SameMajorVersion)
    install(FILES
        ${CMAKE_CURRENT_BINARY_DIR}/rotkeyConfig.cmake
        ${CMAKE_CURRENT_BINARY_DIR}/rotkeyConfigVersion.cmake
        DESTINATION ${rotkey_cmake_dir})
endif()

if(PROJECT_IS_TOP_LEVEL)
    include(CTest)
    if(BUILD_TESTING)
        add_executable(test_plan tests/plan.cpp)
        target_link_libraries(test_plan PRIVATE rotkey::plan nlohmann_json::nlohmann_json)
        add_test(NAME plan COMMAND test_plan)

        find_package(Python3 3.10 COMPONENTS Interpreter REQUIRED)
        add_test(NAME exports COMMAND Python3::Interpreter
            ${CMAKE_CURRENT_SOURCE_DIR}/tests/exports.py $<TARGET_FILE:test_plan>)

        if(ROTKEY_WITH_OPENFHE)
            add_executable(test_openfhe tests/openfhe.cpp)
            target_link_libraries(test_openfhe PRIVATE rotkey::openfhe)
            add_test(NAME openfhe COMMAND test_openfhe)
            set_tests_properties(openfhe PROPERTIES ENVIRONMENT "OMP_NUM_THREADS=1")
        endif()

        if(ROTKEY_WITH_PLANNER)
            add_executable(test_planner tests/planner.cpp)
            target_link_libraries(test_planner PRIVATE rotkey::planner)
            add_test(NAME planner COMMAND test_planner)
        endif()

        if(ROTKEY_WITH_SEAL)
            add_executable(test_seal tests/seal.cpp)
            target_link_libraries(test_seal PRIVATE rotkey::seal)
            add_test(NAME seal COMMAND test_seal)
        endif()
    endif()
endif()
