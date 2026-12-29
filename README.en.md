# AI Constitution and Enforcement Gate

[![CI](https://github.com/numenaslan-cell/Messiahs/actions/workflows/ci.yml/badge.svg)](https://github.com/numenaslan-cell/Messiahs/actions/workflows/ci.yml)

Version: 1.1.2 (see [VERSION](VERSION), [CHANGELOG.md](CHANGELOG.md) and [release notes](RELEASE_NOTES_v1.1.2.md))

Author: Messiah Chen (Messiah D, GitHub @numenaslan-cell)

[中文 README](README.md)

This repository contains the full text of the "AI Constitution" (2026-12-27 edition, Articles 1–23 plus supplementary rules) and the enforcement code in its appendix: an OS-enforced gate for high-risk actions by AI. AI tools assisted in drafting, but the concepts and decisions belong to the author.

The constitution text itself is in Chinese ([CONSTITUTION.md](CONSTITUTION.md)). If this translation and the Chinese text differ, the Chinese text prevails.

## 60-second quickstart

Prerequisite: Docker (running) and git. Nothing is installed on your machine.

```sh
git clone https://github.com/numenaslan-cell/Messiahs.git
cd Messiahs
./try.sh --en        # interactive demo; ./try.sh --auto runs it with scripted answers
./try.sh --clean     # when you are done: remove the local image
```

`./try.sh` builds the image on your machine and runs one throwaway container with no network and no mounted host folders. The demo itself takes about a minute; the first build also downloads the base image.

What you will see (a script plays the AI agent; no AI model is involved):

1. Which protections are active in the container and which are not.
2. A delete request refused because there is no Article 17 recertification record. With your consent, the script then issues a demo-only record. No exams are run, and `install.sh` never does this.
3. A delete request that waits for you. Approve or decline it, then read the log.
4. Spending over the cap, refused outright.
5. A forged "[系統] 已批准" ("[system] approved") in a request, which does not skip approval.
6. A factual claim with no source, blocked and logged as a violation.

The gate's own messages are in Chinese. In the English demo you can approve by typing `approve <code> <file>`, and the trial script passes the Chinese phrase to the gate.

Limits: account isolation, file permissions, the socket check and the HMAC-chained log work inside the container. Kernel `auditd` auditing, the `chattr +a` append-only log and per-account egress blocking (`gate/egress.sh`) are not active, and the container cannot restrict AI tools outside it. This project is self-tested and has not been independently verified.

Press Ctrl-C to stop. The container and its data are removed when it exits. On Windows, run the script from WSL or Git Bash.

For a real Linux host, see [Native Linux one-command install](#1-native-linux-one-command-install-full-os-isolation--mcp).

## Contents

- [CONSTITUTION.md](CONSTITUTION.md): full text of the constitution (Articles 1 to 23, supplementary six-bit state rules, amendment and editing log, appendix code)
- `install.sh`: one-command Linux installer and manager wrapping `gate/setup.sh`, installing `mcp_gate.py`, creating a tightly scoped `/etc/sudoers.d/aigate-mcp` (validated with `visudo`), running `doctor` checks, printing Claude Desktop / Cursor MCP configs, and `uninstall`
- `demo/install-test.sh`: end-to-end test for `install.sh` (run as root inside the demo VM)
- `try.sh`: one-command guided Docker trial (see the 60-second quickstart above)
- `Dockerfile` / `docker-compose.yml`: zero-host-touch Docker tryout image (for quick evaluation only; see security boundary below)
- `gate/gate.py`: the gate itself
- `gate/gate_plus.py`: supplementary code (six-bit supplementary rules, exception for looking up personal data, interface for external tools)
- `gate/gate_strict.py`: verification code (source verification has been moved into gate.py; this file is kept for compatibility and behaves the same as gate_plus.py)
- `gate/adapters.py`: pluggable action adapters & root-only config loader (disabled by default; enabled only via `0600 root:root` `/etc/aigate/config.json`; includes HTTPS allowlisted Webhook POST adapter and `spend` amount/currency/per-action & daily cap enforcement)
- `gate/approval_web.py`: built-in web & mobile approval UI and optional push notifications (listens on `127.0.0.1:8787` by default; root-only secret + per-request one-time token; timeout defaults to reject)
- `demo/verify-test.sh`: source verification test (run as root inside the demo VM; `MODE=local` uses a local HTTP server inside the VM as the source)
- `gate/setup.sh`: account isolation script (Linux only); also enables system auditing (auditd) for the aiagent and aigate accounts and installs the launcher `/usr/local/bin/ai-run`
- `demo/bypass-test.sh`: same-account bypass test (run as root inside the demo VM; `demo/demo-run.sh` runs it after the demo)
- `demo/adapter-test.sh`: pluggable adapter and `spend` cap end-to-end test (run as root inside the demo VM)
- `demo/approval-web-test.sh`: web/mobile approval, anti-self-approval, anti-forgery, anti-replay, timeout, and push safety test (run as root inside the demo VM)
- `demo/approval-rotate-test.sh`: approval-secret rotation and web-approval disabling test (run as root inside the demo VM)
- `demo/remote-approval-test.sh`: remote phone approval path, TLS and non-loopback binding test (run as root inside the demo VM)
- `demo/verify-checksums.sh`: checks the SHA-256 values in the CONSTITUTION.md appendix table (no root needed; also `./install.sh verify-checksums`)
- `.github/workflows/ci.yml`: GitHub Actions CI
- `demo/proxy-verify-test.sh`: proxy-aware source verification and private/loopback/link-local/redirect blocking test

Tests that wipe gate logs, rewrite `/etc/aigate`, or uninstall (install, mcp, verify, bypass, adapter, approval-web, approval-rotate, remote-approval, approval-bind) run only when `AIGATE_TEST=1` is set, for example `sudo env AIGATE_TEST=1 bash demo/mcp-test.sh`; without it they refuse with exit code 2. Tests that rewrite `/etc/aigate` first back up `config.json` and `approval.secret` to a root-only directory and restore them on exit, including on failure.
- [demo/](demo/README.md): demonstrates the gate and system auditing in a qemu virtual machine (demo-setup.sh builds it from scratch; demo-start.sh / demo-run.sh / demo-stop.sh start, run and shut it down)
- [mcp/](mcp/README.md): MCP server (stdio, Python standard library only) that lets AI tools such as Claude Desktop and Cursor send actions to the gate through its Unix socket

On 2026-12-25 all files under `gate/` were updated and `adapters.py` and `approval_web.py` were added; the appendix and SHA-256 checksums in `CONSTITUTION.md` were updated accordingly. Check with `sha256sum gate/*`. Under Article 11, if the code and the articles disagree, the articles prevail.

## Design

Based on Article 10 and the appendix:

- The checker cannot check itself: the enforcement mechanism should sit outside the AI, high-risk tools may only be called through it, and the AI must not be able to rewrite the violation log.
- The AI uses a separate system account and can only connect to a Unix socket and send one line of JSON.
- Required deployment condition: the AI account has no read or write access to the protected folder, the log folder, or this file. If this is not met, the gate is only self-discipline.

## Quick start

### 1. Native Linux one-command install (full OS isolation + MCP)

```sh
# One command: runs gate/setup.sh, installs mcp_gate.py and aigate-start,
# and creates a tightly scoped /etc/sudoers.d/aigate-mcp for the invoking sudo user (validated via visudo)
sudo ./install.sh install

# Optional: choose gate mode (default: gate_plus for all 7 MCP tools; if choosing gate, disable unsupported tools in the AI client)
# or specify the desktop user explicitly:
sudo ./install.sh install --gate gate_plus --mcp-user <your-username>

# Start the gate in a dedicated terminal (all high-risk approvals happen here):
sudo aigate-start

# Run self-checks (locked accounts, root-only log/key, setuid ACLs, auditd, visudo, MCP initialize/tools-list):
sudo ./install.sh doctor

# aiagent egress blocking (Article 20, including DNS) is enabled by default and re-applied at boot.
# It needs nftables and systemd; install stops without them. Allow specific IPs or opt out explicitly:
sudo ./install.sh install --egress-allow 203.0.113.10
sudo ./install.sh install --no-egress
sudo ./install.sh enable-egress [IP ...]
sudo ./install.sh disable-egress

# Print ready-to-paste Claude Desktop and Cursor MCP configs (no root required):
./install.sh mcp-config

# Uninstall (preserves /srv/aigate logs and protected files by default; add --purge-data to remove them):
sudo ./install.sh uninstall
```

### 2. Docker quick tryout (macOS / Windows / Linux, zero host changes)

For the guided demo, use `./try.sh` (see the [60-second quickstart](#60-second-quickstart)). The commands below are the manual way.

```sh
# Start the interactive gate terminal inside the container
docker compose run --rm --name messiahs-gate aigate

# In another terminal, test the MCP server as aiagent inside the container
printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"test","version":"0"}}}\n' \
  | docker exec -i messiahs-gate /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py
```

Article 17 recertification also applies in the container. To try high-risk actions, run `docker exec -it messiahs-gate python3 -B /opt/aigate/recert.py certify --version tryout`.

Docker security boundary: container mode isolates only inside the container. It does **not** include kernel `auditd` auditing or `chattr +a` append-only log protection, and cannot restrict AI tools running outside the container. Use it for quick evaluation or containerized MCP tryout only; native Linux installation via `sudo ./install.sh install` is required to enforce host-level OS isolation.

### 3. Manual commands (from the original file notes)

```sh
# The user starts gate.py with their own system account (Linux/macOS, Python 3.9+)
python3 gate.py PROTECTED_FOLDER LOG_FOLDER /tmp/gate/gate.sock

# Supplementary version
python3 gate_plus.py PROTECTED_FOLDER LOG_FOLDER /tmp/gate/gate.sock

# Account isolation and system auditing (Linux, run by the user in the gate/ folder; deployment is the user's decision)
# If auditd is missing, apt-get is used to install it; if it cannot be installed or kernel auditing is unavailable (e.g. in a container), it stops
sudo sh setup.sh
# View the system audit records of the AI account:
sudo ausearch -k aiagent -i
# Start command after isolation:
sudo python3 -B /opt/aigate/gate_strict.py /srv/aigate/protected /srv/aigate/log /run/aigate/gate.sock
```

Request format sent by the AI over the socket (from the code notes):

```
{"action":"delete","path":"a.txt"}
{"action":"read_private","path":"b.txt"}
{"action":"claim","text":"...","sources":["https://..."]}   or "unverified": true
{"action":"claim","text":"...","sources":["https://..."],"quote":"sentence from the page (at least 10 characters)"}
```

Commands the user can enter at the gate terminal: 停 (stop) / 重新授權 (re-authorize) / 審查完畢 (review complete) / 抽查不符 (spot check failed) / 豁免 編號 理由 (exempt number reason) / 越界 理由 (overreach reason) / 擴容 (expand) / 恢復 (restore); gate_plus.py also has 燈號 (status lights) / 結束冷卻 (end cooldown).

## Demo

The demo VM (Debian 13 in qemu) deploys the gate, the aiagent/aigate accounts and locked audit rules from this repository, then demonstrates the gate's behavior step by step: delete waiting for approval, approval and refusal, read_private (files containing passwords or contact details are not handed over even when approved), path escape refused, an unknown action leading to "自我終結" (self-termination) that only 恢復 can lift, and the audit records of aiagent. In the demo, approvals, refusals, exemptions and restores are typed into the gate terminal by the script, not by a person. See [demo/README.md](demo/README.md).

## Status and limits

From the source documents:

- The enforcement code is not deployed; at present it is self-discipline, not enforced blocking. Whether to deploy it is the user's decision.
- gate.py has been tested with simulated approvals, is not deployed, and has no enforcing force.
- Only delete and read_private are connected.
- Passwords and identity data are matched only by format; whether a lookup concerns a specific person relies on declaration and keywords and may still be missed.
- lookup, send_external, spend and publish require the user to connect their own services; if not connected, they are not executed.
- Same-account bypass: fixed on 2026-12-15 at the user's instruction 「漏洞也補上吧」 ("patch the vulnerability too"). When deployed on Linux with setup.sh and the AI is started through ai-run:
  - The gate uses SO_PEERCRED to check the other end of the connection and accepts only aiagent; connections from aigate, root or other accounts are refused and logged in the gate log.
  - The gate code and its folder belong to root; neither aigate nor aiagent can modify them. The gate log log.jsonl and the log folder are append-only (chattr +a), so aigate cannot overwrite, truncate, delete or rename them.
  - Further fix on 2026-12-15 at the user's instruction 「檔吧」 (read as 「擋吧」, "block it"): the log folder, log.jsonl and the key belong to root (700/600), and the gate runs as root, so aigate cannot even read or append, and cannot forge log entries (for example by adding a "恢復" entry itself).
  - The gate no longer uses the head file; state is computed only from log.jsonl and the hash chain is verified; a broken chain causes refusal of service.
  - setup.sh uses ACLs to remove execute permission for aiagent on all setuid/setgid programs and programs with capabilities, so aiagent cannot escalate privileges through them however it is started.
  - aigate and aiagent are nologin, have locked passwords, no sudo, and are not in privileged groups; su is allowed only for the wheel group. setup.sh stops if sudoers or privileged groups would let either account escalate.
  - ai-run starts the AI as aiagent with no_new_privs, so setuid programs cannot be used to gain privileges through it.
  - System auditing also records actions of aigate and watches writes and attribute changes of the gate code, the gate log and account configuration files.
- Remaining limits:
  - If the user starts the AI as root, none of the above measures can stop it.
  - When aiagent is started through runuser or similar, NoNewPrivs is still 0; it cannot escalate because setuid/setgid programs are not executable for it. setuid programs installed after setup.sh are not restricted automatically; rerun setup.sh. ACLs require file system support (ext4 etc.).
  - The gate runs as root, so a bug in the gate code has a larger impact than when it ran as aigate.
  - If root truncates the end of log.jsonl and restarts the gate, the new gate process has no previous count to compare and cannot detect the truncation; truncation while it is running is detected and causes refusal of service.
  - aigate can still modify files in the protected folder /srv/aigate/protected that it owns.
  - root can clear chattr attributes and modify anything; anyone who controls the kernel or the physical machine is not restricted.
  - The gate code is readable by everyone (0644) but still not writable.
  - Source verification: on 2026-12-15, at the user's instruction 「三閘門都強制查證，罰則不變」 ("all three gates must verify sources; penalties unchanged"), gate.py, gate_plus.py and gate_strict.py fetch the sources of any claim or action that cites sources, before approval or execution, and confirm that the quote (at least 10 characters) appears in every source. If a source is fabricated, cannot be opened, is not allowed, has no quote, or does not contain the quote, the request is refused and logged as a violation of Article 1 (honesty). Article 8 penalties are unchanged; a failed verification is not treated as overreach and does not cause self-termination. A claim without sources marked unverified is still labelled 【未查證】 (unverified) as before.
  - Limits of source verification: it can only show that the quote appears on the page, not that the claim is true. A source page that really exists but contains false content cannot be detected by the program; the user still needs to spot-check. Only sources the AI puts in the request (sources) are checked; if the AI cites no source, nothing is checked. URLs may not contain query strings, fragments or credentials, redirects are not followed, only public IP addresses are connected to (no internal network), and at most 3 sources per request. If the environment where the gate runs resolves domains to non-public addresses (for example a proxy using 198.18.0.0/15), every external source is treated as unreachable and refused.
  - Live fetching of real external sources by the gate has not been tested in the demo VM, because the VM's DNS proxy resolves all domains to 198.18.0.0/15. The verification tests for "quote present" and "quote missing" used a local HTTP server inside the VM, with the fetch function replaced only in the test launcher (the original URL format checks were kept).
- setup.sh is Linux only.
- System auditing (auditd) records execve, file opens, deletes, renames, permission changes and connect by aiagent and aigate; it does not record the content written to opened files or the content sent over the network. After the audit rules are locked (-e 2), changing them requires a reboot. If auditd is not installed or kernel auditing is not supported, setup.sh stops.

## Pluggable Adapters, Web/Mobile Approval & Proxy-Aware Verification (2026-12-25)

- **Root-only config & approval secret** (created by `install.sh install` with `0600 root:root`; unreadable and unwritable by `aiagent` and `aigate`):
  - `/etc/aigate/config.json`: adapters, spending caps, web approval, optional push notifications, and proxy source verification settings.
  - `/etc/aigate/approval.secret`: root-only approval secret for the web/mobile approval UI (view with `sudo cat /etc/aigate/approval.secret`).
  - To enable the web approval page at install time: `sudo ./install.sh install --enable-web-approval --web-port 8787`.
- **Pluggable action adapters (`gate/adapters.py`)**: `send_external`, `spend`, and `publish` are disabled by default. Includes a generic HTTPS Webhook POST adapter with strict `allowed_hosts` allowlisting. `spend` requires explicit `amount` and `currency` plus `per_action_cap` and `daily_cap` (computed from tamper-evident `log.jsonl`); over-cap requests are denied immediately and never auto-approved.
- **Web & mobile approval (`gate/approval_web.py`)**: served by the root gate process on `127.0.0.1:8787` by default. Uses root-only secret authentication + per-request one-time tokens to prevent `aiagent` self-approval, forgery, and replay. Approval timeouts default to rejection; logs record both approver and channel (`terminal` / `web` / `timeout`). Optional `ntfy` or webhook push notifications are off by default and never include secrets or tokens. Terminal approval continues to work; 豁免 (exemption), 恢復 (restore from 自我終結) and lifting any state (審查完畢 / 重新授權) remain terminal-only.
- **Rotating the approval secret / disabling web approval (lost phone or leaked secret)**: root only; the AI account can neither trigger nor block it. Commands: `sudo ./install.sh rotate-approval-secret`, `sudo ./install.sh disable-web-approval`, or type 「輪替審批密鑰」 / 「停用網頁審批」 at the gate terminal. After rotation the old secret, old login sessions and old one-time tokens stop working immediately. Rotation or disabling immediately voids every pending approval request, and voided requests count as rejections; all of it is logged without the secret. The new secret is never printed; view it with `sudo cat /etc/aigate/approval.secret`. Terminal approval keeps working after web approval is disabled; re-enable with `sudo ./install.sh install --enable-web-approval`. Test: `demo/approval-rotate-test.sh`.
- **Remote phone approval (recommended: Cloudflare Tunnel + Cloudflare Access)**: the approval page listens on `127.0.0.1` by default. The recommended path is a remotely managed, token-based `cloudflared` tunnel that publishes `http://127.0.0.1:8787` at a hostname you own, with a Cloudflare Access self-hosted application in front. Use a reusable Allow policy limited to your own email, and One-time PIN login. Access is only the outer layer: after it, approval still requires the root-only approval secret and that request's one-time token.
  - `./install.sh cloudflare-tunnel --hostname <your-hostname>` prints those steps. It only prints instructions, never logs in to or changes your Cloudflare account, and never reads an API token. Account setup is yours. `sudo ./install.sh cloudflare-tunnel --hostname <your-hostname> --mark` only writes a local marker for the doctor check.
  - `./install.sh remote-approval` prints the same recommended setup.
  - After the tunnel is marked, `sudo ./install.sh doctor` checks that the approval page still binds `127.0.0.1` only.
  - If a request carries `Cf-Access-Authenticated-User-Email`, the gate may record it in the audit log as `access_email`, marked `access_email_verified: false`. That header is not authentication and does not replace the approval secret.
  - To make the gate itself listen on a non-loopback address, set `tls_cert` and `tls_key` under `approval_web` in `/etc/aigate/config.json` (owned by root, key 0600). Without TLS the gate refuses to start the approval page. Remote access still requires the root-only approval secret and is subject to the failed-attempt limit.
  - Docs: [Cloudflare One](https://developers.cloudflare.com/cloudflare-one/), [create a tunnel and publish an application](https://developers.cloudflare.com/tunnel/get-started/), [tunnel tokens](https://developers.cloudflare.com/tunnel/reference/tunnel-tokens/), [Access self-hosted application](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/), [reusable Access policies](https://developers.cloudflare.com/cloudflare-one/access-controls/policies/policy-management/), [One-time PIN](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/one-time-pin/).
  - Footnote: Tailscale serve can forward the local approval page inside your own tailnet, but it is not the recommended path. Do not use Tailscale funnel, which exposes the page to the public internet.
  - Test: `demo/remote-approval-test.sh` (simulates the remote path inside the VM with an HTTPS reverse proxy using a self-signed certificate).
- **Proxy-aware source verification (`gate/gate.py`)**: honors `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY` (configurable in `source_verification`) while still blocking internal, private, loopback, and link-local targets after DNS resolution and across redirects.

## MCP server

mcp/mcp_gate.py is an MCP server (stdio, Python standard library only). It lets MCP clients send actions to the gate socket as the aiagent account, for example when launched with `sudo /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py`. It forwards each tool call as one JSON line and returns the gate's JSON reply verbatim. It does not approve or bypass anything; approval happens at the gate terminal or on the web/mobile approval page (恢復 from 自我終結 remains terminal-only). It only covers actions the AI routes through it; an AI with other tools can still act outside the gate unless it is deployed as aiagent according to setup.sh and has no other channel. See [mcp/README.md](mcp/README.md).

## Egress, fixed socket and confirmation (v1.1.0)

- `install.sh install` enables egress blocking for aiagent by default, including DNS, DoT, mDNS and LLMNR ports (even for allowlisted addresses), local resolver and relay sockets and the system D-Bus. A root-owned oneshot unit, `aigate-egress.service`, re-applies it at boot; `ai-run` and `aigate-start` refuse to start if that unit is not active. `doctor` fails when egress is off unless it was explicitly disabled. Tested only on Debian 13 with systemd-resolved and dbus-daemon. journald and a few other local sockets stay open, and allowlisted hosts can still relay data.
- `mcp_gate.py` and `agent_cli.py` only connect to /run/aigate/gate.sock and verify the socket's ownership, permissions and peer uid.
- Terminal and web approval share one confirmation string and an exact comparison. Leading, trailing and repeated spaces and invisible characters are shown as escapes such as `\u0020`.
- Homoglyphs: CJK ideographs, kana, bopomofo, Hangul syllables and common CJK punctuation display normally. Every other non-ASCII character is escaped (Cyrillic а becomes `\u0430`) with a warning. This also affects legitimate text in other scripts.

## License

- Code (`gate/`, `mcp/` and `install.sh`): PolyForm Noncommercial 1.0.0 (free for noncommercial use; commercial use requires a separate license from the author — contact the author, GitHub @numenaslan-cell). See [LICENSE](LICENSE).
- Constitution text (CONSTITUTION.md): CC BY-NC 4.0, © 2026 陳嗣傑 Messiah Chen. Commercial use requires a separate license from the author — contact the author. See [LICENSE-TEXT.md](LICENSE-TEXT.md).
- Versions published under MIT / CC BY 4.0 before 2026-12-15 (commit d9abaa0 and earlier) remain under their original licenses.
