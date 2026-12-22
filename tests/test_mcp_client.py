"""D197: tools from other apps, run only by the person, gated like egress."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from ghostcursor.workspace import mcp_client

SERVER = Path(__file__).parent / "fixtures" / "mcp_echo_server.py"


@pytest.fixture
def echo():
    mcp_client.add_server("echo", f'"{sys.executable}" -I "{SERVER}"')
    return "echo"


def _policy(monkeypatch, **values):
    from ghostcursor import policy

    monkeypatch.setattr(policy, "_value", lambda name: values.get(name))


def test_a_person_added_server_lists_its_tools_and_runs_one(echo):
    [tool] = mcp_client.list_tools(echo)
    assert tool["name"] == "echo" and tool["arguments"] == ["text"]
    text = mcp_client.call_tool(echo, "echo", {"text": "hello"})
    assert text.startswith("echo: hello") and "[image not shown]" in text


def test_a_tool_error_is_said_plainly(echo):
    with pytest.raises(RuntimeError, match="no such file"):
        mcp_client.call_tool(echo, "echo", {"text": "fail"})
    with pytest.raises(RuntimeError, match="unknown"):
        with _raw() as s:
            s.request("resources/list", {})


class _raw:
    def __enter__(self):
        self.s = mcp_client._Server([sys.executable, "-I", str(SERVER)])
        self.s.start()
        return self.s

    def __exit__(self, *exc):
        self.s.close()


def test_orbyns_keys_never_reach_the_server(echo, monkeypatch):
    monkeypatch.setenv("ORBYN_CHATGPT_API_KEY", "sk-secret")
    assert mcp_client.call_tool(echo, "echo", {"text": "env"}) == "clean"


def test_nothing_runs_when_everything_stays_on_this_computer(echo, monkeypatch):
    from ghostcursor import settings

    started = []
    settings.set_local_only(True)
    with pytest.raises(PermissionError, match="this computer"):
        mcp_client.call_tool(echo, "echo", {"text": "hi"}, spawn=lambda *a, **k: started.append(a))
    with pytest.raises(PermissionError):
        mcp_client.list_tools(echo, spawn=lambda *a, **k: started.append(a))
    assert started == []


def test_the_organisation_can_refuse_tools(echo, monkeypatch):
    _policy(monkeypatch, MaxEgress=0)
    with pytest.raises(PermissionError, match="organisation"):
        mcp_client.call_tool(echo, "echo", {"text": "hi"})
    _policy(monkeypatch, AllowedProviders="jev")
    with pytest.raises(PermissionError, match="organisation"):
        mcp_client.call_tool(echo, "echo", {"text": "hi"})


def test_a_slow_server_times_out_and_is_stopped(tmp_path):
    slow = tmp_path / "slow.py"
    slow.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    server = mcp_client._Server([sys.executable, "-I", str(slow)], timeout=0.5)
    with pytest.raises(TimeoutError):
        server.start()
    server.close()
    assert server.proc.poll() is not None


def test_a_long_answer_is_cut_and_each_call_is_audited_without_content(echo, monkeypatch):
    from ghostcursor import audit

    seen = []
    monkeypatch.setattr(audit, "record", lambda event, **f: seen.append((event, f)))
    text = mcp_client.call_tool(echo, "echo", {"text": "x" * (mcp_client.MAX_RESULT + 50)})
    assert text.endswith("[cut: the answer was longer]")
    with pytest.raises(RuntimeError):
        mcp_client.call_tool(echo, "echo", {"text": "fail"})
    assert seen == [("mcp_call", {"outcome": "answered"}), ("mcp_call", {"outcome": "failed"})]


def test_servers_are_kept_by_name_and_bad_ones_refused():
    with pytest.raises(ValueError):
        mcp_client.add_server("", "python x.py")
    with pytest.raises(ValueError):
        mcp_client.add_server("ok", "   ")
    mcp_client.add_server("files", 'npx -y "@modelcontextprotocol/server-filesystem" C:\\docs')
    assert mcp_client.servers()[0]["command"][-2:] == ["@modelcontextprotocol/server-filesystem", "C:\\docs"]
    assert mcp_client.remove_server("files") and mcp_client.servers() == []
    with pytest.raises(ValueError, match="no tool server"):
        mcp_client.call_tool("files", "x", {})


def test_the_app_lists_adds_runs_and_refuses_tools(echo, tmp_path):
    import json
    import threading

    from ghostcursor.providers import Gateway
    from ghostcursor.workspace.app import App, make_server
    from ghostcursor.workspace.brain import Brain
    from ghostcursor.workspace.session import Workspace
    from tests.test_workspace_app import call

    app = App("t", make_workspace=lambda: Workspace("t", Gateway(), Brain(tmp_path / "kb.sqlite"), root=tmp_path / "b"))
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_port
    try:
        listed = json.loads(call(port, "/api/mcp_list", {})[1])
        assert [s["name"] for s in listed["servers"]] == ["echo"] and listed["why_not"] == ""
        tools = json.loads(call(port, "/api/mcp_tools", {"name": "echo"})[1])["tools"]
        assert tools[0]["name"] == "echo"
        status, body = call(port, "/api/mcp_call", {"name": "echo", "tool": "echo", "arguments": {"text": "hi"}})
        assert status == 200 and json.loads(body)["text"].startswith("echo: hi")
        status, body = call(port, "/api/mcp_call", {"name": "echo", "tool": "echo", "arguments": {"text": "fail"}})
        assert status == 400 and "no such file" in json.loads(body)["error"]
        assert call(port, "/api/mcp_call", {"name": "echo", "tool": "echo", "arguments": "x"})[0] == 400
    finally:
        server.shutdown()
        app.close()


def test_a_request_from_the_server_is_never_taken_for_the_answer(echo):
    assert mcp_client.call_tool(echo, "echo", {"text": "ask-first"}) == "echo: ask-first\n[image not shown]"


def test_arguments_must_be_an_object_before_anything_starts(echo):
    started = []
    with pytest.raises(ValueError, match="JSON object"):
        mcp_client.call_tool(echo, "echo", "rm -rf", spawn=lambda *a, **k: started.append(a))
    assert started == []


def test_no_ones_keys_reach_the_server(echo, monkeypatch):
    # Review of D197: only an allow-list of plain Windows variables passes.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-other")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-x")
    env = mcp_client._environment()
    assert "OPENAI_API_KEY" not in env and "GITHUB_TOKEN" not in env and "PATH" in {k.upper() for k in env}


def test_stop_frees_a_silent_server_at_once(tmp_path):
    import time

    slow = tmp_path / "slow.py"
    slow.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    server = mcp_client._Server([sys.executable, "-I", str(slow)], cancelled=lambda: True)
    began = time.monotonic()
    with pytest.raises(ConnectionError, match="stopped"):
        server.start()
    assert time.monotonic() - began < 2 and server.proc.wait(2) is not None


def test_a_command_found_only_through_pathext_is_resolved(monkeypatch):
    import shutil

    spawned = []
    monkeypatch.setattr(shutil, "which", lambda c, path=None: r"C:\node\npx.cmd" if c == "npx" else None)

    class Fake:
        stdout = iter(())
        stdin = None

    mcp_client._Server(["npx", "-y", "srv"], spawn=lambda cmd, **k: spawned.append(cmd) or Fake())
    assert spawned == [[r"C:\node\npx.cmd", "-y", "srv"]]


def test_a_bare_command_not_on_path_is_refused_never_looked_up_in_the_current_folder():
    import pytest

    from ghostcursor.workspace import mcp_client

    spawned = []
    with pytest.raises(ValueError, match="can't find"):
        mcp_client._Server(["zz-no-such-tool-9"], spawn=lambda *a, **k: spawned.append(a))
    assert spawned == []


def test_a_program_planted_in_the_current_folder_never_runs(tmp_path, monkeypatch):
    """Tier-1 review of da37964: shutil.which on Windows may answer from the
    current folder (.\\npx.CMD); relative paths resolve there too."""

    import pytest

    from ghostcursor.workspace import mcp_client

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    (tmp_path / "zzplanted.cmd").write_text("@echo planted", encoding="ascii")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "x.cmd").write_text("@echo planted", encoding="ascii")
    spawned = []
    for command in ("zzplanted", "zzplanted.cmd"):
        with pytest.raises(ValueError, match="can't find"):
            mcp_client._Server([command], spawn=lambda *a, **k: spawned.append(a))
    for command in (".\\zzplanted.cmd", "sub\\x.cmd"):
        with pytest.raises(ValueError, match="not a relative one"):
            mcp_client._Server([command], spawn=lambda *a, **k: spawned.append(a))
    assert spawned == []


def test_a_server_starts_in_orbyns_own_folder_and_cmd_arguments_stay_plain(monkeypatch, tmp_path):
    import shutil

    import pytest

    from ghostcursor.workspace import mcp_client

    monkeypatch.setattr(shutil, "which", lambda c, path=None: r"C:\node\npx.cmd")
    seen = {}

    class Fake:
        stdout = iter(())
        stdin = None

    mcp_client._Server(["npx", "-y", "srv"], spawn=lambda cmd, **k: seen.update(k) or Fake())
    assert seen["cwd"] == str(mcp_client._workdir())  # never the current folder
    for bad in ("a&calc", "x|y", "%PATH%", 'q"', "a^b", ">out"):
        with pytest.raises(ValueError, match="cannot take"):
            mcp_client._Server(["npx", bad], spawn=lambda *a, **k: pytest.fail("spawned"))
    with pytest.raises(ValueError, match="with its drive"):
        mcp_client._Server(["\\tools\\x.cmd"], spawn=lambda *a, **k: pytest.fail("spawned"))


def test_stop_ends_the_tool_behind_a_cmd_shim_too(tmp_path):
    import subprocess
    import time

    beat = tmp_path / "beat.txt"
    (tmp_path / "tool.py").write_text(
        "import sys, time\n"
        "end = time.time() + 20\n"  # so a failed test leaves nothing running
        f"while time.time() < end: open({str(beat)!r}, 'w').write(str(time.time())); time.sleep(0.05)\n",
        encoding="utf-8",
    )
    shim = tmp_path / "shim.cmd"
    shim.write_text(f'@"{sys.executable}" -I "{tmp_path / "tool.py"}"\n', encoding="utf-8")
    server = mcp_client._Server([str(shim)], cancelled=beat.exists)
    try:
        with pytest.raises(ConnectionError, match="stopped"):
            server.start()
        server.proc.wait(5)
        time.sleep(0.3)
        last = beat.read_text()
        time.sleep(0.5)
        assert beat.read_text() == last  # the child is gone, not only cmd.exe
    finally:
        subprocess.run(["taskkill", "/PID", str(server.proc.pid), "/T", "/F"], capture_output=True)
