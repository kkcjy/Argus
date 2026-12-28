idf_component_register(SRCS "main.c" "video.c" "uplink.c" REQUIRES esp_driver_usb_serial_jtag esp_driver_spi mesh_lite iot_bridge nvs_flash esp_wifi esp_event lwip esp_timer)

if(NOT DEFINED RM_MODE)
    set(RM_MODE debug)
endif()
if(NOT RM_MODE MATCHES "^(debug|gateway|relay|camera)$")
    message(FATAL_ERROR "Unknown RM_MODE: ${RM_MODE} (use debug, gateway, relay, camera)")
endif()
target_compile_definitions(${COMPONENT_LIB} PRIVATE RM_MODE="${RM_MODE}")
