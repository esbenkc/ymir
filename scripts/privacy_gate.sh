#!/bin/sh
# Thin wrapper so CI and docs can call the gate as a shell script. Arguments pass through.
exec python3 "$(dirname "$0")/privacy_gate.py" "$@"
