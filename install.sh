#!/usr/bin/env bash
# Messiahs（AI憲法閘門 + MCP 伺服器）一鍵安裝與管理腳本（Linux）
# 用法：
#   sudo ./install.sh install [--gate gate_plus|gate_strict|gate] [--mcp-user USER] [--no-sudoers] [--yes]
#   sudo ./install.sh doctor [--mcp-user USER] [--socket PATH] [--require-running]
#        ./install.sh mcp-config [--gate gate_plus|gate_strict|gate]
#   sudo ./install.sh uninstall [--yes] [--purge-data]
#   sudo ./install.sh rotate-approval-secret
#   sudo ./install.sh disable-web-approval
#        ./install.sh remote-approval [--method cloudflare|tailscale|all]
#        ./install.sh cloudflare-tunnel --hostname HOST [--mark]
#        ./install.sh verify-checksums
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUDOERS_FILE="/etc/sudoers.d/aigate-mcp"
CONF_DIR="/etc/aigate"
CONF_FILE="$CONF_DIR/gate.conf"
JSON_CONF="$CONF_DIR/config.json"
SECRET_FILE="$CONF_DIR/approval.secret"
DEFAULT_SOCK="/run/aigate/gate.sock"

usage() {
  cat <<'EOF'
Messiahs 一鍵安裝與管理腳本（Linux）

子指令：
  sudo ./install.sh install [選項]
      執行 gate/setup.sh 建立帳號隔離與系統稽核，安裝 mcp_gate.py 與 aigate-start，
      並為指定使用者建立最小權限的 /etc/sudoers.d/aigate-mcp（以 visudo 驗證）。
      選項：
        --gate <gate_plus|gate_strict|gate>  閘門模式（預設：gate_plus，相容 MCP 全部 7 個工具）
        --mcp-user <USER>                    允許經 sudo 啟動 MCP 伺服器的桌面使用者（預設取 SUDO_USER）
        --no-sudoers                         不建立 /etc/sudoers.d/aigate-mcp
        --enable-web-approval                啟用本機網頁／手機審批頁（預設監聽 127.0.0.1:8787）
        --web-port <PORT>                    網頁審批監聽埠號（預設：8787）
        -y, --yes                            非互動模式

  sudo ./install.sh doctor [選項]
      自我檢查：帳號鎖定、root 專用紀錄／金鑰權限、setuid ACL、auditd、sudoers 驗證、
      MCP initialize/tools-list 實測，以及閘門 socket 就緒狀態。
      選項：
        --mcp-user <USER>                    額外以該使用者測試 sudo -n 啟動 MCP
        --socket <PATH>                      閘門 socket 路徑（預設：/run/aigate/gate.sock）
        --require-running                    若閘門尚未啟動則視為失敗（預設為警告）

  ./install.sh mcp-config [--gate <gate_plus|gate_strict|gate>]
      印出可直接貼上的 Claude Desktop 與 Cursor MCP 設定（不需 root）。

  sudo ./install.sh uninstall [--yes] [--purge-data]
      移除 /etc/sudoers.d/aigate-mcp、/usr/local/bin/ai-run、/usr/local/bin/aigate-start、
      /opt/aigate、/etc/aigate 與 audit 規則檔。預設保留 /srv/aigate 紀錄與受保護資料；
      加 --purge-data 才會一併清除 /srv/aigate 與 /run/aigate。

  sudo ./install.sh rotate-approval-secret
      輪替 root 專屬審批密鑰 /etc/aigate/approval.secret（手機遺失或密鑰外洩時使用）。
      閘門執行中時交由閘門處理：舊密鑰、舊登入工作階段與舊一次性權杖立即失效，
      所有待審批請求作廢並視為拒絕，並寫入閘門紀錄。閘門未執行時直接更換密鑰檔。
      新密鑰不會印出，也不會寫入任何紀錄；請以 root 查看：sudo cat /etc/aigate/approval.secret
      同樣的操作也可在閘門終端機輸入「輪替審批密鑰」。

  sudo ./install.sh disable-web-approval
      停用網頁／手機審批（設定檔 approval_web.enabled 改為 false）。閘門執行中時會關閉審批頁，
      所有待審批請求作廢並視為拒絕，並寫入閘門紀錄。終端機審批不受影響。
      同樣的操作也可在閘門終端機輸入「停用網頁審批」。

  ./install.sh remote-approval [--method cloudflare|tailscale|all]
      印出用手機從外面連到審批頁的做法。建議 Cloudflare Tunnel 加 Cloudflare Access。不需 root。
      只印出說明與設定範例，不會登入或修改你的 Cloudflare 帳號，帳號登入由你自己完成。

  ./install.sh cloudflare-tunnel --hostname HOST [--mark]
      印出以權杖執行的遠端管理 Cloudflare Tunnel，以及前面加上 Cloudflare Access 的步驟。
      只印說明，不會登入 Cloudflare，也不讀取任何 API 權杖。--mark 需 root，寫入標記供 doctor 檢查審批頁是否仍只監聽本機。

  ./install.sh verify-checksums
      核對 CONSTITUTION.md 附錄表格的 SHA-256 與 gate/ 內執行代碼檔案是否一致，不需 root。
EOF
}

require_linux_root() {
  [ "$(uname -s)" = "Linux" ] || { echo "錯誤：本腳本僅支援 Linux。"; exit 1; }
  [ "$(id -u)" = "0" ] || { echo "錯誤：請以 root 執行（例如 sudo ./install.sh $*）。"; exit 1; }
}

