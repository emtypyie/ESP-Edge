# ESP-Edge mixed-criticality benchmark firmware (ESP32-S3-N16R8).
#
# Pick the isolation configuration at configure time:
#   idf.py -B build/D -DBENCH=D build
# BENCH is one of A, B, C, D (default A). Each config gets its own build
# directory and its own sdkconfig, layered from:
#   sdkconfig.defaults  ->  configs/<BENCH>.defaults  ->  sdkconfig.defaults.local (optional, git-ignored)
cmake_minimum_required(VERSION 3.16)

if(NOT DEFINED BENCH)
    set(BENCH "A")
endif()
string(TOUPPER "${BENCH}" BENCH)
if(NOT BENCH MATCHES "^[ABCD]$")
    message(FATAL_ERROR "BENCH must be A, B, C or D (got '${BENCH}')")
endif()

set(_defaults "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.defaults"
              "${CMAKE_CURRENT_LIST_DIR}/configs/${BENCH}.defaults")
if(EXISTS "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.defaults.local")
    list(APPEND _defaults "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.defaults.local")
endif()
set(SDKCONFIG_DEFAULTS "${_defaults}")
# Keep one sdkconfig per build directory so configs never leak into each other.
set(SDKCONFIG "${CMAKE_BINARY_DIR}/sdkconfig")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(esp_edge_bench)
