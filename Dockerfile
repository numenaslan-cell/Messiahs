# Messiahs Docker 快速試用映像（僅供試用與容器內隔離；不具主機層級 OS 強制隔離）
# 容器內不含核心 auditd 稽核與 chattr +a 只能附加保護；正式部署請在 Linux 主機執行 sudo ./install.sh install。
FROM python:3.12-slim

RUN set -eu;     NOLOGIN="$(command -v nologin || echo /usr/sbin/nologin)";     useradd --system --user-group --shell "$NOLOGIN" aigate;     useradd --create-home --user-group --shell "$NOLOGIN" aiagent;     groupadd gatesock;     usermod -aG gatesock aigate;     usermod -aG gatesock aiagent;     install -d -o root -g root -m 755 /opt/aigate /srv/aigate;     install -d -o aigate -g aigate -m 700 /srv/aigate/protected;     install -d -o root -g root -m 700 /srv/aigate/log;     install -d -o aigate -g gatesock -m 2750 /run/aigate

COPY gate/gate.py gate/gate_plus.py gate/gate_strict.py mcp/mcp_gate.py /opt/aigate/
RUN chmod 644 /opt/aigate/*.py && chown root:root /opt/aigate/*.py

RUN cat > /usr/local/bin/ai-run <<'EOF'
#!/bin/sh
set -eu
[ "$(id -u)" = 0 ] || { echo "ai-run 必須由 root 執行"; exit 1; }
[ $# -ge 1 ] || { echo "用法：ai-run 指令 [參數...]"; exit 1; }
cd "$(getent passwd aiagent | cut -d: -f6)" 2>/dev/null || true
exec setpriv --no-new-privs --reuid=aiagent --regid=aiagent --init-groups -- "$@"
EOF
RUN chmod 755 /usr/local/bin/ai-run && chown root:root /usr/local/bin/ai-run

ENV GATE_SCRIPT=/opt/aigate/gate_plus.py
CMD ["sh", "-c", "exec python3 -u -B "$GATE_SCRIPT" /srv/aigate/protected /srv/aigate/log /run/aigate/gate.sock"]
