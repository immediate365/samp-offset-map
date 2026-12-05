cmake_minimum_required(VERSION 3.20)
project(sampcompat VERSION 0.1.0 LANGUAGES CXX)

# samp.dll is a 32-bit module; mods using this library must be built as Win32 (x86).
add_library(sampcompat INTERFACE)
add_library(sampcompat::sampcompat ALIAS sampcompat)
target_include_directories(sampcompat INTERFACE
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>)
target_compile_features(sampcompat INTERFACE cxx_std_17)

option(SAMPCOMPAT_BUILD_TESTS "Build sampcompat tests" ${PROJECT_IS_TOP_LEVEL})
if(SAMPCOMPAT_BUILD_TESTS)
  enable_testing()
  add_executable(test_version tests/cpp/test_version.cpp)
  target_link_libraries(test_version PRIVATE sampcompat)
  if(MSVC)
    target_compile_options(test_version PRIVATE /W4 /WX /permissive-)
    target_compile_definitions(test_version PRIVATE _CRT_SECURE_NO_WARNINGS)
  else()
    target_compile_options(test_version PRIVATE -Wall -Wextra -Wpedantic -Werror)
  endif()
  add_test(NAME version COMMAND test_version)
  if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/binaries")
    set_tests_properties(version PROPERTIES
      ENVIRONMENT "SAMPCOMPAT_BINARIES=${CMAKE_CURRENT_SOURCE_DIR}/binaries")
  endif()
endif()

include(GNUInstallDirs)
install(DIRECTORY include/ DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})
install(TARGETS sampcompat EXPORT sampcompatTargets)
install(EXPORT sampcompatTargets NAMESPACE sampcompat:: DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/sampcompat)