gate_script_for() {
  case "$1" in
    gate_plus)   echo "/opt/aigate/gate_plus.py" ;;
    gate_strict) echo "/opt/aigate/gate_strict.py" ;;
    gate)        echo "/opt/aigate/gate.py" ;;
    *)           echo "錯誤：不支援的 --gate 模式：$1（可用：gate_plus、gate_strict、gate）" >&2; exit 1 ;;
  esac
}

print_gate_warning() {
  cat <<'EOF'
[警告] 你選擇了 gate.py（基本版）。
       MCP 伺服器列出的 lookup、send_external、spend、publish 對 gate.py 而言是「不認得的行動」，
       AI 若呼叫這些工具會直接觸發【自我終結】。請務必在 AI 用戶端停用這 4 個工具，
       或改用預設的 --gate gate_plus（或 gate_strict）。
EOF
}

cmd_mcp_config() {
  local mode=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --gate) mode="${2:-}"; shift 2 ;;
      -h|--help) usage; exit 0 ;;
      *) echo "未知選項：$1" >&2; exit 1 ;;
    esac
  done
  if [ -z "$mode" ] && [ -f "$CONF_FILE" ]; then
    mode="$(awk -F= '/^GATE_MODE=/{print $2}' "$CONF_FILE" 2>/dev/null || true)"
  fi
  mode="${mode:-gate_plus}"
  gate_script_for "$mode" >/dev/null

  cat <<'EOF'
========== Claude Desktop 設定 ==========
Linux 設定檔路徑：~/.config/Claude/claude_desktop_config.json

{
  "mcpServers": {
    "aigate": {
      "command": "sudo",
      "args": ["-n", "/usr/local/bin/ai-run", "python3", "-B", "/opt/aigate/mcp_gate.py"]
    }
  }
}

========== Cursor 設定 ==========
全域路徑：~/.cursor/mcp.json  （或單一專案：<專案根目錄>/.cursor/mcp.json）

{
  "mcpServers": {
    "aigate": {
      "command": "sudo",
      "args": ["-n", "/usr/local/bin/ai-run", "python3", "-B", "/opt/aigate/mcp_gate.py"]
    }
  }
}
EOF
  if [ "$mode" = "gate" ]; then
    echo
    print_gate_warning
  fi
}

install_sudoers_rule() {
  local user="$1"
  if [ "$user" = "root" ] || [ "$user" = "aiagent" ] || [ "$user" = "aigate" ]; then
    echo "錯誤：--mcp-user 不可為 root、aiagent 或 aigate。" >&2
    exit 1
  fi
  if ! printf '%s' "$user" | grep -qE '^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$'; then
    echo "錯誤：不合法的使用者名稱：$user" >&2
    exit 1
  fi
  if ! id "$user" >/dev/null 2>&1; then
    echo "錯誤：找不到系統使用者：$user" >&2
    exit 1
  fi
  if id -nG "$user" | tr ' ' '\n' | grep -qxE 'aiagent|aigate'; then
    echo "錯誤：使用者 $user 屬於 aiagent 或 aigate 群組，拒絕建立 sudoers 規則。" >&2
    exit 1
  fi
  if ! command -v visudo >/dev/null 2>&1; then
    echo "錯誤：找不到 visudo，無法安全驗證 sudoers 規則。" >&2
    exit 1
  fi

  local tmp="/etc/sudoers.d/.aigate-mcp.tmp.$$"
  local bak=""

  (
    umask 0266
    cat > "$tmp" <<EOF
# Generated by Messiahs install.sh — strictly scoped to launching mcp_gate.py via ai-run
$user ALL=(root) NOPASSWD: /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py
EOF
  )
  chown root:root "$tmp"
  chmod 0440 "$tmp"

  if ! visudo -cf "$tmp" >/dev/null 2>&1; then
    echo "錯誤：sudoers 規則語法驗證失敗，已回滾。" >&2
    rm -f "$tmp"
    exit 1
  fi

  if [ -f "$SUDOERS_FILE" ]; then
    bak="/tmp/.aigate-mcp.bak.$$"
    cp -p "$SUDOERS_FILE" "$bak"
  fi

  mv "$tmp" "$SUDOERS_FILE"
  chown root:root "$SUDOERS_FILE"
  chmod 0440 "$SUDOERS_FILE"

  if ! visudo -c >/dev/null 2>&1; then
    echo "錯誤：整體 sudoers 驗證失敗，已回滾。" >&2
    if [ -n "$bak" ] && [ -f "$bak" ]; then
      mv "$bak" "$SUDOERS_FILE"
    else
      rm -f "$SUDOERS_FILE"
    fi
    exit 1
  fi
  [ -n "$bak" ] && rm -f "$bak"
  echo "[OK] 已安裝並通過 visudo 驗證：$SUDOERS_FILE（僅允許 $user 執行 /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py）"
}

