"""scripts/demo.sh: fails clearly and early. No server is started."""
import os
import socket
import subprocess

from guard.settings import ROOT

SCRIPT = ROOT / "scripts" / "demo.sh"


def run(env):
    return subprocess.run([str(SCRIPT)], env={**os.environ, **env}, capture_output=True, text=True, timeout=60)


def test_script_is_executable_and_syntactically_valid():
    assert os.access(SCRIPT, os.X_OK)
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


def test_busy_port_is_a_clear_error_and_state_is_untouched(tmp_path):
    marker = ROOT / "data" / "state" / "_test_marker.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}")
    try:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            r = run({"SKIP_WEB": "1", "GUARD_PORT": str(s.getsockname()[1])})
        assert r.returncode == 1 and "already in use" in r.stderr and "GUARD_PORT" in r.stderr
        assert marker.exists()                     # the check runs before the state reset
    finally:
        marker.unlink(missing_ok=True)


def test_missing_frontend_is_a_clear_error():
    if (ROOT / "web" / "package.json").exists():
        return
    r = run({"SKIP_WEB": "0"})
    assert r.returncode == 1 and "web/package.json not found" in r.stderr and "SKIP_WEB=1" in r.stderr
