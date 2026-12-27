"""Test-lane ownership.

Keep the categories in one reviewed table instead of scattering decorators
through old modules. New desktop-dependent modules must be added explicitly;
unlisted tests stay in the fast hermetic lane.
"""

from __future__ import annotations

from pathlib import Path

import pytest


INTERACTIVE_MODULES = {
    "test_appinfo.py",
    "test_overlay_freshness.py",
    "test_uia_app.py",
    "test_uia_elements.py",
}

PIXEL_MODULES: set[str] = set()

HUNG_MODULES = {
    "test_hung_window.py",
}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        name = Path(str(item.path)).name
        if name in INTERACTIVE_MODULES:
            item.add_marker(pytest.mark.interactive)
        if name in PIXEL_MODULES:
            item.add_marker(pytest.mark.pixel)
        if name in HUNG_MODULES:
            item.add_marker(pytest.mark.hung)


@pytest.fixture(autouse=True)
def no_real_team_sequence(monkeypatch):
    """No test writes the team bundle sequence to the real Credential Manager."""

    from ghostcursor.workspace import team

    store: dict[str, str] = {}
    monkeypatch.setattr(
        team.keys, "get_key",
        lambda name, allow_env=True, _real=team.keys.get_key: (
            store.get(name) if name.startswith("TeamBundleSequence") else _real(name, allow_env=allow_env)
        ),
    )
    monkeypatch.setattr(
        team.keys, "set_key",
        lambda name, value, _real=team.keys.set_key: (
            store.__setitem__(name, value) if name.startswith("TeamBundleSequence") else _real(name, value)
        ),
    )


@pytest.fixture(autouse=True)
def no_real_chatgpt_sign_in(monkeypatch, tmp_path_factory):
    """No test reads the owner's real Sign in with ChatGPT record: a signed-in
    machine would otherwise send hermetic-test prompts to their plan."""

    from ghostcursor.providers import chatgpt

    path = tmp_path_factory.mktemp("chatgpt") / "chatgpt.cred"
    monkeypatch.setattr(chatgpt, "store_path", lambda: path)
    monkeypatch.delenv("ORBYN_CHATGPT_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def no_real_user_settings(monkeypatch, tmp_path_factory):
    """No test reads or writes the user's own switches (D179: pictures to Jev)."""

    from ghostcursor import settings

    path = tmp_path_factory.mktemp("settings") / "settings.json"
    monkeypatch.setattr(settings, "_path", lambda: path)
    # Never this PC's own Office names in a test.
    monkeypatch.setattr(settings, "identity_terms", lambda: ())


@pytest.fixture(autouse=True)
def no_real_guides(monkeypatch, tmp_path_factory):
    """No test reads the person's own imported SKILL.md guides."""

    from ghostcursor.workspace import guides

    folder = tmp_path_factory.mktemp("guides")
    real = guides._dir
    monkeypatch.setattr(guides, "_dir", lambda dest_dir=None: real(dest_dir or folder))


@pytest.fixture(autouse=True)
def no_real_tool_servers(monkeypatch, tmp_path_factory):
    """No test starts or edits the person's own MCP tool servers (D197)."""

    from ghostcursor.workspace import mcp_client

    path = tmp_path_factory.mktemp("mcp") / "mcp-servers.json"
    monkeypatch.setattr(mcp_client, "_path", lambda: path)


@pytest.fixture(autouse=True)
def no_real_lessons(monkeypatch, tmp_path_factory):
    """No test reads or writes this PC's run lessons (D198)."""

    from ghostcursor.workspace import lessons

    path = tmp_path_factory.mktemp("lessons") / "run-lessons.jsonl"
    monkeypatch.setattr(lessons, "_path", lambda: path)


@pytest.fixture(autouse=True)
def no_real_policy(monkeypatch):
    """No test reads this machine's organisation policy (D180); a test sets
    its own values through ``policy._value``."""

    from ghostcursor import policy

    monkeypatch.setattr(policy, "_value", lambda name: None)

@pytest.fixture(autouse=True)
def no_real_audit_log(monkeypatch, tmp_path_factory):
    """No test appends to this PC's audit log (D187)."""

    from ghostcursor import audit

    path = tmp_path_factory.mktemp("audit") / "audit.jsonl"
    monkeypatch.setattr(audit, "default_path", lambda: path)


@pytest.fixture(autouse=True)
def _answers_count_at_once(monkeypatch):
    """Most session tests freeze the clock: an answer counts from the tick
    after its question. test_harness_teach.py tests the real wait."""

    from ghostcursor.harness.teach import ModelTeachSession

    monkeypatch.setattr(ModelTeachSession, "CONFIRM_GAP_S", 0.0)


@pytest.fixture(autouse=True)
def no_real_change_hooks(monkeypatch, request):
    """A session's WinEvent hook (harness/events.py) must not hook this PC's
    real apps in the hermetic lane: installing is a no-op unless a test
    passes its own ``install``. Desktop lanes may opt out with the marker."""

    if request.node.get_closest_marker("interactive"):
        return
    from ghostcursor.harness import events

    monkeypatch.setattr(events, "_install", lambda *a: [])
    monkeypatch.setattr(events, "_install_keys", lambda proc: [])
    # _pump stays real: with no hooks installed it is never reached.


@pytest.fixture(autouse=True)
def no_real_tool_server_folder(monkeypatch, tmp_path_factory):
    """Tool servers start in a folder of Orbyn's own; never this PC's in tests."""

    from ghostcursor.workspace import mcp_client

    folder = tmp_path_factory.mktemp("tool-servers")
    monkeypatch.setattr(mcp_client, "_workdir", lambda: folder)


@pytest.fixture(autouse=True)
def _own_claude_code_store(monkeypatch, tmp_path):
    """No test writes the person's own trusted folders and conversations (D218)."""

    from ghostcursor.workspace import claude_code

    monkeypatch.setattr(claude_code, "_store", lambda: tmp_path / "claude-sessions.json")
