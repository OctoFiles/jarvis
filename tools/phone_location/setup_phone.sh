#!/usr/bin/env bash
# Installiert die Standort-Begleit-App auf dem per USB verbundenen Handy
# und erteilt nur die noetigen Standort-Berechtigungen.
#
# Voraussetzungen am Handy:
#   1. Datenkabel (nicht nur Ladekabel) verbinden
#   2. Entwickleroptionen -> USB-Debugging einschalten
#   3. Am Handy die Anfrage "USB-Debugging zulassen" bestaetigen
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
PKG="de.octofiles.jarvis.location"
APK="$HERE/JarvisLocation.apk"
ERRFILE="$(mktemp /tmp/jarvis_loc_grant.XXXXXX)"
trap 'rm -f "$ERRFILE"' EXIT

if [ -n "${JARVIS_ADB:-}" ]; then
  ADB="$JARVIS_ADB"
elif [ -x "$REPO/../tools/platform-tools/adb" ]; then
  ADB="$REPO/../tools/platform-tools/adb"
elif [ -x "$REPO/tools/platform-tools/adb" ]; then
  ADB="$REPO/tools/platform-tools/adb"
elif command -v adb >/dev/null 2>&1; then
  ADB="$(command -v adb)"
else
  echo "FEHLER: adb nicht gefunden. Bitte platform-tools nach tools/platform-tools legen." >&2
  exit 1
fi

if [ ! -f "$APK" ]; then
  echo "FEHLER: $APK fehlt. Bitte zuerst build.sh ausfuehren." >&2
  exit 1
fi

echo "=== Verbundene Geraete ==="
DEVICES_OUT="$("$ADB" devices -l | tr -d '\r')"
echo "$DEVICES_OUT"
DEV_LINE="$(printf '%s\n' "$DEVICES_OUT" | awk 'NR>1 && $2=="device" {print}' | awk '/usb:/{print; exit}')"
if [ -z "$DEV_LINE" ]; then
  DEV_LINE="$(printf '%s\n' "$DEVICES_OUT" | awk 'NR>1 && $2=="device" {print; exit}')"
fi
DEV="$(echo "$DEV_LINE" | awk '{print $1}')"
if [ -z "$DEV" ]; then
  echo "Kein Handy im Zustand 'device' gefunden." >&2
  echo "Bitte Datenkabel pruefen, USB-Debugging einschalten und die Anfrage am Handy bestaetigen." >&2
  exit 2
fi
echo "Handy: $DEV"

echo "=== App installieren ==="
"$ADB" -s "$DEV" install -r -g "$APK"

echo "=== Berechtigungen setzen ==="
for perm in ACCESS_FINE_LOCATION ACCESS_COARSE_LOCATION ACCESS_BACKGROUND_LOCATION; do
  if "$ADB" -s "$DEV" shell pm grant "$PKG" "android.permission.$perm" 2>"$ERRFILE"; then
    echo "OK: $perm"
  else
    echo "Hinweis: $perm nicht gesetzt: $(tr '\n' ' ' < "$ERRFILE")"
  fi
done
"$ADB" -s "$DEV" shell appops set "$PKG" android:fine_location allow >/dev/null 2>&1 || true
"$ADB" -s "$DEV" shell appops set "$PKG" android:coarse_location allow >/dev/null 2>&1 || true

echo "=== Ortung am Handy ==="
LOC_ON="$("$ADB" -s "$DEV" shell cmd location is-location-enabled 2>/dev/null | tr -d '\r' | tr -d '[:space:]' | awk '{print tolower($0)}')"
if [ "$LOC_ON" = "true" ] || [ "$LOC_ON" = "1" ]; then
  echo "Ortungsdienste sind an."
else
  echo "HINWEIS: Ortungsdienste sind am Handy aus. Bitte in den Schnelleinstellungen einschalten."
fi

echo "=== Testabfrage ==="
QRY="$("$ADB" -s "$DEV" shell content query --uri "content://$PKG/standort" 2>&1 || true)"
echo "$QRY"
if echo "$QRY" | grep -qE 'lat=-?[0-9]+(\.[0-9]+)?, lon=-?[0-9]+'; then
  echo "Standortabfrage OK."
  echo "Fertig."
else
  echo "Standortabfrage noch nicht OK." >&2
  echo "Bitte Ortungsdienste am Handy einschalten, Google Maps kurz oeffnen und setup_phone.sh erneut starten." >&2
  exit 3
fi
