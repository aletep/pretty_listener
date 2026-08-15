#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-}"
IDENTITY="${PRETTY_LISTENER_MACOS_SIGNING_IDENTITY:-}"
KEYCHAIN_PROFILE="${PRETTY_LISTENER_MACOS_NOTARY_KEYCHAIN_PROFILE:-}"

require_configuration() {
    [[ "$IDENTITY" == "Developer ID Application:"* ]] || {
        echo "PRETTY_LISTENER_MACOS_SIGNING_IDENTITY must name a Developer ID Application identity" >&2
        exit 2
    }
    [[ -n "$KEYCHAIN_PROFILE" ]] || {
        echo "PRETTY_LISTENER_MACOS_NOTARY_KEYCHAIN_PROFILE is required" >&2
        exit 2
    }
    command -v codesign >/dev/null
    command -v security >/dev/null
    command -v spctl >/dev/null
    command -v xcrun >/dev/null
    command -v ditto >/dev/null
    security find-identity -v -p codesigning | grep -F -- "\"$IDENTITY\"" >/dev/null || {
        echo "Configured Developer ID Application identity was not found" >&2
        exit 2
    }
}

validate_notary_result() {
    python3 - "$1" <<'PY'
import json
from pathlib import Path
import sys

path = Path(sys.argv[1])
value = json.loads(path.read_text(encoding="utf-8"))
status = str(value.get("status") or "")
submission_id = str(value.get("id") or value.get("submissionId") or "")
if status.casefold() != "accepted" or not submission_id:
    raise SystemExit(
        f"Apple notarization was not accepted: status={status!r}, id={submission_id!r}"
    )
PY
}

submit_for_notarization() {
    local artifact="$1"
    local result="$2"
    xcrun notarytool submit "$artifact" \
        --keychain-profile "$KEYCHAIN_PROFILE" \
        --wait \
        --output-format json > "$result"
    validate_notary_result "$result"
}

require_configuration
case "$MODE" in
    check)
        xcrun notarytool history \
            --keychain-profile "$KEYCHAIN_PROFILE" \
            --output-format json >/dev/null
        echo "Developer ID signing and notary keychain profile preflight passed."
        ;;
    app)
        APP="${2:?app bundle path is required}"
        UPLOAD_ZIP="${3:?notarization upload zip path is required}"
        RESULT_JSON="${4:?notarization result path is required}"
        [[ -d "$APP" ]] || { echo "App bundle is missing: $APP" >&2; exit 2; }
        codesign --force --deep --options runtime --timestamp --sign "$IDENTITY" "$APP"
        codesign --verify --deep --strict --verbose=2 "$APP"
        rm -f "$UPLOAD_ZIP" "$RESULT_JSON"
        ditto -c -k --keepParent "$APP" "$UPLOAD_ZIP"
        submit_for_notarization "$UPLOAD_ZIP" "$RESULT_JSON"
        xcrun stapler staple "$APP"
        xcrun stapler validate "$APP"
        codesign --verify --deep --strict --verbose=2 "$APP"
        spctl --assess --type execute --verbose=2 "$APP"
        ;;
    dmg)
        DMG="${2:?DMG path is required}"
        RESULT_JSON="${3:?notarization result path is required}"
        [[ -f "$DMG" ]] || { echo "DMG is missing: $DMG" >&2; exit 2; }
        codesign --force --timestamp --sign "$IDENTITY" "$DMG"
        codesign --verify --strict --verbose=2 "$DMG"
        rm -f "$RESULT_JSON"
        submit_for_notarization "$DMG" "$RESULT_JSON"
        xcrun stapler staple "$DMG"
        xcrun stapler validate "$DMG"
        codesign --verify --strict --verbose=2 "$DMG"
        spctl --assess --type open --context context:primary-signature --verbose=2 "$DMG"
        ;;
    *)
        echo "Usage: $0 check | app APP UPLOAD_ZIP RESULT_JSON | dmg DMG RESULT_JSON" >&2
        exit 2
        ;;
esac
