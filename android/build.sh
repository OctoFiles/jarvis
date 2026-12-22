#!/usr/bin/env bash
# Baut das Jarvis-APK ohne Gradle/Android Studio:
#   aapt2 -> javac -> d8 -> jar -> zipalign -> apksigner
# Toolchain liegt unter <projekt>/tools/android-toolchain (JDK + SDK).
#
# Laeuft auf Linux (ueber Wine fuer die Windows-Tools) UND unter Git Bash
# auf Windows. Alle Pfade werden fuer die Windows-Werkzeuge in Windows-Form
# uebergeben, weil javac/Java Pfade wie /d/... als Optionen verstehen.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"            # .../jarvis-app/jarvis-app
ROOT="$(cd "$HERE/../.." && pwd)"         # Projektordner mit tools/
TC="$ROOT/tools/android-toolchain"
JDK="$(ls -d "$TC"/jdk-* 2>/dev/null | head -1 || true)"
SDK="$TC/sdk"
BT="$SDK/build-tools/34.0.0"
OUT="$HERE/build"
KEYSTORE="$HERE/jarvis.jks"
# Passwort nicht im Quellcode: vor dem Build setzen.
STOREPASS="${JARVIS_ANDROID_STOREPASS:-}"
VERSION_NAME="1.8"
VERSION_CODE="9"

UNAME_S="$(uname -s 2>/dev/null || echo unknown)"
case "$UNAME_S" in
  MINGW*|MSYS*|CYGWIN*)
    HOST_WIN=1
    W() { cygpath -w "$1"; }
    run_tool() { "$@"; }
    if [ -x "$REPO/venv/Scripts/python.exe" ]; then
      PY="$REPO/venv/Scripts/python.exe"
    else
      PY="python"
    fi
    ;;
  *)
    HOST_WIN=0
    if ! command -v wine >/dev/null 2>&1; then
      echo "FEHLT: wine (Linux-Build braucht wine fuer die Windows-Tools)." >&2
      exit 1
    fi
    if ! command -v winepath >/dev/null 2>&1; then
      echo "FEHLT: winepath (kommt mit wine)." >&2
      exit 1
    fi
    export WINEDEBUG="${WINEDEBUG:--all}"
    W() { winepath -w "$1" | tr -d '\r'; }
    run_tool() { wine "$@"; }
    if [ -x "$REPO/venv-linux/bin/python" ]; then
      PY="$REPO/venv-linux/bin/python"
    else
      PY="$(command -v python3 || echo python3)"
    fi
    ;;
esac

ANDROID_JAR="$SDK/platforms/android-34/android.jar"
for tool in "$JDK/bin/javac.exe" "$BT/aapt2.exe" "$BT/lib/d8.jar" \
            "$BT/zipalign.exe" "$BT/lib/apksigner.jar" "$ANDROID_JAR"; do
  if [ ! -e "$tool" ]; then
    echo "FEHLT: $tool" >&2
    echo "Toolchain unvollstaendig: tools/android-toolchain/setup.sh ausfuehren." >&2
    exit 1
  fi
done

export JAVA_HOME="$JDK"
export PATH="$JDK/bin:$PATH"

JAVA_W="$(W "$JDK/bin/java.exe")"
JAVAC_W="$(W "$JDK/bin/javac.exe")"
KEYTOOL_W="$(W "$JDK/bin/keytool.exe")"
JAR_W="$(W "$JDK/bin/jar.exe")"
AAPT2_W="$(W "$BT/aapt2.exe")"
D8_W="$(W "$BT/lib/d8.jar")"
ZIPALIGN_W="$(W "$BT/zipalign.exe")"
APKSIGNER_W="$(W "$BT/lib/apksigner.jar")"
ANDROID_JAR_W="$(W "$ANDROID_JAR")"

rm -rf "$OUT"
mkdir -p "$OUT/classes" "$OUT/dex" "$OUT/gen" "$OUT/res"
OUT_W="$(W "$OUT")"

# --- Symbole in allen Dichten -------------------------------------------
if [ -f "$REPO/jarvis/bridge/static/icon-512.png" ]; then
  "$PY" "$HERE/make_icons.py" "$REPO/jarvis/bridge/static/icon-512.png" "$HERE/res"