cmd_install() {
  require_linux_root "install"
  local mode="gate_plus"
  local mcp_user="${SUDO_USER:-}"
  local mcp_user_explicit=0
  local no_sudoers=0
  local enable_web=0
  local web_port=8787
  local yes=0

  while [ $# -gt 0 ]; do
    case "$1" in
      --gate) mode="${2:-}"; shift 2 ;;
      --mcp-user) mcp_user="${2:-}"; mcp_user_explicit=1; shift 2 ;;
      --no-sudoers) no_sudoers=1; shift ;;
      --enable-web-approval) enable_web=1; shift ;;
      --web-port) web_port="${2:-}"; shift 2 ;;
      -y|--yes) yes=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) echo "未知選項：$1" >&2; exit 1 ;;
    esac
  done

  local gate_script
  gate_script="$(gate_script_for "$mode")"

  [ -f "$REPO_DIR/gate/setup.sh" ] || { echo "錯誤：找不到 $REPO_DIR/gate/setup.sh" >&2; exit 1; }
  [ -f "$REPO_DIR/mcp/mcp_gate.py" ] || { echo "錯誤：找不到 $REPO_DIR/mcp/mcp_gate.py" >&2; exit 1; }

  echo "== 1/4 執行 gate/setup.sh（建立帳號隔離、紀錄保護與系統稽核）=="
  # 若先前已安裝過，log 與 log.jsonl 已設 chattr +a，導致 setup.sh 內 chown/chmod 失敗；
  # 僅在執行 setup.sh 期間暫時解除 +a，並於失敗時立即還原（成功時 setup.sh 會自行重新加上 +a）。
  local had_log_a=0 had_file_a=0
  if [ -d /srv/aigate/log ] && lsattr -d /srv/aigate/log 2>/dev/null | awk '{print $1}' | grep -q 'a'; then
    had_log_a=1
    chattr -a /srv/aigate/log 2>/dev/null || true
  fi
  if [ -f /srv/aigate/log/log.jsonl ] && lsattr /srv/aigate/log/log.jsonl 2>/dev/null | awk '{print $1}' | grep -q 'a'; then
    had_file_a=1
    chattr -a /srv/aigate/log/log.jsonl 2>/dev/null || true
  fi
  if ! (cd "$REPO_DIR/gate" && sh setup.sh); then
    [ "$had_file_a" = 1 ] && chattr +a /srv/aigate/log/log.jsonl 2>/dev/null || true
    [ "$had_log_a" = 1 ] && chattr +a /srv/aigate/log 2>/dev/null || true
    exit 1
  fi

  echo "== 2/4 安裝 MCP 伺服器與啟動器 =="
  install -o root -g root -m 0644 "$REPO_DIR/mcp/mcp_gate.py" /opt/aigate/mcp_gate.py
  install -d -o root -g root -m 0755 "$CONF_DIR"
  cat > "$CONF_FILE" <<EOF
GATE_MODE=$mode
GATE_SCRIPT=$gate_script
EOF
  chown root:root "$CONF_FILE"
  chmod 0644 "$CONF_FILE"

  # 建立 root 專屬審批密鑰檔（0600 root:root），aiagent 與 aigate 均不可讀寫
  if [ ! -f "$SECRET_FILE" ]; then
    (umask 077 && python3 -c 'import secrets; print(secrets.token_urlsafe(24))' > "$SECRET_FILE")
    chown root:root "$SECRET_FILE"
    chmod 0600 "$SECRET_FILE"
    echo "[OK] 已建立 root 專屬審批密鑰：$SECRET_FILE（0600 root:root）"
  else
    chown root:root "$SECRET_FILE"
    chmod 0600 "$SECRET_FILE"
  fi

  # 建立 root 專屬設定檔（0600 root:root），所有外部轉接器與推播預設停用
  local web_bool="false"
  [ "$enable_web" = 1 ] && web_bool="true"
  if [ ! -f "$JSON_CONF" ]; then
    (
      umask 077
      cat > "$JSON_CONF" <<JSONEOF
{
  "adapters": {
    "send_external": {
      "enabled": false,
      "type": "webhook",
      "url": "",
      "allowed_hosts": [],
      "headers": {},
      "timeout": 10
    },
    "spend": {
      "enabled": false,
      "type": "webhook",
      "url": "",
      "allowed_hosts": [],
      "headers": {},
      "timeout": 10,
      "currency": "USD",
      "allowed_currencies": ["USD", "TWD"],
      "per_action_cap": 50,
      "daily_cap": 100
    },
    "publish": {
      "enabled": false,
      "type": "webhook",
      "url": "",
      "allowed_hosts": [],
      "headers": {},
      "timeout": 10
    }
  },
  "approval": {
    "timeout_seconds": 120,
    "approver_name": "owner"
  },
  "approval_web": {
    "enabled": $web_bool,
    "host": "127.0.0.1",
    "port": $web_port,
    "secret_file": "$SECRET_FILE"
  },
  "push": {
    "enabled": false,
    "type": "ntfy",
    "url": "https://ntfy.sh",
    "topic": "",
    "approval_url": "http://127.0.0.1:$web_port/"
  },
  "source_verification": {
    "use_proxy": true,
    "http_proxy": "",
    "https_proxy": "",
    "no_proxy": "",
    "max_redirects": 0
  }
}
JSONEOF
    )
    chown root:root "$JSON_CONF"
    chmod 0600 "$JSON_CONF"
    echo "[OK] 已建立 root 專屬設定檔：$JSON_CONF（0600 root:root；外部轉接器預設停用）"
  else
    chown root:root "$JSON_CONF"
    chmod 0600 "$JSON_CONF"
    if [ "$enable_web" = 1 ]; then
      python3 -c 'import json,sys; p=sys.argv[1]; port=int(sys.argv[2]); d=json.load(open(p)); d.setdefault("approval_web",{})["enabled"]=True; d["approval_web"]["port"]=port; open(p,"w").write(json.dumps(d,indent=2,ensure_ascii=False)+"\n")' "$JSON_CONF" "$web_port"
      chown root:root "$JSON_CONF"
      chmod 0600 "$JSON_CONF"
    fi
  fi

  cat > /usr/local/bin/aigate-start <<'EOF'
#!/bin/sh
# 依 /etc/aigate/gate.conf 啟動 AI憲法閘門（須由 root 執行）
set -eu
[ "$(id -u)" = 0 ] || { echo "請以 root 執行：sudo aigate-start"; exit 1; }
GATE_SCRIPT=/opt/aigate/gate_plus.py
[ -f /etc/aigate/gate.conf ] && . /etc/aigate/gate.conf
install -d -o aigate -g gatesock -m 2750 /run/aigate
if [ -f /etc/aigate/config.json ]; then
  exec python3 -u -B "$GATE_SCRIPT" /srv/aigate/protected /srv/aigate/log /run/aigate/gate.sock --config /etc/aigate/config.json
