cmake_minimum_required(VERSION 3.20)
project(aie2_reference LANGUAGES CXX)

add_library(aie2_reference INTERFACE)
target_include_directories(aie2_reference INTERFACE include)
target_compile_features(aie2_reference INTERFACE cxx_std_20)

add_executable(aie2_probe_reference silicon/reference.cc)
target_link_libraries(aie2_probe_reference PRIVATE aie2_reference)

include(CTest)
if(BUILD_TESTING)
  add_executable(aie2_tests tests/reference_tests.cc)
  target_link_libraries(aie2_tests PRIVATE aie2_reference)
  add_test(NAME aie2_reference COMMAND aie2_tests)
  add_executable(aie2_encoding_samples tests/encoding_samples.cc)
  target_link_libraries(aie2_encoding_samples PRIVATE aie2_reference)
  add_test(NAME encoding_decode COMMAND aie2_encoding_samples --self-test)
endif()
