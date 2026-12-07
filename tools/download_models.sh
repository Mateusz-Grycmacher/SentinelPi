#!/usr/bin/env bash
# Download Edge TPU models from the Coral model zoo into models/.
# Usage: tools/download_models.sh            # default model only
#        tools/download_models.sh --all      # all models compared in the benchmark
set -euo pipefail

BASE_URL="https://raw.githubusercontent.com/google-coral/test_data/master"
DEST="$(cd "$(dirname "$0")/.." && pwd)/models"

DEFAULT=(ssdlite_mobiledet_coco_qat_postprocess_edgetpu)
BENCHMARK=(
    ssd_mobilenet_v1_coco_quant_postprocess_edgetpu
    ssd_mobilenet_v2_coco_quant_postprocess_edgetpu
    tf2_ssd_mobilenet_v2_coco17_ptq_edgetpu
    ssdlite_mobiledet_coco_qat_postprocess_edgetpu
    efficientdet_lite0_320_ptq_edgetpu
    efficientdet_lite1_384_ptq_edgetpu
    efficientdet_lite2_448_ptq_edgetpu
    efficientdet_lite3_512_ptq_edgetpu
    tf2_ssd_mobilenet_v1_fpn_640x640_coco17_ptq_edgetpu
)

models=("${DEFAULT[@]}")
[[ "${1:-}" == "--all" ]] && models=("${BENCHMARK[@]}")

mkdir -p "$DEST"
for m in "${models[@]}"; do
    if [[ -f "$DEST/$m.tflite" ]]; then
        echo "exists  $m.tflite"
    else
        echo "fetch   $m.tflite"
        curl -fsSL -o "$DEST/$m.tflite" "$BASE_URL/$m.tflite"
    fi
done