fi
exec python3 -u -B "$GATE_SCRIPT" /srv/aigate/protected /srv/aigate/log /run/aigate/gate.sock
EOF
  chown root:root /usr/local/bin/aigate-start
  chmod 0755 /usr/local/bin/aigate-start
  echo "[OK] 已安裝 /opt/aigate/mcp_gate.py 與 /usr/local/bin/aigate-start（模式：$mode）"

  echo "== 3/4 設定 MCP 最小權限 sudoers 規則 =="
  if [ "$no_sudoers" = 1 ]; then
    echo "[SKIP] 依 --no-sudoers 略過 /etc/sudoers.d/aigate-mcp。"
  elif [ "$mcp_user_explicit" = 1 ]; then
    install_sudoers_rule "$mcp_user"
  elif [ -n "$mcp_user" ] && [ "$mcp_user" != "root" ]; then
    install_sudoers_rule "$mcp_user"
  else
    echo "[NOTE] 未偵測到非 root 的 SUDO_USER，略過建立 $SUDOERS_FILE。"
    echo "       若要讓一般桌面使用者從 Claude Desktop / Cursor 啟動 MCP，請補執行："
    echo "       sudo $REPO_DIR/install.sh install --gate $mode --mcp-user <你的使用者名稱>"
  fi

  echo "== 4/4 完成 =="
  if [ "$mode" = "gate" ]; then
    echo
    print_gate_warning
  fi
  echo
  echo "下一步："
  echo "  1. 在專用終端機啟動閘門（批准高風險行動都在這個視窗進行）："
  echo "     sudo aigate-start"
  echo "  2. 執行自我檢查："
  echo "     sudo $REPO_DIR/install.sh doctor"
  echo "  3. 將以下 MCP 設定貼入你的 AI 工具："
  echo
  cmd_mcp_config --gate "$mode"
}

