#!/usr/bin/env bash
# Build the E04 Android artefacts without Gradle:
#
#   * e04-neutral.apk  — instrumented MotionEvent receiver (V03)
#   * e04touch.jar     — local finite-pulse helper for app_process
#
# Requirements (userspace, no root):
#   * JDK 17                         ($JAVA_HOME or $SDK/jdk)
#   * Android build-tools + platform  ($ANDROID_HOME or $SDK)
#
# The repository does not vendor the SDK or the built binaries.  Set
# ANDROID_HOME to a directory containing build-tools/*/ and platform/*/.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SDK="${ANDROID_HOME:-${SDK:-$HOME/tools/e04-sdk}}"
JAVA_HOME="${JAVA_HOME:-$SDK/jdk}"
BT="$(find "$SDK/build-tools" -maxdepth 1 -mindepth 1 -type d | sort | tail -1)"
PLATFORM="$(find "$SDK/platform" -maxdepth 1 -mindepth 1 -type d | sort | tail -1)"
JAVAC="$JAVA_HOME/bin/javac"
KEYTOOL="$JAVA_HOME/bin/keytool"
D8="$BT/d8"
AAPT2="$BT/aapt2"
ZIPALIGN="$BT/zipalign"
APKSIGNER="$BT/apksigner"
ANDROID_JAR="$PLATFORM/android.jar"
OUT="$ROOT/artifacts/e04/build"
KS="${E04_KEYSTORE:-$HOME/.android/e04-debug.keystore}"

for tool in "$JAVAC" "$KEYTOOL" "$D8" "$AAPT2" "$ZIPALIGN" "$APKSIGNER" "$ANDROID_JAR"; do
  if [ ! -e "$tool" ]; then
    echo "missing build tool: $tool" >&2
    echo "set ANDROID_HOME/JAVA_HOME; see docs/e04-actuador-recobrado.md" >&2
    exit 2
  fi
done
export PATH="$JAVA_HOME/bin:$PATH"
mkdir -p "$OUT" "$KS.d"

build_jar() {
  local name="$1" src="$2"
  local classes="$OUT/${name}-classes" dex="$OUT/${name}-dex"
  rm -rf "$classes" "$dex"
  mkdir -p "$classes" "$dex"
  find "$src" -name '*.java' -print0 | xargs -0 "$JAVAC" \
    -source 8 -target 8 -bootclasspath "$ANDROID_JAR" -d "$classes"
  "$D8" --lib "$ANDROID_JAR" --min-api 26 --output "$dex" \
    $(find "$classes" -name '*.class')
  rm -f "$OUT/${name}.jar"
  python3 - "$OUT/${name}.jar" "$dex/classes.dex" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    z.write(sys.argv[2], "classes.dex")
PY
  echo "built $OUT/${name}.jar"
}

build_apk() {
  local name="$1" dir="$2" manifest="$3"
  local classes="$OUT/${name}-classes" dex="$OUT/${name}-dex"
  rm -rf "$classes" "$dex"
  mkdir -p "$classes" "$dex"
  find "$dir" -name '*.java' -print0 | xargs -0 "$JAVAC" \
    -source 8 -target 8 -bootclasspath "$ANDROID_JAR" -d "$classes"
  "$D8" --lib "$ANDROID_JAR" --min-api 26 --output "$dex" \
    $(find "$classes" -name '*.class')

  "$AAPT2" link -o "$OUT/${name}-unaligned.apk" \
    -I "$ANDROID_JAR" --manifest "$manifest" \
    --min-sdk-version 26 --target-sdk-version 34 \
    --version-code 1 --version-name 1.0
  python3 - "$OUT/${name}-unaligned.apk" "$dex/classes.dex" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], "a", zipfile.ZIP_DEFLATED) as z:
    z.write(sys.argv[2], "classes.dex")
PY
  "$ZIPALIGN" -f 4 "$OUT/${name}-unaligned.apk" "$OUT/${name}-aligned.apk"

  if [ ! -e "$KS" ]; then
    mkdir -p "$(dirname "$KS")"
    "$KEYTOOL" -genkeypair -keystore "$KS" -storepass android -keypass android \
      -alias e04 -keyalg RSA -keysize 2048 -validity 3650 \
      -dname "CN=E04 Debug, OU=Petit, O=Petit, L=NA, S=NA, C=MX" >/dev/null 2>&1
  fi
  "$APKSIGNER" sign --ks "$KS" --ks-pass pass:android --key-pass pass:android \
    --out "$OUT/${name}.apk" "$OUT/${name}-aligned.apk"
  "$APKSIGNER" verify "$OUT/${name}.apk" >/dev/null
  echo "built $OUT/${name}.apk"
}

build_jar e04touch "$ROOT/android/e04_touch/java"
build_apk e04-neutral "$ROOT/android/e04_neutral/java" \
  "$ROOT/android/e04_neutral/AndroidManifest.xml"

(cd "$OUT" && sha256sum e04touch.jar e04-neutral.apk > SHA256SUMS)
cat "$OUT/SHA256SUMS"