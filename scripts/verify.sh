#!/bin/bash
set -euo pipefail
repo=esbenkc/ymir
tag=$1
[[ $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
version=${tag#v}
if [[ $2 == links ]]; then
for target in mac-arm64.dmg mac-x64.dmg win-x64.exe; do
  url=https://github.com/$repo/releases
  for attempt in 1 2 3 4 5; do
    result=$(curl -sSI -o /dev/null -w '%{http_code} %{redirect_url}' "$url/latest/download/Ymir-$target")
    [[ "$result" == "302 $url/download/v$version/Ymir-$target" ]] && break
    sleep 3
  done
  [[ "$result" == "302 $url/download/v$version/Ymir-$target" ]]
  echo "$target 302 v$version"
done
exit 0
fi
[[ $2 == draft ]]
[[ $(gh release view "$tag" -R "$repo" --json isDraft --jq .isDraft) == true ]]
dir=$PWD
export LC_ALL=C
gh release download "v$version" -R "$repo"
(shasum -a 256 Ymir-* | LC_ALL=C sort -k2) > actual
LC_ALL=C sort -k2 SHA256SUMS.txt | cmp - actual
mkdir mnt
for target in mac-arm64.dmg mac-x64.dmg win-x64.exe; do
  f=Ymir-$version-$target
  cmp "$f" "Ymir-$target"
  [[ $target == *.dmg ]] || continue
  xcrun stapler validate "$f"
  hdiutil attach -readonly -nobrowse -noautoopen -mountpoint "$dir/mnt" "$f" >/dev/null
  trap 'hdiutil detach "$dir/mnt" >/dev/null' EXIT
  app="$dir/mnt/Ymir.app"
  codesign --verify --deep --strict "$app"
  spctl -a -vv -t exec "$app" 2>&1 | tee "$target.log" | grep -E '^(source=|.*: (accepted|rejected)$)'
  grep -Fxq 'source=Notarized Developer ID' "$target.log"
  hdiutil detach "$dir/mnt" >/dev/null
  trap - EXIT
done
