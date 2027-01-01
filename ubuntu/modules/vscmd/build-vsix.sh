#!/usr/bin/env bash
# Rebuild dist/hyperide.window-control-<version>.vsix from extension/ sources. Developer step:
# needs npm network access once for @vscode/vsce; the VSIX itself is committed so installs never
# touch the network. Run it after changing extension sources, then commit the new VSIX.
set -euo pipefail

module_dir=$(cd "$(dirname "$0")" && pwd -P)
version=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$module_dir/extension/package.json")
out="$module_dir/dist/hyperide.window-control-$version.vsix"
mkdir -p "$module_dir/dist"
rm -f "$module_dir/dist"/hyperide.window-control-*.vsix
(cd "$module_dir/extension" && npx --yes @vscode/vsce@4.1.1 package --no-dependencies --skip-license --out "$out")
ls -la "$out"
