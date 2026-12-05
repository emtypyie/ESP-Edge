#!/usr/bin/env bash
# Build without the ESP-IDF component registry (for sandboxes or CI runners that
# cannot reach components.espressif.com). Clones the same pinned component
# versions from GitHub and builds with the component manager disabled.
#
#   tools/build_offline.sh            # all configs A..D
#   tools/build_offline.sh C D        # selected configs
set -euo pipefail
cd "$(dirname "$0")/.."
: "${IDF_PATH:?source esp-idf/export.sh first}"

DEPS=.offline_components
mkdir -p "$DEPS"
fetch() {  # name tag
    if [ ! -d "$DEPS/$1" ]; then
        git clone -q --depth 1 -b "$2" "https://github.com/espressif/$1.git" "$DEPS/$1"
    fi
}
fetch esp-dsp v1.8.2
fetch esp-nn v1.6.0
fetch esp-tflite-micro v1.4.4
# Without the component manager, esp-tflite-micro does not know it depends on esp-nn.
grep -q 'REQUIRES ${pub_req} esp-nn' "$DEPS/esp-tflite-micro/CMakeLists.txt" || \
    sed -i 's/REQUIRES ${pub_req}/REQUIRES ${pub_req} esp-nn/' "$DEPS/esp-tflite-micro/CMakeLists.txt"

export IDF_COMPONENT_MANAGER=0
configs=("$@")
[ ${#configs[@]} -eq 0 ] && configs=(A B C D)
for c in "${configs[@]}"; do
    echo "=== Config $c ==="
    idf.py -B "build/$c" -DBENCH="$c" \
        -DEXTRA_COMPONENT_DIRS="$PWD/$DEPS/esp-dsp;$PWD/$DEPS/esp-nn;$PWD/$DEPS/esp-tflite-micro" build
done