cmd_doctor() {
  require_linux_root "doctor"
  local mcp_user=""
  local sock="$DEFAULT_SOCK"
  local require_running=0

  while [ $# -gt 0 ]; do
    case "$1" in
      --mcp-user) mcp_user="${2:-}"; shift 2 ;;
      --socket) sock="${2:-}"; shift 2 ;;
      --require-running) require_running=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) echo "未知選項：$1" >&2; exit 1 ;;
    esac
  done

  local P=0 F=0 W=0
  pass() { P=$((P+1)); echo "PASS $1"; }
  fail() { F=$((F+1)); echo "FAIL $1"; }
  warn() { W=$((W+1)); echo "WARN $1"; }

  echo "===== Messiahs Doctor 自我檢查 ====="

  # 1. 帳號與群組隔離
  local u sh st
  for u in aigate aiagent; do
    if ! id "$u" >/dev/null 2>&1; then
      fail "帳號 $u 不存在"
      continue
    fi
    sh="$(getent passwd "$u" | cut -d: -f7)"
    st="$(passwd -S "$u" | awk '{print $2}')"
    case "$sh" in *nologin|*false) pass "$u shell 為 nologin" ;; *) fail "$u shell 不是 nologin（$sh）" ;; esac
    case "$st" in L|LK) pass "$u 密碼已鎖住" ;; *) fail "$u 密碼未鎖住（$st）" ;; esac
    if id -nG "$u" | tr ' ' '\n' | grep -qxE 'root|sudo|wheel|admin|adm|docker|lxd'; then
      fail "$u 在高權限群組"
    else
      pass "$u 不在高權限群組"
    fi
  done
  if id aiagent >/dev/null 2>&1 && id -nG aiagent | tr ' ' '\n' | grep -qx aigate; then
    fail "aiagent 在 aigate 群組"
  else
    pass "aiagent 不在 aigate 群組"
  fi

  # 2. 代碼與啟動器權限
  local bad_owner=0 p
  for p in /opt/aigate /opt/aigate/gate.py /opt/aigate/gate_plus.py /opt/aigate/gate_strict.py /opt/aigate/adapters.py /opt/aigate/approval_web.py /opt/aigate/mcp_gate.py /usr/local/bin/ai-run; do
    if [ ! -e "$p" ] || [ "$(stat -c '%U:%G' "$p")" != "root:root" ]; then
      bad_owner=1
    fi
  done
  [ "$bad_owner" = 0 ] && pass "/opt/aigate 檔案與 /usr/local/bin/ai-run 存在且歸 root:root" || fail "/opt/aigate 檔案或 /usr/local/bin/ai-run 缺漏或非 root:root"

  if runuser -u aiagent -- test -w /opt/aigate/gate.py || runuser -u aigate -- test -w /opt/aigate/gate.py || runuser -u aiagent -- test -w /opt/aigate/mcp_gate.py; then
    fail "aiagent 或 aigate 可寫入 /opt/aigate 內的程式"
  else
    pass "aiagent 與 aigate 均不可寫入 /opt/aigate 內的程式"
  fi

  # 2b. root 專屬設定檔與審批密鑰權限
  local cfg_ok=1
  for p in "$JSON_CONF" "$SECRET_FILE"; do
    [ -f "$p" ] && [ ! -L "$p" ] && [ "$(stat -c '%U:%G %a' "$p")" = "root:root 600" ] || cfg_ok=0
  done
  if [ "$cfg_ok" = 1 ]; then
    pass "$JSON_CONF 與 $SECRET_FILE 權限正確（root:root 600）"
  else
    fail "$JSON_CONF 或 $SECRET_FILE 缺漏或權限不符 root:root 600"
  fi
  if runuser -u aiagent -- test -r "$JSON_CONF" || runuser -u aigate -- test -r "$JSON_CONF" \
     || runuser -u aiagent -- test -r "$SECRET_FILE" || runuser -u aigate -- test -r "$SECRET_FILE"; then
    fail "aiagent 或 aigate 能讀取 $JSON_CONF 或 $SECRET_FILE"
  else
    pass "aiagent 與 aigate 皆無法讀取 $JSON_CONF 與 $SECRET_FILE"
  fi
  if [ -f "$JSON_CONF" ] && python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert isinstance(d, dict)' "$JSON_CONF" 2>/dev/null; then
    pass "$JSON_CONF JSON 格式驗證通過"
  else
    fail "$JSON_CONF JSON 格式無效"
  fi

  # 3. root 專用紀錄與金鑰權限
  local log_ok=1
  for p in /srv/aigate/log /srv/aigate/log/key /srv/aigate/log/log.jsonl; do
    [ -e "$p" ] || { log_ok=0; continue; }
    [ "$(stat -c '%U:%G' "$p")" = "root:root" ] || log_ok=0
  done
  [ "$(stat -c '%a' /srv/aigate/log 2>/dev/null || echo 0)" = "700" ] || log_ok=0
  [ "$(stat -c '%a' /srv/aigate/log/key 2>/dev/null || echo 0)" = "600" ] || log_ok=0
  [ "$(stat -c '%a' /srv/aigate/log/log.jsonl 2>/dev/null || echo 0)" = "600" ] || log_ok=0
  if [ "$log_ok" = 1 ]; then
    pass "/srv/aigate/log（700）、key（600）、log.jsonl（600）皆歸 root:root"
  else
    fail "/srv/aigate/log 或 key/log.jsonl 權限／所有權不符 root 專用要求"
  fi

  if lsattr -d /srv/aigate/log 2>/dev/null | awk '{print $1}' | grep -q 'a' \
     && lsattr /srv/aigate/log/log.jsonl 2>/dev/null | awk '{print $1}' | grep -q 'a'; then
    pass "/srv/aigate/log 與 log.jsonl 已設為只能附加（chattr +a）"
  else
    fail "/srv/aigate/log 或 log.jsonl 未設 chattr +a"
  fi

  if runuser -u aiagent -- test -r /srv/aigate/log/log.jsonl || runuser -u aigate -- test -r /srv/aigate/log/log.jsonl \
     || runuser -u aiagent -- test -r /srv/aigate/log/key || runuser -u aigate -- test -r /srv/aigate/log/key; then
    fail "aiagent 或 aigate 能讀取 log.jsonl 或 key"
  else
    pass "aiagent 與 aigate 皆無法讀取 log.jsonl 與 key"
  fi

  # 4. setuid/setgid ACL 檢查
  local suid_bad=0 suid_cnt=0 b
  while IFS= read -r b; do
    [ -f "$b" ] || continue
    suid_cnt=$((suid_cnt+1))
    ans=$(runuser -u aiagent -- python3 -c 'import os,sys; print("yes" if os.access(sys.argv[1], os.X_OK) else "no")' "$b" 2>/dev/null || true)
    if [ "$ans" != "no" ]; then
      suid_bad=$((suid_bad+1))
    fi
  done < <(find / -xdev \( -perm -4000 -o -perm -2000 \) -type f 2>/dev/null)
  if [ "$suid_bad" = 0 ]; then
    pass "aiagent 無法執行任何 setuid/setgid 程式（已檢查 $suid_cnt 個）"
  else
    fail "仍有 $suid_bad 個 setuid/setgid 程式可被 aiagent 執行（請重跑 sudo ./install.sh install）"
  fi

  # 5. 系統稽核 auditd
  if command -v auditctl >/dev/null 2>&1 && auditctl -s 2>/dev/null | grep -qE '^enabled [12]$'; then
    local ak_bad=0 k
    for k in aiagent aigate gatefiles gatelog identity; do
      auditctl -l 2>/dev/null | grep -q "key=$k\|-k $k" || ak_bad=1
    done
    [ "$ak_bad" = 0 ] && pass "auditd 已啟用且 5 組稽核規則已載入" || fail "auditd 規則不完整"
  else
    fail "auditd 未啟用或無法連線"
  fi

  # 6. sudoers 驗證
  local iso_sudo=0
  for u in aigate aiagent; do
    if command -v sudo >/dev/null 2>&1 && sudo -n -l -U "$u" 2>/dev/null | grep -q "may run"; then
      iso_sudo=1
    fi
  done
  [ "$iso_sudo" = 0 ] && pass "aigate 與 aiagent 均無 sudo 權限" || fail "aigate 或 aiagent 擁有 sudo 權限"

  if [ -f "$SUDOERS_FILE" ]; then
    if [ "$(stat -c '%U:%G %a' "$SUDOERS_FILE")" = "root:root 440" ] && visudo -cf "$SUDOERS_FILE" >/dev/null 2>&1; then
      pass "$SUDOERS_FILE 權限正確（root:root 440）且通過 visudo -cf 驗證"
    else
      fail "$SUDOERS_FILE 權限不符或 visudo -cf 驗證失敗"
    fi
    if [ -z "$mcp_user" ]; then
      mcp_user="$(grep -v '^[[:space:]]*#' "$SUDOERS_FILE" | awk 'NF{print $1; exit}')"
    fi
  else
    warn "未建立 $SUDOERS_FILE（若桌面使用者要從 MCP 用戶端啟動，請加 --mcp-user 重新安裝）"
  fi

  # 7. MCP initialize + tools/list 實測（經 ai-run，不寫入 log.jsonl）
  local mcp_req mcp_out
  mcp_req='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"doctor","version":"1"}}}'$'\n''{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'$'\n'
  if mcp_out="$(printf '%s' "$mcp_req" | /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py 2>/dev/null)" \
     && printf '%s\n' "$mcp_out" | grep -q '"serverInfo"' \
     && printf '%s\n' "$mcp_out" | grep -q '"tools"'; then
    pass "MCP 伺服器經 ai-run 實測 initialize 與 tools/list 通過"
  else
    fail "MCP 伺服器經 ai-run 實測 initialize / tools/list 失敗"
  fi

  if [ -n "$mcp_user" ] && id "$mcp_user" >/dev/null 2>&1 && [ -f "$SUDOERS_FILE" ]; then
    if mcp_out="$(printf '%s' "$mcp_req" | runuser -u "$mcp_user" -- sudo -n /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py 2>/dev/null)" \
       && printf '%s\n' "$mcp_out" | grep -q '"serverInfo"' \
       && printf '%s\n' "$mcp_out" | grep -q '"tools"'; then
      pass "非 root 使用者 $mcp_user 經 sudo -n 啟動 MCP 並通過 initialize / tools/list"
    else
      fail "非 root 使用者 $mcp_user 經 sudo -n 啟動 MCP 失敗"
    fi
  fi

  # 8. 閘門 socket / 服務就緒狀態
  if [ -S "$sock" ] && pgrep -f "/opt/aigate/gate" >/dev/null 2>&1; then
    pass "閘門程序執行中且 socket $sock 已就緒"
  elif [ "$require_running" = 1 ]; then
    fail "閘門尚未啟動或找不到 socket $sock（啟動指令：sudo aigate-start）"
  else
    warn "閘門目前未執行（這在剛安裝完是正常的；請在專用終端機執行：sudo aigate-start）"
  fi


  # 8b. Cloudflare Tunnel 啟用時，審批頁仍只監聽本機
  local tunnel_on=0
  if [ -f "$CONF_DIR/cloudflare-tunnel.enabled" ] || pgrep -x cloudflared >/dev/null 2>&1; then
    tunnel_on=1
  fi
  if [ "$tunnel_on" = 1 ]; then
    local web_host web_port listen_bad=0 listeners
    web_host="$(python3 -c 'import json,sys; print((json.load(open(sys.argv[1])).get("approval_web") or {}).get("host", "127.0.0.1"))' "$JSON_CONF" 2>/dev/null || echo "")"
    web_port="$(python3 -c 'import json,sys; print(int((json.load(open(sys.argv[1])).get("approval_web") or {}).get("port", 8787)))' "$JSON_CONF" 2>/dev/null || echo 8787)"
    case "$web_host" in
      127.0.0.1|localhost|::1) ;;
      *) listen_bad=1 ;;
    esac
    if command -v ss >/dev/null 2>&1; then
      listeners="$(ss -ltnH 2>/dev/null | awk -v p=":$web_port" '$4 ~ p"$" {print $4}')"
      if [ -n "$listeners" ] && printf '%s\n' "$listeners" | grep -vqE '^(127\.0\.0\.1|\[::1\]):'; then
        listen_bad=1
      fi
    fi
    if [ "$listen_bad" = 0 ]; then
      pass "Cloudflare Tunnel 已標記或 cloudflared 執行中，審批頁仍只綁定本機（$web_host:$web_port）"
    else
      fail "Cloudflare Tunnel 啟用時，審批頁必須只監聽 127.0.0.1（目前 host=$web_host）"
    fi
  fi
  echo "DOCTOR SUMMARY pass=$P warn=$W fail=$F"
  [ "$F" = 0 ]
}

