#!/bin/zsh
set -euo pipefail

if (( $# != 1 )) || [[ $1 != *.dmg ]]; then
    print -u2 "Usage: $0 OUTPUT.dmg"
    exit 2
fi
output=${1:a}
src="${0:A:h}/TaskIsland.app"
app_name="任务岛 Live.app"
version=$(plutil -extract CFBundleShortVersionString raw "$src/Contents/Info.plist")
build=$(plutil -extract CFBundleVersion raw "$src/Contents/Info.plist")
mkdir -p "${output:h}"
scratch=$(mktemp -d "${output:h}/.task-island-dmg.XXXXXXXX")
stage="$scratch/stage"
mountpoint="$scratch/mounted"
image="$scratch/release.dmg"
mounted=0

cleanup() {
    if (( mounted )); then
        hdiutil detach "$mountpoint" -quiet || return 1
    fi
    rm -rf "$scratch"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir "$stage" "$mountpoint"
ditto --noqtn "$src" "$stage/$app_name"
cat > "$stage/安装说明.txt" <<'TEXT'
任务岛 · MacBook Air 测试版

1. 右键点菜单栏里的任务岛，选择「退出任务岛」。
2. 在访达按 ⇧⌘G，输入 ~/Applications 并按回车；如目录尚不存在，可在个人主目录中创建 Applications 文件夹。
3. 把本磁盘映像里的「任务岛 Live.app」拖入该文件夹。更新旧版本时选择「替换」。
4. 从 ~/Applications 打开「任务岛 Live.app」。已配对的 Air 会使用现有连接设置。Mac mini 和 Air 都需在线并连接 Tailscale。
TEXT

hdiutil create -quiet -fs HFS+ -format UDZO -volname "Task Island $version" -srcfolder "$stage" "$image"
hdiutil verify -quiet "$image"
hdiutil attach -quiet -readonly -nobrowse -mountpoint "$mountpoint" "$image"
mounted=1
app="$mountpoint/$app_name"
plist="$app/Contents/Info.plist"
[[ $(plutil -extract CFBundleIdentifier raw "$plist") == local.prototype.task-island ]]
[[ $(plutil -extract CFBundleShortVersionString raw "$plist") == "$version" ]]
[[ $(plutil -extract CFBundleVersion raw "$plist") == "$build" ]]
# Paired receivers use the source Mac's numeric Tailscale address.
[[ $(/usr/libexec/PlistBuddy -c 'Print :NSAppTransportSecurity:NSExceptionDomains:100.64.0.0/10:NSExceptionAllowsInsecureHTTPLoads' "$plist") == true ]]
[[ -s "$mountpoint/安装说明.txt" ]]
for local_config in source.json connection.json bridge.json; do
    if [[ -e "$app/Contents/Resources/$local_config" ]]; then
        print -u2 "Device-specific file found in release bundle: $local_config"
        exit 1
    fi
done
codesign --verify --strict --deep "$app"
xcrun lipo "$app/Contents/MacOS/TaskIsland" -verify_arch arm64 x86_64
hdiutil detach -quiet "$mountpoint"
mounted=0
mv -f "$image" "$output"
print "Verified $version ($build), arm64 and x86_64: $output"
