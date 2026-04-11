#!/usr/bin/env bash

# Usage: ./transfer_videos.sh <file_with_gcs_paths>
# Each line should be a path like: videos/<business_id>/<date>/<wo_id>/video.mp4
# Copies to gs://$DST_BUCKET/videos/<date>/<short-id>_<wo_id>.mp4

set -euo pipefail

SRC_BUCKET="hh-vision-core-videos-live"
DST_BUCKET="midnight-ai-annotation-data-prod"
GCP_CMD="gcloud storage cp --verbosity=error --quiet"

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <file_with_gcs_paths>" >&2
    exit 1
fi

INPUT_FILE="$1"

if [[ ! -f "$INPUT_FILE" ]]; then
    echo "Error: file '$INPUT_FILE' not found." >&2
    exit 1
fi

while IFS= read -r src || [[ -n "$src" ]]; do
    [[ -z "$src" ]] && continue

    IFS='/' read -ra parts <<< "$src"
    business_id="${parts[1]:0:8}"
    date_str="${parts[2]}"
    wo_id="${parts[3]}"

    dest_fname="${business_id}_${wo_id}.mp4"
    #echo "gs://$SRC_BUCKET/$src -> gs://${DST_BUCKET}/${date_str}/${dest_fname}"
    echo $dest_fname
    $GCP_CMD "gs://$SRC_BUCKET/$src" "gs://${DST_BUCKET}/${date_str}/${dest_fname}" > /dev/null 2>&1
done < "$INPUT_FILE"