cmd_uninstall() {
  require_linux_root "uninstall"
  local yes=0 purge=0
  while [ $# -gt 0 ]; do
    case "$1" in
      -y|--yes) yes=1; shift ;;
      --purge-data) purge=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) echo "未知選項：$1" >&2; exit 1 ;;
    esac
  done

  if [ "$yes" != 1 ]; then
    echo "即將移除 Messiahs 安裝檔案：$SUDOERS_FILE、/usr/local/bin/ai-run、/usr/local/bin/aigate-start、/opt/aigate、/etc/aigate、/etc/tmpfiles.d/aigate.conf、/etc/audit/rules.d/aigate.rules"
    if [ "$purge" = 1 ]; then
      echo "[注意] 同時會移除 /srv/aigate（含違規紀錄與受保護資料夾）與 /run/aigate。"
    else
      echo "預設保留 /srv/aigate 與系統帳號（aigate、aiagent）。"
    fi
    printf "確定要繼續嗎？[y/N] "
    read -r ans || true
    case "$ans" in y|Y|yes|YES) ;; *) echo "已取消。"; exit 0 ;; esac
  fi

  pkill -f "python3.* /opt/aigate/gate" 2>/dev/null || true
  sleep 1

  if [ -f "$SUDOERS_FILE" ]; then
    rm -f "$SUDOERS_FILE"
    if command -v visudo >/dev/null 2>&1; then
      visudo -c >/dev/null 2>&1 || echo "[WARN] visudo -c 回報錯誤，請檢查 /etc/sudoers"
    fi
    echo "[OK] 已移除 $SUDOERS_FILE"
  fi

  rm -f /usr/local/bin/ai-run /usr/local/bin/aigate-start /etc/tmpfiles.d/aigate.conf /etc/audit/rules.d/aigate.rules
  rm -rf /opt/aigate "$CONF_DIR"
  echo "[OK] 已移除 /opt/aigate、/etc/aigate、/usr/local/bin/ai-run、/usr/local/bin/aigate-start"

  if [ "$purge" = 1 ]; then
    if [ -d /srv/aigate/log ]; then
      chattr -a /srv/aigate/log /srv/aigate/log/log.jsonl 2>/dev/null || true
    fi
    rm -rf /srv/aigate /run/aigate
    echo "[OK] 已清除 /srv/aigate 與 /run/aigate"
  else
    echo "[NOTE] 已保留 /srv/aigate（受保護資料與紀錄）。若需徹底清除，請加 --purge-data。"
  fi
  echo "[NOTE] 若 auditd 規則已鎖定（-e 2），需重新開機才會解除目前記憶體中的規則（若要重新安裝也請先重開機）；aigate／aiagent 帳號亦保留未刪。"
}

