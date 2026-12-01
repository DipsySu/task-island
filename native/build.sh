#!/bin/zsh
set -euo pipefail
cd "${0:A:h}"
scratch=$(mktemp -d)
trap 'rm -r "$scratch"' EXIT
sdk=$(xcrun --sdk macosx --show-sdk-path)
bundle='TaskIsland.app/Contents'
mkdir -p "$bundle/MacOS" "$bundle/Resources"
for arch in x86_64 arm64; do
    xcrun swiftc -O -sdk "$sdk" -target "$arch-apple-macosx12.3" main.swift LiveFeed.swift PostalShift.swift PostalPalette.swift PostOfficeScene.swift PostalSignal.swift PostalDashboard.swift UsageDetailConsole.swift RoomCheck.swift -o "$scratch/$arch"
done
xcrun lipo -create "$scratch/x86_64" "$scratch/arm64" -output "$bundle/MacOS/TaskIsland"
cp Info.plist "$bundle/Info.plist"
cp ../attention-chime.wav "$bundle/Resources/attention-chime.wav"
cp post-office-{day,sunset,blue-hour,door-lit,sorting-lit,night}.png "$bundle/Resources/"
mkdir -p "$bundle/Resources/PostalArt"
cp PostalArt/*.png "$bundle/Resources/PostalArt/"
# Remove superseded artwork when rebuilding an existing app bundle.
rm -f "$bundle/Resources/capsule-studio.jpg" "$bundle/Resources/post-office.png"
codesign --force --sign - TaskIsland.app
codesign --verify --strict --deep TaskIsland.app
