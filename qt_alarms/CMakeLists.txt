cmake_minimum_required(VERSION 3.16)
project(SwannDvrAlarms LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_AUTOMOC ON)

find_package(Qt6 REQUIRED COMPONENTS Widgets Network)

add_executable(SwannDvrAlarms WIN32
    main.cpp
    DvrAlarms.h
    DvrAlarms.cpp
)

target_link_libraries(SwannDvrAlarms PRIVATE
    Qt6::Widgets
    Qt6::Network
)

if(WIN32 AND MINGW)
    target_compile_options(SwannDvrAlarms PRIVATE -Wall -Wextra)
elseif(MSVC)
    target_compile_options(SwannDvrAlarms PRIVATE /W4)
endif()
