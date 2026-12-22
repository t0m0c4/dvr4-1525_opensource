cmake_minimum_required(VERSION 3.16)
project(SwannDvrViewer LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_AUTOMOC ON)
set(CMAKE_AUTORCC ON)

find_package(Qt6 REQUIRED COMPONENTS Widgets Network Multimedia MultimediaWidgets)

set(APP_RESOURCES resources.qrc)
if(WIN32)
    list(APPEND APP_RESOURCES app.rc)
endif()

add_executable(SwannDvrViewer WIN32
    main.cpp
    DvrViewer.h
    DvrViewer.cpp
    ${APP_RESOURCES}
)

target_link_libraries(SwannDvrViewer PRIVATE
    Qt6::Widgets
    Qt6::Network
    Qt6::Multimedia
    Qt6::MultimediaWidgets
)

if(WIN32 AND MINGW)
    target_compile_options(SwannDvrViewer PRIVATE -Wall -Wextra)
elseif(MSVC)
    target_compile_options(SwannDvrViewer PRIVATE /W4)
endif()
