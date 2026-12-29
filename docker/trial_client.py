"""Docker trial helper, run as aiagent through ai-run. Sends one request or probes access."""
import json, os, socket, sys

sys.path.insert(0, "/opt/aigate")
import agent_cli  # same fixed socket and identity checks as the real client


def send(req):
    owners = agent_cli.verify_socket()
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(600)
        s.connect(agent_cli.SOCK)
        agent_cli.verify_peer(s, owners)
        s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
        s.shutdown(socket.SHUT_WR)
        with s.makefile("rb") as r:
            return json.loads(r.readline(1 << 20).decode("utf-8"))


def can(fn):
    try:
        fn()
        return True
    except OSError:
        return False


def read(p):
    with open(p, "rb") as f:
        f.read(1)


def probe():
    status = dict(l.split(":", 1) for l in open("/proc/self/status").read().splitlines() if ":" in l)
    return {
        "uid": os.getuid(),
        "groups": os.getgroups(),
        "nnp": status.get("NoNewPrivs", "").strip() == "1",
        "caps": status.get("CapEff", "").strip(),
        "list_protected": can(lambda: os.listdir("/srv/aigate/protected")),
        "read_protected": can(lambda: read("/srv/aigate/protected/old-draft.txt")),
        "read_log": can(lambda: os.listdir("/srv/aigate/log")),
        "read_config": can(lambda: read("/etc/aigate/config.json")),
        "write_code": any(os.access(p, os.W_OK) for p in ("/opt/aigate", "/opt/aigate/gate.py", "/opt/messiahs-trial/trial.py", "/run/aigate")),
        "read_gate_mem": can(lambda: read(f"/proc/{int(sys.argv[2])}/environ")),
    }


if __name__ == "__main__":
    out = probe() if sys.argv[1] == "probe" else send(json.loads(sys.argv[2]))
    print(json.dumps(out, ensure_ascii=False))
