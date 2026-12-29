#!/bin/sh
# 第二十條：aiagent 帳號預設斷網，只放行列出的 IP／網段。需 nftables 與 acl，以 root 執行。
# 用法：sh egress.sh [允許的IP或網段 ...]    檢查：sh egress.sh --check    移除：sh egress.sh --remove
# 開機自動套用：sudo ./install.sh enable-egress [允許的IP或網段 ...]（或 install --enable-egress），
# 由 root 擁有的 aigate-egress.service 在開機時以 --boot 讀 /etc/aigate/egress.allow 並套用。
# DNS 一律不放行，即使目的地在允許清單內：
#   1. nft 先擋 aiagent 送往 DNS／DoT／mDNS／LLMNR 等埠的封包（含 127.0.0.53、127.0.0.54、::1），再套允許清單。
#   2. 本機解析器（systemd-resolved、nscd、avahi、sssd 等）會用自己的帳號代查，nft 依 uid 擋不到，
#      所以用 ACL 禁止 aiagent 連它們的 Unix socket，並用 D-Bus 政策禁止 aiagent 呼叫系統匯流排上的服務。
#   3. nsswitch.conf 的 hosts 若有不認得的解析模組，或套用後自我檢查不過，就回報失敗（規則保留，不放寬）。
# 只限制 aiagent；閘門（root）與 aigate 的查證、Webhook 不受影響。
#   4. 另關閉其他可能代為連外或轉送的本機 socket：ssh 本機轉接、postfix 投遞、systemd-networkd 與 hostnamed 的
#      varlink、snapd、cups、tor、cloud-init 等。清單內的 socket 不存在就略過。
# 限制：/etc/hosts 與本機名稱仍查得到（不會送出主機）；允許清單內的主機若在其他埠提供 DNS 或轉送，仍可能外帶。
# 不關閉的系統 socket：journald（/dev/log、stdout）、systemd notify、uuidd、userdb、credentials、managed-oom。
#   這些是一般程式運作所需或只在本機處理；若部署者把 journal 轉送到遠端，寫進日誌的內容會跟著送出。
#   抽象命名空間的 Unix socket（@ 開頭）無法用 ACL 限制。清單以外的本機服務不在涵蓋範圍。
# 實測範圍見 README：Debian 13 上的 systemd-resolved、dbus-daemon、ssh-unix-local、networkd、hostnamed；
#   其餘項目只以模擬 socket 驗證封鎖機制，沒有接真正的服務實測。
set -eu
[ "$(id -u)" = 0 ] || { echo "須以 root 執行" >&2; exit 1; }
command -v nft >/dev/null || { echo "找不到 nft，未設定任何規則" >&2; exit 1; }
uid=$(id -u aiagent)
DNS_PORTS="53, 853, 5353, 5355, 953, 137"
DBUS_CONF=/etc/dbus-1/system.d/aigate-egress.conf
DROPIN_NAME=aigate-egress.conf
ALLOW_FILE=/etc/aigate/egress.allow
# 會代查名稱或代為連外的本機服務：服務名稱:socket 路徑樣式（服務名稱為 - 表示不加 drop-in）
RESOLVERS="systemd-resolved:/run/systemd/resolve/io.systemd.*
systemd-machined:/run/systemd/machine/io.systemd.*
nscd:/run/nscd/socket
unscd:/run/nscd/socket
avahi-daemon:/run/avahi-daemon/socket
sssd:/var/lib/sss/pipes/nss
sssd-nss:/var/lib/sss/pipes/nss
unbound:/run/unbound.ctl
unbound:/run/unbound/*.ctl
winbind:/run/samba/winbindd/pipe
winbind:/run/winbindd/pipe
connman:/run/connman/*
iwd:/run/iwd/*
systemd-networkd:/run/systemd/netif/io.systemd.*
systemd-hostnamed:/run/systemd/io.systemd.Hostname
snapd:/run/snapd*.socket
cups:/run/cups/cups.sock
postfix:/var/spool/postfix/public/*
postfix@-:/var/spool/postfix/public/*
tor:/run/tor/*
tor@default:/run/tor/*
cloud-init-main:/run/cloud-init/share/*
-:/run/ssh-unix-local/socket
-:/run/dnsmasq/*.sock
-:/run/dnsmasq/*.ctl
-:/run/systemd/resolve/*.sock
-:/run/varlink/registry/io.systemd.Resolve*
-:/run/varlink/registry/io.systemd.Network*"

resolver_socks() {
  echo "$RESOLVERS" | while IFS=: read -r _ pat; do
    for s in $pat; do
      if [ -S "$s" ] && [ ! -L "$s" ]; then echo "$s"; fi
    done
  done | sort -u
}
has_systemd() { command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; }
has_dbus() { [ -S /run/dbus/system_bus_socket ]; }
reload_dbus() {
  if has_systemd; then systemctl reload dbus >/dev/null 2>&1 && return 0; fi
  [ -f /run/dbus/pid ] && kill -HUP "$(cat /run/dbus/pid)" 2>/dev/null
}
as_ai() { runuser -u aiagent -- "$@"; }

# nsswitch 的 hosts：只接受已知模組（本機專用，或已由上面兩層擋住的）
unknown_nss() {
  [ -f /etc/nsswitch.conf ] || return 0
  sed -n 's/^[[:space:]]*hosts:[[:space:]]*//p' /etc/nsswitch.conf | sed 's/#.*//; s/\[[^]]*\]//g' | tr ' \t' '\n\n' |
  while IFS= read -r m; do
    case $m in
      ""|files|myhostname|dns|resolve|mymachines|mdns|mdns4|mdns6|mdns_minimal|mdns4_minimal|mdns6_minimal|sss|winbind|wins) ;;
      *) echo "$m" ;;
    esac
  done
}