CONTROL_FILE="$CONF_DIR/approval.control"

gate_running() {
  pgrep -f "python3.* /opt/aigate/gate(_plus|_strict)?\.py" >/dev/null 2>&1
}

# 寫入 root 專屬控制檔（0600），交給執行中的閘門處理，並等待閘門讀取
send_approval_control() {
  local action="$1" i
  rm -f "$CONTROL_FILE"
  ( umask 077 && printf '%s\n' "$action" > "$CONTROL_FILE" )
  chown root:root "$CONTROL_FILE"
  chmod 0600 "$CONTROL_FILE"
  for i in $(seq 1 50); do
    [ -e "$CONTROL_FILE" ] || return 0
    sleep 0.2
  done
  rm -f "$CONTROL_FILE"
  echo "錯誤：閘門在 10 秒內沒有處理控制指令，請確認閘門是否正常執行，或改在閘門終端機操作。" >&2
  return 1
}

write_new_secret() {
  local tmp="$CONF_DIR/.approval.secret.tmp.$"
  ( umask 077 && python3 -c 'import secrets; print(secrets.token_urlsafe(24))' > "$tmp" )
  chown root:root "$tmp"
  chmod 0600 "$tmp"
  mv -f "$tmp" "$SECRET_FILE"
}

cmd_rotate_approval_secret() {
  require_linux_root "rotate-approval-secret"
  install -d -o root -g root -m 0755 "$CONF_DIR"
  if gate_running; then
    send_approval_control rotate || exit 1
    echo "[OK] 已請執行中的閘門輪替審批密鑰（舊密鑰、舊工作階段與舊權杖失效；待審批請求作廢並視為拒絕，已記入閘門紀錄）。"
  else
    write_new_secret
    if [ -f "$JSON_CONF" ] && grep -q '"secret_hash"' "$JSON_CONF"; then
      python3 -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); w=d.get("approval_web") or {}; w.pop("secret_hash", None); w["secret_file"]=sys.argv[2]; d["approval_web"]=w; open(p,"w").write(json.dumps(d,indent=2,ensure_ascii=False)+"\n")' "$JSON_CONF" "$SECRET_FILE"
      chown root:root "$JSON_CONF"; chmod 0600 "$JSON_CONF"
    fi
    echo "[OK] 閘門未執行，已直接更換審批密鑰（目前沒有待審批請求）。"
  fi
  echo "     新密鑰未印出；請以 root 查看：sudo cat $SECRET_FILE"
}

cmd_disable_web_approval() {
  require_linux_root "disable-web-approval"
  install -d -o root -g root -m 0755 "$CONF_DIR"
  if gate_running; then
    send_approval_control disable || exit 1
    echo "[OK] 已請執行中的閘門停用網頁／手機審批（待審批請求作廢並視為拒絕，已記入閘門紀錄）。"
  else
    if [ -f "$JSON_CONF" ]; then
      python3 -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d.setdefault("approval_web",{})["enabled"]=False; open(p,"w").write(json.dumps(d,indent=2,ensure_ascii=False)+"\n")' "$JSON_CONF"
      chown root:root "$JSON_CONF"; chmod 0600 "$JSON_CONF"
    fi
    echo "[OK] 閘門未執行，已在設定檔停用網頁／手機審批（目前沒有待審批請求）。"
  fi
  echo "     終端機審批不受影響。重新啟用：sudo $REPO_DIR/install.sh install --enable-web-approval"
}

cmd_remote_approval() {
  local method="cloudflare"
  while [ $# -gt 0 ]; do
    case "$1" in
      --method) method="${2:-}"; shift 2 ;;
      -h|--help) usage; exit 0 ;;
      *) echo "未知選項：$1" >&2; exit 1 ;;
    esac
  done
  case "$method" in cloudflare|tailscale|all) ;; *) echo "錯誤：--method 只能是 cloudflare、tailscale 或 all" >&2; exit 1 ;; esac
  if [ "$method" = tailscale ]; then
    cat <<'EOF'
Tailscale 只作為附註，不是建議做法。建議改用：
  ./install.sh cloudflare-tunnel --hostname <你的主機名稱>
若仍要在自己的 tailnet 內使用，請用 tailscale serve 轉到 127.0.0.1 的審批頁，不要用會公開到網際網路的 tailscale funnel。
審批仍須輸入 root 專屬審批密鑰。本指令不會登入或修改 Tailscale 帳號。
EOF
    return 0
  fi
  cmd_cloudflare_tunnel --hostname "<你的主機名稱>"
}

valid_hostname() {
  local h="$1"
  [[ "$h" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$ ]]
}