fi

# --- Ressourcen ---------------------------------------------------------
run_tool "$AAPT2_W" compile --dir "$(W "$HERE/res")" -o "$(W "$OUT/res.zip")"
run_tool "$AAPT2_W" link \
  -o "$(W "$OUT/app-unsigned.apk")" \
  -I "$ANDROID_JAR_W" \
  --manifest "$(W "$HERE/AndroidManifest.xml")" \
  -R "$(W "$OUT/res.zip")" \
  --java "$(W "$OUT/gen")" \
  --min-sdk-version 24 \
  --target-sdk-version 34 \
  --version-code "$VERSION_CODE" \
  --version-name "$VERSION_NAME" \
  --auto-add-overlay

# --- Java ---------------------------------------------------------------
SRCS=()
while IFS= read -r line; do SRCS+=("$line"); done < <(
  find "$HERE/src" "$OUT/gen" -name '*.java' | while IFS= read -r f; do W "$f"; done
)
run_tool "$JAVAC_W" -source 8 -target 8 -nowarn \
  -bootclasspath "$ANDROID_JAR_W" -classpath "$ANDROID_JAR_W" \
  -encoding UTF-8 -d "$(W "$OUT/classes")" "${SRCS[@]}"

# --- Dex ----------------------------------------------------------------
CLASSES=()
while IFS= read -r line; do CLASSES+=("$line"); done < <(
  find "$OUT/classes" -name '*.class' | while IFS= read -r f; do W "$f"; done
)
run_tool "$JAVA_W" -cp "$D8_W" com.android.tools.r8.D8 \
  --lib "$ANDROID_JAR_W" --min-api 24 --output "$(W "$OUT/dex")" "${CLASSES[@]}"

# classes.dex muss ins Wurzelverzeichnis des APK
( cd "$OUT/dex" && run_tool "$JAR_W" uf "$(W "$OUT/app-unsigned.apk")" classes.dex )

run_tool "$ZIPALIGN_W" -f -p 4 "$(W "$OUT/app-unsigned.apk")" "$(W "$OUT/aligned.apk")"

# --- Signieren ----------------------------------------------------------
if [ -z "$STOREPASS" ]; then
  echo "FEHLER: JARVIS_ANDROID_STOREPASS fehlt (Passwort fuer den Signaturschluessel)." >&2
  exit 1
fi
if [ ! -f "$KEYSTORE" ]; then
  run_tool "$KEYTOOL_W" -genkeypair -v \
    -keystore "$(W "$KEYSTORE")" -storepass "$STOREPASS" -keypass "$STOREPASS" \
    -alias jarvis -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=Jarvis, O=Jarvis, C=DE" >/dev/null 2>&1
  echo "Neuer Signaturschluessel: $KEYSTORE (fuer Updates aufheben!)"
fi

run_tool "$JAVA_W" -jar "$APKSIGNER_W" sign \
  --ks "$(W "$KEYSTORE")" --ks-key-alias jarvis \
  --ks-pass "pass:$STOREPASS" --key-pass "pass:$STOREPASS" \
  --out "$(W "$OUT/Jarvis.apk")" "$(W "$OUT/aligned.apk")"

run_tool "$JAVA_W" -jar "$APKSIGNER_W" verify --print-certs "$(W "$OUT/Jarvis.apk")" \
  | sed -n '1,5p'
cp "$OUT/Jarvis.apk" "$REPO/jarvis-android.apk"

# Zusaetzlich auf den eigenen Webserver legen: /static/jarvis.apk
for OVERRIDE in "$REPO/JarvisData/data/static_override"; do
  if [ -d "$OVERRIDE" ] || mkdir -p "$OVERRIDE" 2>/dev/null; then
    cp "$OUT/Jarvis.apk" "$OVERRIDE/jarvis.apk"
    echo "Kopie fuer Handy-Download: $OVERRIDE/jarvis.apk"
  fi
done

ls -la "$OUT/Jarvis.apk"
echo "FERTIG: $OUT/Jarvis.apk"
