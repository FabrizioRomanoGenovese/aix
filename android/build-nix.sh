#!/usr/bin/env bash
# Build the aix Android app on NixOS without Android Studio (same recipe as gate_door_apk).
# First run downloads the Android SDK (~1 GB) into the Nix store; gradle fetches its deps.
# Output: android/dist/aix.apk, also copied to ~/.local/share/aix/aix.apk so the daemon
# serves it at https://<laptop>.ts.net/app.apk for installing from the phone.
set -euo pipefail
cd "$(dirname "$0")"

export NIXPKGS_ACCEPT_ANDROID_SDK_LICENSE=1
SDK_DRV=$(nix-build --no-out-link -E '
  with import <nixpkgs> { config = { allowUnfree = true; android_sdk.accept_license = true; }; };
  (androidenv.composeAndroidPackages {
    platformVersions = [ "35" ];
    buildToolsVersions = [ "35.0.0" ];
    includeEmulator = false;
    includeSystemImages = false;
  }).androidsdk')
SDK="$SDK_DRV/libexec/android-sdk"

# A local signing key, created once and kept out of git, so updates install over each other.
if [[ ! -f keystore/aix.jks ]]; then
  mkdir -p keystore
  nix-shell -p jdk17 --run "keytool -genkeypair -keystore keystore/aix.jks -alias aix -keyalg RSA -keysize 3072 \
    -validity 36500 -storepass ${AIX_KEYSTORE_PASSWORD:-aix-local} -keypass ${AIX_KEYSTORE_PASSWORD:-aix-local} \
    -dname 'CN=aix local build'"
fi

nix-shell -p jdk17 --run "
  ANDROID_HOME=$SDK ANDROID_SDK_ROOT=$SDK \
  ./gradlew --no-daemon assembleRelease \
    -Pandroid.aapt2FromMavenOverride=$SDK/build-tools/35.0.0/aapt2 \
    ${*:-}
"

mkdir -p dist "${XDG_DATA_HOME:-$HOME/.local/share}/aix"
cp app/build/outputs/apk/release/*.apk dist/aix.apk
cp dist/aix.apk "${XDG_DATA_HOME:-$HOME/.local/share}/aix/aix.apk"
echo "APK: $(pwd)/dist/aix.apk (also served by aixd at /app.apk)"
