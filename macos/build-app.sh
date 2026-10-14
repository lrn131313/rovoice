#!/bin/bash
# macOS: builds ~/Applications/Conversații.app, the WebShell window around src/server.py.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
swiftc -O -o "$OUT/WebShell" "$HERE/WebShell.swift"
"$HOME/bin/mac-app-bundle" "Conversații" ro.lrn.Conversatii "$ROOT/share/conversatii.svg" "$OUT/WebShell" "$HERE/shell.json"
