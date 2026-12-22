#!/usr/bin/env bash
# Baut die Standort-Begleit-App "Jarvis Standort".
# Braucht ein Linux-JDK (javac) und Android build-tools + platform android.jar.
#
# Der Zugriffs-Token wird beim Build in die App eingebettet und steht NIE im
# Quellcode. Beispiel:
#   JARVIS_TOKEN=<hex-token> JAVA_HOME=/pfad/jdk ANDROID_SDK=/pfad/sdk \
#   bash tools/phone_location/build.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
JDK="${JAVA_HOME:-${JARVIS_JDK:-$HERE/../../../tools/android-toolchain-linux/jdk}}"
SDK="${ANDROID_SDK:-${JARVIS_ANDROID_SDK:-$HERE/../../../tools/android-toolchain-linux/sdk}}"
BT_DIR="$(ls -d "$SDK"/build-tools/* 2>/dev/null | sort -V | tail -1 || true)"
PLATFORM_JAR="$(ls "$SDK"/platforms/android-*/android.jar 2>/dev/null | sort -V | tail -1 || true)"
KEYSTORE="$HERE/jarvis-location.jks"
# Passwort nicht im Quellcode: vor dem Build setzen.
STOREPASS="${JARVIS_LOCATION_STOREPASS:-}"
OUT="$HERE/build"
APK="$HERE/JarvisLocation.apk"
TOKEN="${JARVIS_TOKEN:-}"
trap 'rm -rf "$OUT"' EXIT

if [ -z "$TOKEN" ] || [ "$TOKEN" = "__JARVIS_TOKEN__" ]; then
  echo "FEHLER: JARVIS_TOKEN fehlt (wird in die APK eingebettet)." >&2
  exit 1
fi
if [ -z "$STOREPASS" ]; then
  echo "FEHLER: JARVIS_LOCATION_STOREPASS fehlt (Passwort fuer den Signaturschluessel)." >&2
  exit 1
fi
case "$TOKEN" in
  *[!A-Za-z0-9]*) echo "FEHLER: JARVIS_TOKEN darf nur A-Za-z0-9 enthalten." >&2; exit 1 ;;
esac

for tool in "$JDK/bin/javac" "$JDK/bin/java" "$JDK/bin/jar" "$JDK/bin/keytool" \
            "$BT_DIR/aapt2" "$BT_DIR/lib/d8.jar" "$BT_DIR/zipalign" \
            "$BT_DIR/lib/apksigner.jar" "$PLATFORM_JAR"; do
  if [ ! -e "$tool" ]; then
    echo "FEHLT: $tool" >&2
    echo "Bitte JAVA_HOME (Linux-JDK) und ANDROID_SDK (Linux-SDK) setzen." >&2
    exit 1
  fi
done

export JAVA_HOME="$JDK"
export PATH="$JDK/bin:$PATH"

rm -rf "$OUT"
mkdir -p "$OUT/classes" "$OUT/dex" "$OUT/gen" "$OUT/src"
cp -a "$HERE/src/." "$OUT/src/"
while IFS= read -r f; do
  sed -i "s/__JARVIS_TOKEN__/$TOKEN/g" "$f"
done < <(grep -RIl "__JARVIS_TOKEN__" "$OUT/src")
if grep -RIl "__JARVIS_TOKEN__" "$OUT/src" >/dev/null; then
  echo "FEHLER: Token-Platzhalter wurde nicht ersetzt." >&2
  exit 1
fi

# --- Manifest verlinken ---------------------------------------------------
"$BT_DIR/aapt2" link \
  -o "$OUT/unsigned.apk" \
  -I "$PLATFORM_JAR" \
  --manifest "$HERE/AndroidManifest.xml" \
  --java "$OUT/gen" \
  --min-sdk-version 30 \
  --target-sdk-version 35 \
  --version-code 3 \
  --version-name "2.1"

# --- Java uebersetzen -----------------------------------------------------
SRCS=()
while IFS= read -r f; do SRCS+=("$f"); done < <(find "$OUT/src" "$OUT/gen" -name '*.java' | sort)
"$JDK/bin/javac" -source 8 -target 8 -nowarn \
  -bootclasspath "$PLATFORM_JAR" -classpath "$PLATFORM_JAR" \
  -encoding UTF-8 -d "$OUT/classes" "${SRCS[@]}"

# --- Dex ------------------------------------------------------------------
CLASSES=()
while IFS= read -r f; do CLASSES+=("$f"); done < <(find "$OUT/classes" -name '*.class' | sort)
"$JDK/bin/java" -cp "$BT_DIR/lib/d8.jar" com.android.tools.r8.D8 \
  --lib "$PLATFORM_JAR" --min-api 30 --output "$OUT/dex" "${CLASSES[@]}"
( cd "$OUT/dex" && "$JDK/bin/jar" uf "$OUT/unsigned.apk" classes.dex )

# --- Ausrichten & signieren -----------------------------------------------
"$BT_DIR/zipalign" -f -p 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"

if [ ! -f "$KEYSTORE" ]; then
  "$JDK/bin/keytool" -genkeypair -v \
    -keystore "$KEYSTORE" -storepass "$STOREPASS" -keypass "$STOREPASS" \
    -alias jarvislocation -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=Jarvis Standort, O=Jarvis, C=DE" >/dev/null 2>&1
fi

"$JDK/bin/java" -jar "$BT_DIR/lib/apksigner.jar" sign \
  --ks "$KEYSTORE" --ks-key-alias jarvislocation \
  --ks-pass "pass:$STOREPASS" --key-pass "pass:$STOREPASS" \
  --out "$APK" "$OUT/aligned.apk"
"$JDK/bin/java" -jar "$BT_DIR/lib/apksigner.jar" verify --print-certs "$APK" | head -4
ls -la "$APK"
echo "FERTIG: $APK"
