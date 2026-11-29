cmake_minimum_required(VERSION 3.16)

set(IDF_TARGET "esp32s3" CACHE STRING "Target chip")
set(SDKCONFIG_DEFAULTS "${CMAKE_CURRENT_LIST_DIR}/firmware/esp32_s3_n16r8/sdkconfig.defaults")
set(EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/firmware/esp32_s3_n16r8/main")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(esp32_s3_edge_hub)
