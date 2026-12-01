#!/bin/zsh
# Package the built Air receiver with a non-secret source hint and a reversible update.
set -eu
cd "${0:A:h}"
address="${1:?Pass the source Mac Tailscale IPv4 address}"
port="${2:-47653}"
version=$(plutil -extract CFBundleShortVersionString raw TaskIsland.app/Contents/Info.plist)
stage=$(mktemp -d)
folder="$stage/任务岛 $version"
mkdir "$folder"
ditto TaskIsland.app "$folder/任务岛 Live.app"
python3 - "$folder/任务岛 Live.app/Contents" "$address" "$port" <<'PYTHON'
import ipaddress
import json
import plistlib
import sys
from pathlib import Path

contents = Path(sys.argv[1])
peer = ipaddress.ip_address(sys.argv[2])
port = int(sys.argv[3])
if peer not in ipaddress.ip_network("100.64.0.0/10") or not 1 <= port <= 65535:
    sys.exit("Expected a Tailscale IPv4 address and a port from 1 to 65535")
(contents / "Resources/source.json").write_text(json.dumps({"url": f"http://{peer}:{port}/v1/state"}))
plist = contents / "Info.plist"
info = plistlib.loads(plist.read_bytes())
info["NSAppTransportSecurity"].setdefault("NSExceptionDomains", {})[str(peer)] = {"NSExceptionAllowsInsecureHTTPLoads": True}
plist.write_bytes(plistlib.dumps(info))
PYTHON
codesign --force --sign - "$folder/任务岛 Live.app"
codesign --verify --strict --deep "$folder/任务岛 Live.app"
cat > "$folder/安装任务岛.command" <<'INSTALL'
#!/bin/zsh
set -eu
src="${0:A:h}/任务岛 Live.app"
dest="$HOME/Applications/任务岛 Live.app"
backup="$HOME/Library/Application Support/TaskIsland"
codesign --verify --strict --deep "$src"
[[ $(plutil -extract CFBundleIdentifier raw "$src/Contents/Info.plist") == local.prototype.task-island ]]
mkdir -p "$HOME/Applications" "$backup"
work=$(mktemp -d "$HOME/Applications/.task-island.XXXXXXXX")
ditto "$src" "$work/staged.app"
if [[ -d "$dest" ]]; then
    [[ $(plutil -extract CFBundleIdentifier raw "$dest/Contents/Info.plist") == local.prototype.task-island ]]
    previous=$(plutil -extract CFBundleShortVersionString raw "$dest/Contents/Info.plist")
    if [[ ! -e "$backup/任务岛-Air-$previous.zip" ]]; then
        ditto -c -k --keepParent "$dest" "$work/previous.zip"
        mv "$work/previous.zip" "$backup/任务岛-Air-$previous.zip"
    fi
    while read -r pid; do
        [[ -z "$pid" ]] || kill -TERM "$pid"
    done < <(ps -axo pid=,comm= | awk -v full="$dest/Contents/MacOS/TaskIsland" '{pid=$1;sub(/^ *[0-9]+ +/,""); if($0==full)print pid}')
    mv "$dest" "$work/previous.app"
fi
if mv "$work/staged.app" "$dest"; then
    /usr/bin/open "$dest"
    [[ ! -d "$work/previous.app" ]] || /bin/rm -r "$work/previous.app"
    rmdir "$work"
else
    [[ ! -d "$work/previous.app" ]] || mv "$work/previous.app" "$dest"
    exit 1
fi
echo "任务岛已更新，可以关闭此窗口。"
INSTALL
chmod 755 "$folder/安装任务岛.command"
zipfile="$stage/任务岛-Air-$version.zip"
ditto -c -k --sequesterRsrc --keepParent "$folder" "$zipfile"
echo "$zipfile"