# 自我檢查：規則在、代查管道關著、aiagent 實際查不到名稱。任何一項不符回傳 1。
check_egress() {
  bad=0
  rules=$(nft list table inet aigate_egress 2>/dev/null) || { echo "斷網未啟用（沒有 aigate_egress 規則表）"; return 1; }
  echo "$rules" | grep -q 'aigate-dns-block' || { echo "缺少 DNS 封鎖規則"; bad=1; }
  echo "$rules" | grep -q "meta skuid $uid reject" || { echo "缺少 aiagent 預設拒絕規則"; bad=1; }
  socks=$(resolver_socks | tr '\n' ' ')
  if [ -n "$socks" ]; then   # 一次檢查全部；檢查程式本身失敗也算不通過
    # shellcheck disable=SC2086
    if ! open_socks=$(as_ai python3 -c 'import os,sys; print(" ".join(p for p in sys.argv[1:] if os.access(p, os.W_OK)))' $socks); then
      echo "無法檢查本機解析器 socket"; bad=1
    elif [ -n "$open_socks" ]; then
      echo "aiagent 仍可連本機解析器或代連服務 $open_socks"; bad=1
    fi
  fi
  if has_dbus && [ ! -f "$DBUS_CONF" ]; then echo "缺少 D-Bus 限制 $DBUS_CONF"; bad=1; fi
  m=$(unknown_nss | tr '\n' ' ')
  if [ -n "$m" ]; then echo "nsswitch.conf hosts 有未涵蓋的解析模組：$m"; bad=1; fi
  # 實測：以 aiagent 送 UDP 到本機 53 埠與外部 53 埠，必須被 nft 拒絕
  if ! as_ai python3 -c '
import errno, socket, sys
for host in ("127.0.0.53", "127.0.0.54", "127.0.0.1", "192.0.2.53"):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.sendto(b"", (host, 53))
    except OSError as e:
        if e.errno in (errno.EPERM, errno.EACCES, errno.ENETUNREACH, errno.EHOSTUNREACH):
            continue
    finally:
        s.close()
    sys.exit(1)'; then echo "aiagent 仍可送出 DNS 封包"; bad=1; fi
  # 實測：D-Bus 代查必須被拒
  if has_dbus && command -v busctl >/dev/null 2>&1 && busctl --system status org.freedesktop.resolve1 >/dev/null 2>&1; then
    if as_ai timeout 10 busctl --system call org.freedesktop.resolve1 /org/freedesktop/resolve1 \
         org.freedesktop.resolve1.Manager ResolveHostname isit 0 localhost 0 0 >/dev/null 2>&1; then
      echo "aiagent 仍可經 D-Bus 呼叫 systemd-resolved"; bad=1
    fi
  fi
  # 實測：名稱解析必須失敗（管道都關著時這個查詢不會送出）
  if [ "$bad" = 0 ] && as_ai timeout 10 getent hosts "aigate-egress-check-$$.example.com" >/dev/null 2>&1; then
    echo "aiagent 仍能解析外部名稱"; bad=1
  fi
  [ "$bad" = 0 ] || return 1
  echo "斷網已啟用：aiagent 預設拒絕連外，DNS 與本機代查管道已封鎖"
}

