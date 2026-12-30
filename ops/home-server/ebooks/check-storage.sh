#!/usr/bin/env bash
set -euo pipefail

mountpoint=/srv/home-storage
expected_uuid=237acf70-f474-4a5e-af5e-da1e7bf9fed6
actual_uuid=$(findmnt --noheadings --output UUID --mountpoint "$mountpoint" || true)
if [[ "$actual_uuid" != "$expected_uuid" ]]; then
    echo "Expected WD filesystem $expected_uuid at $mountpoint" >&2
    exit 1
fi

if [[ $(realpath -e "$mountpoint/household") != "$mountpoint/household" ]] ||
   [[ $(findmnt --noheadings --output UUID --target "$mountpoint/household") != "$expected_uuid" ]]; then
    echo "Household directory must be on the WD filesystem" >&2
    exit 1
fi

for directory in "$mountpoint/household/ebooks" "$mountpoint/household/ebooks/"{inbox,library}; do
    if [[ -L "$directory" ]] ||
       { [[ -e "$directory" ]] &&
         [[ ! -d "$directory" || $(findmnt --noheadings --output UUID --target "$directory") != "$expected_uuid" ]]; }; then
        echo "Invalid ebook storage path: $directory" >&2
        exit 1
    fi
done
