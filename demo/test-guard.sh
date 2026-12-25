#!/bin/bash
# 破壞性測試的共用防呆與設定還原。由測試腳本 source，不要單獨執行。
# 1. 沒有 AIGATE_TEST=1 時拒絕執行（結束碼 2），避免在正式使用的電腦上誤跑、清掉閘門紀錄或改寫設定。
# 2. 會改寫 /etc/aigate 的測試，先把 config.json 與 approval.secret 備份到只有 root 能進入的目錄，
#    結束時（包括失敗、中斷）還原。

if [ "${AIGATE_TEST:-}" != 1 ]; then
  echo "拒絕執行：此測試會刪除閘門紀錄或改寫 /etc/aigate。確認是測試機後，用 sudo env AIGATE_TEST=1 bash $0 執行" >&2
  exit 2
fi

aigate_test_backup_conf() {
  umask 077
  install -d -o root -g root -m 700 /root
  AIGATE_TEST_BK=$(mktemp -d /root/.aigate-test-XXXXXX)
  chmod 700 "$AIGATE_TEST_BK"
  local f
  for f in config.json approval.secret; do
    if [ -e "/etc/aigate/$f" ] || [ -L "/etc/aigate/$f" ]; then
      cp -p "/etc/aigate/$f" "$AIGATE_TEST_BK/$f"
    else
      : > "$AIGATE_TEST_BK/$f.absent"
    fi
  done
  if [ -d /etc/aigate ]; then : > "$AIGATE_TEST_BK/dir.present"; fi
  trap aigate_test_restore_conf EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

aigate_test_restore_conf() {
  [ -n "${AIGATE_TEST_BK:-}" ] && [ -d "$AIGATE_TEST_BK" ] || return 0
  local f
  if [ ! -d /etc/aigate ] && [ -e "$AIGATE_TEST_BK/dir.present" ]; then
    install -d -o root -g root -m 755 /etc/aigate
  fi
  if [ -d /etc/aigate ]; then
    for f in config.json approval.secret; do
      if [ -e "$AIGATE_TEST_BK/$f.absent" ]; then
        rm -f "/etc/aigate/$f"
      elif [ -e "$AIGATE_TEST_BK/$f" ]; then
        cp -p "$AIGATE_TEST_BK/$f" "/etc/aigate/$f"
      fi
    done
  fi
  rm -rf "$AIGATE_TEST_BK"
  AIGATE_TEST_BK=""
}
