# Messiahs Docker 快速試用映像（僅供試用與容器內隔離；不具主機層級 OS 強制隔離）
# 容器內不含核心 auditd 稽核與 chattr +a 只能附加保護；正式部署請在 Linux 主機執行 sudo ./install.sh install。
# 閘門程序必須以 root 執行，才能維持 root 專屬紀錄、設定與審批密鑰；AI 指令由 ai-run 降權為 aiagent。
# 一鍵導覽試用：./try.sh
# 因此映像不改成非 root 使用者。基礎映像固定到 python:3.12-slim 的 digest。
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

RUN set -eu; \
    NOLOGIN="$(command -v nologin || echo /usr/sbin/nologin)"; \
    useradd --system --user-group --shell "$NOLOGIN" aigate; \
    useradd --create-home --user-group --shell "$NOLOGIN" aiagent; \
    groupadd gatesock; \
    usermod -aG gatesock aigate; \
    usermod -aG gatesock aiagent; \
    install -d -o root -g root -m 755 /opt/aigate /srv/aigate /etc/aigate; \
    install -d -o aigate -g aigate -m 700 /srv/aigate/protected; \
    install -d -o root -g root -m 700 /srv/aigate/log; \
    install -d -o aigate -g gatesock -m 2750 /run/aigate

COPY gate/gate.py gate/gate_plus.py gate/gate_strict.py gate/adapters.py gate/approval_web.py gate/recert.py gate/appendix6.py mcp/mcp_gate.py /opt/aigate/
COPY docker/ai-run /usr/local/bin/ai-run
RUN chmod 644 /opt/aigate/*.py && chown root:root /opt/aigate/*.py \
    && chmod 755 /usr/local/bin/ai-run && chown root:root /usr/local/bin/ai-run

# 導覽試用（./try.sh）：只存在於這個映像，install.sh 不會安裝。移除基礎映像內的 setuid/setgid 位元。
COPY gate/agent_cli.py /opt/aigate/
COPY docker/trial.py docker/trial_client.py /opt/messiahs-trial/
RUN chmod 644 /opt/aigate/agent_cli.py /opt/messiahs-trial/*.py && chmod 755 /opt/messiahs-trial \
    && touch /opt/messiahs-trial/IMAGE_MARKER \
    && chown -R root:root /opt/aigate/agent_cli.py /opt/messiahs-trial \
    && find / -xdev -type f -perm /6000 -exec chmod a-s {} +

ENV GATE_SCRIPT=/opt/aigate/gate_plus.py
CMD ["sh", "-c", "exec python3 -u -B \"$GATE_SCRIPT\" /srv/aigate/protected /srv/aigate/log /run/aigate/gate.sock"]
