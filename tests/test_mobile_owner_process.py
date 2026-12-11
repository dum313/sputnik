from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import time

import pytest

from scripts import mobile_owner_process as owner


def test_connect_reuses_socket_without_port_probe(tmp_path, monkeypatch):
    existing = object()
    monkeypatch.setattr(owner.lifecycle, "confirmed_server", lambda *args: pytest.fail("duplicate start"))
    assert owner.connect_owner(tmp_path, lambda: existing) is existing


@pytest.mark.parametrize("foreign", [False, True])
def test_existing_and_unconfirmed_listener_are_never_restarted(tmp_path, monkeypatch, foreign):
    def occupied(port, project):
        if foreign:
            raise owner.lifecycle.LifecycleError("foreign")
        return (42, "synthetic")
    def absent():
        raise FileNotFoundError
    monkeypatch.setattr(owner.lifecycle, "confirmed_server", occupied)
    monkeypatch.setattr(owner, "_spawn", lambda *args: pytest.fail("must not start on occupied port"))
    with pytest.raises(owner.OwnerUnavailable, match="порт" if foreign else "обновлённый"):
        owner.connect_owner(tmp_path, absent)
    owner.release_owner(tmp_path)
    assert not owner.owns_background(tmp_path)


def test_rejected_socket_does_not_trigger_start(tmp_path, monkeypatch):
    def reject():
        raise PermissionError()
    monkeypatch.setattr(owner, "_spawn", lambda *args: pytest.fail("private channel unavailable"))
    with pytest.raises(owner.OwnerUnavailable):
        owner.connect_owner(tmp_path, reject)


@pytest.mark.parametrize("adopt", [False, True])
def test_headless_ownership_and_concurrent_start_on_real_subprocess(monkeypatch, adopt):
    # Короткое имя укладывается в sockaddr_un на macOS. Никаких app.py/БД.
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        project = Path(folder).resolve()
        python = project / ".venv/bin/python3"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        (project / "scripts").mkdir()
        code_root = Path(owner.__file__).resolve().parents[1]
        shutil.copy2(code_root / "scripts/run_local_owner.py", project / "scripts/run_local_owner.py")
        (project / "scripts/launcher_lifecycle.py").write_text("def confirmed_server(port, project): return None")
        (project / "app.py").write_text(
            "from pathlib import Path\nimport os, socket, sys\n"
            f"sys.path.insert(0, {str(code_root)!r})\n"
            "from scripts import mobile_owner_process as owner\n"
            "assert os.environ['JARVIS_OWNER_RUNTIME'] == '1' and os.environ['HOST'] == '127.0.0.1'\n"
            "owner.monitor_parent()\n"
            "with open('starts', 'a') as out: print(os.getpid(), file=out)\n"
            "with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:\n"
            "    server.bind('owner.sock')\n    server.listen()\n    while True:\n"
            "        conn, _ = server.accept()\n        with conn:\n"
            "            if conn.recv(4) == b'Mac': owner.adopt_desktop()\n"
        )
        monkeypatch.setattr(owner.lifecycle, "confirmed_server", lambda *_: None)

        def open_socket():
            conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                conn.connect(str(project / "owner.sock"))
                return conn
            except OSError:
                conn.close()
                raise

        child = None
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(owner.connect_owner, project, open_socket) for _ in range(2)]
                for request in futures:
                    request.result(timeout=6).close()
            child = owner._CHILDREN[project].process
            assert (project / "starts").read_text().splitlines() == [str(child.pid)]
            assert owner.owns_background(project)
            if adopt:
                with open_socket() as desktop:
                    desktop.sendall(b"Mac")
                until = time.monotonic() + 2
                while owner.owns_background(project) and time.monotonic() < until:
                    time.sleep(0.02)
                assert not owner.owns_background(project)
            owner.release_owner(project)
            if adopt:
                assert child.poll() is None
                with open_socket() as desktop:
                    desktop.sendall(b"Mac")
            else:
                assert child.wait(timeout=3) < 0
        finally:
            owner.release_owner(project)
            if child and child.poll() is None:
                child.terminate()
                child.wait(timeout=3)