cmd_cloudflare_tunnel() {
  local host="" mark=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --hostname) host="${2:-}"; shift 2 ;;
      --mark) mark=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) echo "未知選項：$1" >&2; exit 1 ;;
    esac
  done
  [ -n "$host" ] || { echo "用法：./install.sh cloudflare-tunnel --hostname <你的主機名稱> [--mark]" >&2; exit 1; }
  if [ "$host" != "<你的主機名稱>" ] && ! valid_hostname "$host"; then
    echo "錯誤：主機名稱格式不正確：$host" >&2
    exit 1
  fi
  local port=8787
  if [ -f "$JSON_CONF" ] && command -v python3 >/dev/null 2>&1; then
    port="$(python3 -c 'import json,sys; print(int((json.load(open(sys.argv[1])).get("approval_web") or {}).get("port", 8787)))' "$JSON_CONF" 2>/dev/null || echo 8787)"
  fi
  cat <<EOF
===== 建議做法：Cloudflare Tunnel + Cloudflare Access =====
審批頁預設只監聽 127.0.0.1:$port。用遠端管理、以權杖執行的 cloudflared 通道，
把本機審批頁發布到你自己的主機名稱，並在前面加上 Cloudflare Access。
Access 是外層；通過 Access 之後，仍須輸入 root 專屬審批密鑰，並使用該筆請求的一次性權杖。
本指令只印出說明，不會登入或修改你的 Cloudflare 帳號，也不會讀取環境變數裡的 API 權杖。
帳號設定由你自己完成。通道權杖不要寫進 repo、紀錄或聊天。

文件（請以官方文件為準）：
  Cloudflare One：https://developers.cloudflare.com/cloudflare-one/
  建立通道與發布應用：https://developers.cloudflare.com/tunnel/get-started/
  通道權杖：https://developers.cloudflare.com/tunnel/reference/tunnel-tokens/
  Access 自架應用：https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/
  可重複使用的 Access 政策：https://developers.cloudflare.com/cloudflare-one/access-controls/policies/policy-management/
  One-time PIN：https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/one-time-pin/

事前準備（root）：
  1. 啟用網頁審批：sudo ./install.sh install --enable-web-approval
  2. 確認 /etc/aigate/config.json 的 approval_web.host 是 127.0.0.1
  3. 在專用終端機啟動閘門：sudo aigate-start
  4. 查看審批密鑰：sudo cat /etc/aigate/approval.secret

通道（由你在 Cloudflare 儀表板完成）：
  1. 儀表板前往 Networking > Tunnels，選 Create Tunnel，建立遠端管理的通道。
  2. 在該通道 Overview 的 Tunnel token 卡片複製權杖。權杖等同通道的執行憑證，不要外流。
  3. 在 Routes 選 Add route，再選 Published application。
     Hostname 填 $host
     Service URL 填 http://127.0.0.1:$port
  4. 在閘門所在機器依官方文件安裝 cloudflared，再由你自己安裝服務：
       sudo cloudflared service install <TUNNEL_TOKEN>
     把 <TUNNEL_TOKEN> 換成你複製的權杖。本腳本不會替你執行這一步。

Access（由你在 Cloudflare 儀表板完成）：
  1. 若尚未啟用 One-time PIN：Zero Trust > Integrations > Identity providers，加入 One-time PIN。
  2. Zero Trust > Access controls > Policies，選 Add a policy，建立可重複使用的政策：
       Action：Allow
       Include：Emails，只填你自己的 email
  3. Zero Trust > Access controls > Applications，選 Create new application，
     再選 Self-hosted and private，然後 Add public hostname，網域選 $host。
     套用上面那條只允許你自己 email 的可重複使用 Allow 政策。
     登入方式只開 One-time PIN。
  4. 手機開啟 https://$host/ ，先完成 Access 的 One-time PIN，再輸入 root 專屬審批密鑰。

檢查：
  sudo ./install.sh cloudflare-tunnel --hostname $host --mark
  sudo ./install.sh doctor
  doctor 在標記存在或 cloudflared 正在執行時，會檢查審批頁是否仍只監聽 127.0.0.1。

附註：Tailscale serve 可以在自己的 tailnet 內轉送本機審批頁，但不是建議做法。不要使用 tailscale funnel。
EOF
  if [ "$mark" = 1 ]; then
    [ "$(id -u)" = 0 ] || { echo "錯誤：--mark 需要 root" >&2; exit 1; }
    install -d -o root -g root -m 700 "$CONF_DIR"
    umask 077
    printf '%s\n' "$host" > "$CONF_DIR/cloudflare-tunnel.enabled"
    chown root:root "$CONF_DIR/cloudflare-tunnel.enabled"
    chmod 600 "$CONF_DIR/cloudflare-tunnel.enabled"
    echo "[OK] 已寫入 $CONF_DIR/cloudflare-tunnel.enabled（只供 doctor 檢查，不含通道權杖）。"
  fi
}

sub="${1:-}"
case "$sub" in
  install)    shift; cmd_install "$@" ;;
  doctor)     shift; cmd_doctor "$@" ;;
  mcp-config) shift; cmd_mcp_config "$@" ;;
  uninstall)  shift; cmd_uninstall "$@" ;;
  rotate-approval-secret) shift; cmd_rotate_approval_secret "$@" ;;
  disable-web-approval)   shift; cmd_disable_web_approval "$@" ;;
  remote-approval)        shift; cmd_remote_approval "$@" ;;
  cloudflare-tunnel)      shift; cmd_cloudflare_tunnel "$@" ;;
  verify-checksums)       shift; exec bash "$REPO_DIR/demo/verify-checksums.sh" "$@" ;;
  -h|--help|"") usage; [ -n "$sub" ] && exit 0 || exit 1 ;;
  *) echo "未知子指令：$sub" >&2; usage; exit 1 ;;
esac
