set(srcs main.c rt.c rt_work.c ipc.c evlog.c ai.c ai_tflm.cc telemetry.c flash_stress.c)

set(models)
if(CONFIG_BENCH_ENABLE_TFLM)
    set(models models/kws.tflite models/ic_resnet8.tflite models/vww.tflite)
endif()

set(reqs esp_ringbuf esp_driver_gptimer esp_driver_uart esp_timer esp_wifi esp_netif esp_event nvs_flash
         esp_partition spi_flash mqtt esp_psram esp_app_format)

# With the component manager (normal use), esp-dsp and esp-tflite-micro come from
# idf_component.yml and are linked automatically. In the offline build
# (tools/build_offline.sh, IDF_COMPONENT_MANAGER=0) they are local components and
# must be named here.
if(DEFINED ENV{IDF_COMPONENT_MANAGER} AND "$ENV{IDF_COMPONENT_MANAGER}" STREQUAL "0")
    list(APPEND reqs esp-dsp esp-tflite-micro)
endif()

idf_component_register(SRCS ${srcs}
                       INCLUDE_DIRS "."
                       PRIV_REQUIRES ${reqs}
                       EMBED_FILES ${models})
