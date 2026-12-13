#!/bin/bash
# launchd から switchbot-plug を起動するラッパー。
# API トークンは macOS Keychain から読み込み、plist やシェル履歴には残さない。
#
# 事前準備（トークンは対話入力され、画面にもシェル履歴にも残らない）:
#   security add-generic-password -s switchbot-plug-api-token -a "$USER" -w

set -euo pipefail

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

KEYCHAIN_SERVICE="switchbot-plug-api-token"

if [[ -z "${SWITCHBOT_PLUG_WORKER_URL:-}" ]]; then
  echo "SWITCHBOT_PLUG_WORKER_URL is not set" >&2
  exit 1
fi

if ! token="$(security find-generic-password \
  -w \
  -s "${KEYCHAIN_SERVICE}" \
  -a "${USER:-$(id -un)}" 2>/dev/null)"; then
  echo "Could not read ${KEYCHAIN_SERVICE} from macOS Keychain" >&2
  exit 1
fi

exec switchbot-plug \
  --worker-url "${SWITCHBOT_PLUG_WORKER_URL}" \
  --token "${token}"
