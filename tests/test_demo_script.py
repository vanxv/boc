"""scripts/demo.sh: fails clearly and early. No server is started."""
import os
import shutil
import socket
import subprocess
import sys

import pytest

from guard.settings import ROOT

SCRIPT = ROOT / "scripts" / "demo.sh"


BASH = shutil.which("bash")
# On Windows the .sh cannot be executed directly (WinError 193) and bash may be missing (or be the WSL stub).
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not available on PATH")


def run(env):
    cmd = [str(SCRIPT)] if os.name == "posix" else [BASH, SCRIPT.as_posix()]
    return subprocess.run(cmd, env={**os.environ, **env}, capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(os.name != "posix", reason="executable bit is a POSIX concept")
def test_script_is_executable():
    assert os.access(SCRIPT, os.X_OK)


@needs_bash
def test_script_is_syntactically_valid():
    assert subprocess.run([BASH, "-n", SCRIPT.as_posix()]).returncode == 0


@needs_bash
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


@needs_bash
def test_missing_frontend_is_a_clear_error():
    if (ROOT / "web" / "package.json").exists():
        return
    r = run({"SKIP_WEB": "0"})
    assert r.returncode == 1 and "web/package.json not found" in r.stderr and "SKIP_WEB=1" in r.stderr


def test_frontend_is_built_against_the_server_not_its_mock():
    """A bundle built without VITE_USE_MOCK=false shows /mock/*.json and never calls /api."""
    assert "VITE_USE_MOCK=false npm run build" in SCRIPT.read_text()


@needs_bash
def test_port_left_in_time_wait_by_a_stopped_server_is_free(tmp_path):
    """Restarting right after stopping the server must work: only a listening socket means "in use"."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen()
    cli = socket.create_connection(("127.0.0.1", port))
    conn, _ = srv.accept()
    conn.close()                       # the server side closes first -> its end sits in TIME_WAIT
    cli.close()
    srv.close()
    script = SCRIPT.read_text()
    check = script[script.index("import socket, sys"):script.index("PYEOF", script.index("import socket, sys"))]
    r = subprocess.run([sys.executable, "-c", check, str(port)])
    assert r.returncode == 0


def test_launcher_preserves_payment_history():
    assert "clear_state" not in SCRIPT.read_text()
