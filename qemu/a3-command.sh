#!/bin/sh
# Run from the repository root with a camera-ready VM and its private writable card.
set -eu
if [ "$#" -lt 3 ]; then
    echo "usage: $0 QMP_SOCKET ATTACHED_CARD_IMAGE NEW_OUTPUT_DIR [--hold SECONDS] [--wait SECONDS] [--expect jpeg|raw|both] [--no-shutter]" >&2
    exit 2
fi
a3_socket=$1
a3_card=$2
a3_out=$3
shift 3
exec "${PYTHON:-python3}" -B -m qemu.mc892_a3_harness capture \
    --socket "$a3_socket" --card "$a3_card" --out "$a3_out" "$@"