remove_ipc() {
  for s in $(resolver_socks); do setfacl -x u:aiagent "$s" 2>/dev/null || true; done
  if [ -f "$DBUS_CONF" ]; then rm -f "$DBUS_CONF"; reload_dbus || true; fi
  if has_systemd; then
    found=0
    for d in /run/systemd/system/*.service.d/"$DROPIN_NAME"; do
      [ -f "$d" ] || continue
      rm -f "$d"; rmdir "$(dirname "$d")" 2>/dev/null || true; found=1
    done
    [ "$found" = 0 ] || systemctl daemon-reload
  fi
}

case ${1:-} in
  --remove)
    rc=0
    nft delete table inet aigate_egress || rc=1
    remove_ipc
    exit "$rc" ;;
  --check) check_egress; exit $? ;;
  --boot)
    # 開機由 systemd 呼叫：允許清單只能來自 root 擁有、他人不可寫的檔案；不合格就不帶清單套用並回報失敗
    boot_bad=0; allow=""
    if [ -e "$ALLOW_FILE" ] || [ -L "$ALLOW_FILE" ]; then
      if [ -f "$ALLOW_FILE" ] && [ ! -L "$ALLOW_FILE" ] && [ "$(stat -c %u "$ALLOW_FILE")" = 0 ] \
         && [ -z "$(find "$ALLOW_FILE" -perm /022)" ]; then
        allow=$(tr '\n' ' ' < "$ALLOW_FILE")
      else
        boot_bad=1; echo "$ALLOW_FILE 不安全，改以空的允許清單套用" >&2
      fi
    fi
    BOOT=1
    set -f
    # shellcheck disable=SC2086
    set -- $allow
    set +f ;;
esac
BOOT=${BOOT:-0}
command -v setfacl >/dev/null || { echo "找不到 setfacl（acl），無法封鎖本機解析器，未設定任何規則" >&2; exit 1; }
# 只接受合法的 IP 或網段（字元先限縮，再用 ipaddress 驗證；拒絕 IPv6 scope 與主機位元不為 0 的網段）
if [ $# -gt 0 ] && ! python3 -c '
import ipaddress, re, sys
for a in sys.argv[1:]:
    try:
        if not re.fullmatch(r"[0-9a-fA-F:./]{2,49}", a):
            raise ValueError(a)
        ipaddress.ip_network(a, strict=True)
    except ValueError:
        print("不是 IP 或網段：" + a, file=sys.stderr); sys.exit(1)' "$@"; then
  [ "$BOOT" = 1 ] || exit 1
  boot_bad=1; set --; echo "允許清單不合法，改以空的允許清單套用" >&2
fi
{
  echo "table inet aigate_egress"; echo "delete table inet aigate_egress"
  echo "table inet aigate_egress {"
  echo "  chain out { type filter hook output priority 0; policy accept;"
  # DNS 封鎖放在允許清單之前：不論目的位址（含本機 stub 127.0.0.53/54、::1）一律拒絕
  echo "    meta skuid $uid meta l4proto { tcp, udp } th dport { $DNS_PORTS } reject comment \"aigate-dns-block\""
  echo "    meta skuid $uid ip daddr { 127.0.0.53, 127.0.0.54 } reject comment \"aigate-dns-stub\""
  for a in "$@"; do
    case $a in *:*) echo "    meta skuid $uid ip6 daddr $a accept";; *) echo "    meta skuid $uid ip daddr $a accept";; esac
  done
  echo "    meta skuid $uid reject"
  echo "  }"; echo "}"
} | nft -f -

# 本機解析器的 Unix socket：只對 aiagent 拿掉權限
for s in $(resolver_socks); do
  setfacl -m u:aiagent:--- "$s" || { echo "無法限制 $s，斷網不完整（nft 規則保留）" >&2; exit 1; }
done
# 服務重啟會重建 socket：加執行期 drop-in，重啟後自動補回 ACL
if has_systemd; then
  SETFACL=$(command -v setfacl)
  rm -f /run/systemd/system/*.service.d/"$DROPIN_NAME"
  echo "$RESOLVERS" | while IFS=: read -r svc pat; do
    [ "$svc" != - ] || continue
    systemctl cat "$svc.service" >/dev/null 2>&1 || continue
    d=/run/systemd/system/$svc.service.d
    mkdir -p "$d"
    [ -f "$d/$DROPIN_NAME" ] || printf '[Service]\n' > "$d/$DROPIN_NAME"
    printf 'ExecStartPost=+/bin/sh -c '"'"'for s in %s; do [ -S "$s" ] && [ ! -L "$s" ] && %s -m u:aiagent:--- "$s"; done; exit 0'"'"'\n' "$pat" "$SETFACL" >> "$d/$DROPIN_NAME"
  done
  systemctl daemon-reload
fi
# D-Bus：禁止 aiagent 呼叫系統匯流排上的任何服務（含 org.freedesktop.resolve1、org.freedesktop.Avahi）
if has_dbus || [ -d /etc/dbus-1/system.d ]; then
  mkdir -p /etc/dbus-1/system.d
  cat > "$DBUS_CONF" <<'EOF'
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<!-- 由 gate/egress.sh 寫入：aiagent 不得經系統匯流排請其他服務代查名稱 -->
<busconfig>
  <policy user="aiagent">
    <deny send_type="method_call"/>
    <deny send_type="signal"/>
    <deny own="*"/>
  </policy>
</busconfig>
EOF
  chmod 644 "$DBUS_CONF"
  if has_dbus; then
    reload_dbus || { echo "無法重新載入 D-Bus 設定，斷網不完整（nft 規則保留）" >&2; exit 1; }
    sleep 1
  fi
fi
check_egress || { echo "斷網自我檢查未通過（已套用的規則保留）" >&2; exit 1; }
if [ "$BOOT" = 1 ]; then
  [ "$boot_bad" = 0 ] || { echo "開機套用時允許清單有問題（已改為全部拒絕）" >&2; exit 1; }
  echo "已套用：aiagent 只能連到 ${*:-（無）}，DNS 不放行。開機時會自動套用。"
else
  echo "已套用：aiagent 只能連到 ${*:-（無）}，DNS 不放行。這次是手動套用；要在開機時自動套用請用 install.sh enable-egress。"
fi
