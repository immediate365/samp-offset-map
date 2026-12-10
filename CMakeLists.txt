cmake_minimum_required(VERSION 3.20)
project(sampcompat VERSION 0.5.0 LANGUAGES CXX)

# samp.dll is a 32-bit module; mods using this library must be built as Win32 (x86).
add_library(sampcompat INTERFACE)
add_library(sampcompat::sampcompat ALIAS sampcompat)
target_include_directories(sampcompat INTERFACE
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
  $<INSTALL_INTERFACE:include>)
target_compile_features(sampcompat INTERFACE cxx_std_17)

function(sampcompat_strict target)
  if(MSVC)
    target_compile_options(${target} PRIVATE /W4 /WX /permissive-)
    target_compile_definitions(${target} PRIVATE _CRT_SECURE_NO_WARNINGS)
  else()
    target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Werror)
  endif()
endfunction()

option(SAMPCOMPAT_BUILD_TESTS "Build sampcompat tests" ${PROJECT_IS_TOP_LEVEL})
if(SAMPCOMPAT_BUILD_TESTS)
  enable_testing()
  foreach(name version offsets)
    add_executable(test_${name} tests/cpp/test_${name}.cpp)
    target_link_libraries(test_${name} PRIVATE sampcompat)
    sampcompat_strict(test_${name})
    add_test(NAME ${name} COMMAND test_${name})
    if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/binaries")
      set_tests_properties(${name} PROPERTIES
        ENVIRONMENT "SAMPCOMPAT_BINARIES=${CMAKE_CURRENT_SOURCE_DIR}/binaries")
    endif()
  endforeach()
endif()

# Example mods (ASI plugins = DLLs). Only for 32-bit Windows, like samp.dll itself.
option(SAMPCOMPAT_BUILD_EXAMPLES "Build the example mods" ${PROJECT_IS_TOP_LEVEL})
if(SAMPCOMPAT_BUILD_EXAMPLES AND WIN32 AND CMAKE_SIZEOF_VOID_P EQUAL 4)
  foreach(name chat_hello_r1_only chat_hello)
    add_library(${name} MODULE examples/chat-hello/${name}.cpp)
    target_link_libraries(${name} PRIVATE sampcompat)
    set_target_properties(${name} PROPERTIES PREFIX "" SUFFIX ".asi")
    sampcompat_strict(${name})
    # GCC applies __thiscall to function pointer types but warns that it is meant for member
    # functions; calling samp.dll methods through such pointers is the whole point here.
    if(NOT MSVC)
      target_compile_options(${name} PRIVATE -Wno-attributes)
    endif()
  endforeach()
endif()

# In-game test plugin (tests/ingame, docs/ingame-test.md). MSVC only: every check runs under
# structured exception handling (__try), so a wrong address is reported instead of crashing the
# game. Static runtime: players need no Visual C++ redistributable.
option(SAMPCOMPAT_BUILD_INGAME_TEST "Build the in-game test plugin" ${PROJECT_IS_TOP_LEVEL})
if(SAMPCOMPAT_BUILD_INGAME_TEST AND MSVC AND CMAKE_SIZEOF_VOID_P EQUAL 4)
  add_library(sampcompat_test MODULE tests/ingame/sampcompat_test.cpp)
  target_link_libraries(sampcompat_test PRIVATE sampcompat)
  set_target_properties(sampcompat_test PROPERTIES OUTPUT_NAME "sampcompat-test" PREFIX ""
                                                   SUFFIX ".asi" MSVC_RUNTIME_LIBRARY "MultiThreaded")
  sampcompat_strict(sampcompat_test)
  # Starts gta_sa.exe with a given samp.dll, for the automated run (tests/ingame/run_ingame.py).
  add_executable(sampcompat_launch tests/ingame/launch.cpp)
  set_target_properties(sampcompat_launch PROPERTIES OUTPUT_NAME "sampcompat-launch"
                                                     MSVC_RUNTIME_LIBRARY "MultiThreaded")
  sampcompat_strict(sampcompat_launch)
endif()

include(GNUInstallDirs)
install(DIRECTORY include/ DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})
install(TARGETS sampcompat EXPORT sampcompatTargets)
install(EXPORT sampcompatTargets NAMESPACE sampcompat:: DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/sampcompat)
