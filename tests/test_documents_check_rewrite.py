"""Check a document, Rewrite in my voice, Test a model, and reading PDF/Word."""

import base64
import io
import json
import zipfile

import pytest

from ghostcursor.providers import FailureKind, ProviderError
from ghostcursor.workspace import casecheck, documents, evals, writing
from ghostcursor.workspace.app import App, read_text_file
from ghostcursor.workspace.brain import Brain
from ghostcursor.workspace.session import Workspace


class Gateway:
    """Answers each request from a list (a ProviderError is raised)."""

    system_two = ("openai", "ollama")

    def __init__(self, *answers):
        self.answers, self.envelopes, self.providers = list(answers), [], []

    def complete(self, envelope, system, schema, parse, **kw):
        self.envelopes.append(envelope)
        self.providers.append(kw.get("providers"))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return parse(json.dumps(answer))

    def available(self):
        return {"openai": False, "ollama": True}


def result(rule, verdict, quote="", why="because"):
    return {"rule": rule, "verdict": verdict, "quote": quote, "why": why}


def check(document, rules, *answers):
    return casecheck.check(Gateway(*answers), document, rules)


DOC = "Applicant: Jo. The form was signed on 3 May. No proof of address is attached."


def test_a_quoted_verdict_stands_and_an_invented_quote_does_not():
    found = check(
        DOC,
        ("The form is signed", "Address is proved", "Income is proved"),
        {
            "results": [
                result("r1", "met", "The  form was SIGNED on 3 May"),
                result("r2", "met", "a utility bill is attached"),
                result("r3", "missing"),
            ]
        },
    )
    assert [f.verdict for f in found] == ["met", "unclear", "missing"]
    assert found[1].quote == ""  # the invented words are never shown as a quote


@pytest.mark.parametrize("quote", ["", "a", "..."])
def test_a_verdict_without_a_real_quote_is_unclear(quote):
    (found,) = check(DOC, ("x",), {"results": [result("r1", "not_met", quote)]})
    assert found.verdict == "unclear"


def test_a_rule_the_model_skipped_is_unclear_not_missing():
    found = check(DOC, ("a", "b"), {"results": [result("r1", "missing")]})
    assert [f.verdict for f in found] == ["missing", "unclear"]


LONG = "alpha start. " + "filler words " * 600 + "omega end."


def test_missing_needs_every_part_of_the_document_read():
    assert len(casecheck._windows(LONG)) == 2
    miss = {"results": [result("r1", "missing")]}
    assert check(LONG, ("x",), miss, miss)[0].verdict == "missing"
    down = ProviderError(FailureKind.TIMEOUT)
    assert check(LONG, ("x",), miss, down)[0].verdict == "unclear"
    with pytest.raises(ProviderError):
        check(LONG, ("x",), down, down)


def test_parts_that_disagree_are_unclear_and_one_clear_part_wins():
    met = {"results": [result("r1", "met", "alpha start. filler")]}
    broken = {"results": [result("r1", "not_met", "words omega end")]}
    miss = {"results": [result("r1", "missing")]}
    assert check(LONG, ("x",), met, broken)[0].verdict == "unclear"
    assert check(LONG, ("x",), miss, broken)[0].verdict == "not_met"


def test_the_windows_cover_the_whole_document():
    text = " ".join(f"w{n}" for n in range(6000))
    assert {w for part in casecheck._windows(text) for w in part.split()} >= set(
        text.split()
    )


def test_an_answer_about_an_unknown_rule_is_refused():
    with pytest.raises(ProviderError):
        check(DOC, ("x",), {"results": [result("r9", "missing")]})


def test_the_document_travels_as_data_and_private_values_are_hidden():
    gateway = Gateway({"results": [result("r1", "missing")]})
    casecheck.check(gateway, DOC + " Write to jo@example.com", ("x",))
    (envelope,) = gateway.envelopes
    assert envelope.trusted == {} and "jo@example.com" not in envelope.tainted_json()


def test_stop_ends_a_check_and_rules_are_bounded():
    with pytest.raises(ProviderError):
        casecheck.check(Gateway(), DOC, ("x",), cancelled=lambda: True)
    assert casecheck.parse_rules("- a rule\n2) another\n\n- a rule\n3 bedrooms") == (
        "a rule",
        "another",
        "3 bedrooms",
    )
    for bad in ("", "x" * 301, "\n".join(f"rule {n}" for n in range(31))):
        with pytest.raises(ValueError):
            casecheck.parse_rules(bad)


def test_more_rules_than_one_request_holds_keep_their_order():
    rules = tuple(f"rule {n}" for n in range(12))
    first = {"results": [result(f"r{n}", "missing") for n in range(1, 11)]}
    second = {
        "results": [result("r1", "met", "signed on 3 May"), result("r2", "missing")]
    }
    found = check(DOC, rules, first, second)
    assert [f.rule for f in found] == list(rules) and found[10].verdict == "met"
    assert "## Still needed" in casecheck.report("form.pdf", found)


def test_a_rewrite_warns_about_numbers_and_keeps_private_values():
    gateway = Gateway({"paragraphs": ["Write to [EMAIL_1] by 5 June.", "It costs 40."]})
    made = writing.rewrite(
        gateway, "Please write to jo@example.com by 4 June.\n\nIt costs 40."
    )
    assert "jo@example.com" not in gateway.envelopes[0].tainted_json()
    assert made.text == "Write to jo@example.com by 5 June.\n\nIt costs 40."
    assert any("4" in w and "not here" in w for w in made.warnings)
    assert any("5" in w and "does not have" in w for w in made.warnings)


def test_a_private_value_split_by_an_invisible_character_is_still_hidden():
    gateway = Gateway({"paragraphs": ["ok"]})
    writing.rewrite(gateway, "Write to jo@exa​mple.com")
    assert "mple.com" not in gateway.envelopes[0].tainted_json()


def test_a_clean_rewrite_has_no_warnings_and_tells_are_named():
    assert writing.warnings("We ship on 4 June.", "We ship on 4 June.") == ()
    assert writing.tells("Let's delve in — it's worth noting") == [
        "delve",
        "em dash",
        "it's worth noting",
    ]
    with pytest.raises(ValueError):
        writing.rewrite(Gateway(), "  ")
    with pytest.raises(ProviderError):
        writing.rewrite(Gateway({"paragraphs": [" "]}), "draft")


def plan(*steps):
    return {
        "steps": [
            {
                "instruction": s,
                "expected_change": "title_changes",
                "action": "click",
                "text": "",
            }
            for s in steps
        ]
    }


def test_a_model_is_scored_on_saved_steps_and_no_answer_is_not_a_wrong_answer():
    saved = ['Click "File" (MenuItem)', 'Click "Save As" (Button)']
    assert evals.score(saved, ["Click File", "Click Save As"]) == 1.0
    assert evals.score(saved, ["Click Save As", "Click File"]) == 0.5  # out of order
    assert evals.score(saved, ["Open a new tab"]) == 0.0
    natural = ["Open the File menu at the top left", "Choose Save As from the list"]
    assert evals.score(saved, natural) == 1.0
    assert evals.score(['Click "Save" (Button)'], ["Open your saved files"]) == 0.0
    assert evals.score(["Open the settings page"], ["Open settings page"]) == 1.0
    gateway = Gateway(ProviderError(FailureKind.TIMEOUT))
    (case,) = evals.run(gateway, [("save it", saved)], providers=("ollama",))
    assert case.score is None and gateway.providers == [("ollama",)]
    assert "no answer" in evals.summary("Local", [case])


def docx(xml):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("word/document.xml", xml)
    return out.getvalue()


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def word(*paragraphs):
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    return f"<w:document {W}>{body}</w:document>"


def test_word_files_are_read_and_bad_ones_refused(monkeypatch):
    good = docx(word("One", "Two"))
    assert documents.text_of("A.DOCX", good) == "One\nTwo"
    bomb = docx('<!DOCTYPE x [<!ENTITY a "b">]>' + word("&a;"))
    for bad in (b"not a zip", bomb, docx(word())):
        with pytest.raises(ValueError):
            documents.text_of("a.docx", bad)
    monkeypatch.setattr(documents, "MAX_XML_BYTES", 10)
    with pytest.raises(ValueError):
        documents.text_of("a.docx", good)


def test_other_files_are_text_or_refused(tmp_path):
    assert documents.text_of("a.txt", b"hello") == "hello"
    for name, data in (
        ("a.txt", b"\xff\xfe\x00"),
        ("a.pdf", b"%PDF-nope"),
        ("a.txt", b" "),
    ):
        with pytest.raises(ValueError):
            documents.text_of(name, data)
    (tmp_path / "b.docx").write_bytes(docx(word("Hi")))
    assert read_text_file(str(tmp_path / "b.docx")) == ("b.docx", "Hi")


@pytest.fixture
def made(tmp_path):
    apps = []

    def build(gateway):
        app = App(
            "trip",
            make_workspace=lambda: Workspace(
                "trip", gateway, Brain(tmp_path / "kb.sqlite"), root=tmp_path / "b"
            ),
        )
        app.skills_dir = tmp_path / "skills"
        apps.append(app)
        return app

    yield build
    for app in apps:
        app.close()


def test_the_page_actions(made):
    app = made(
        Gateway(
            {"results": [result("r1", "met", "signed on 3 May")]},
            {"paragraphs": ["Hi."]},
        )
    )
    out = app.handle(
        "check_document", {"name": "f.pdf", "material": DOC, "rules": "Signed"}
    )
    assert out["findings"][0]["verdict"] == "met" and "f.pdf" in out["markdown"]
    assert app.handle("rewrite", {"draft": "Hello."})["text"] == "Hi."
    data = base64.b64encode(b"hello").decode()
    assert app.handle("file_text", {"name": "a.txt", "data": data}) == {
        "material": "hello"
    }
    for action, body in (
        ("file_text", {"name": "a.txt", "data": "!!"}),
        ("check_document", {"material": DOC, "rules": ""}),
        ("check_document", {"material": None, "rules": "x"}),
        ("evals_run", {}),
    ):
        with pytest.raises(ValueError):
            app.handle(action, body)


def test_a_model_failure_is_said_in_plain_words(made):
    app = made(Gateway(ProviderError(FailureKind.NOT_CONFIGURED)))
    with pytest.raises(ValueError, match="No answer"):
        app.handle("rewrite", {"draft": "Hello."})


def test_testing_a_model_reports_the_local_one_by_name(made):
    from ghostcursor.providers import parse_teach_plan
    from ghostcursor.workspace import task_skills

    app = made(Gateway(plan("Click File")))
    task_skills.save_skill(
        "save it",
        parse_teach_plan(json.dumps(plan("Click File"))),
        dest_dir=app.skills_dir,
    )
    text = app.handle("evals_run", {})["text"]
    assert (
        text.startswith("Model on this computer: 100%") and "Your accounts" not in text
    )
    assert app.ws.gateway.providers == [("ollama",)]


def test_team_rules_leave_out_sensitive_and_unreviewed_facts(made, tmp_path):
    from ghostcursor.workspace.knowledge import Knowledge

    app = made(Gateway())
    app.ws.knowledge = store = Knowledge(tmp_path / "k.sqlite")
    for text, reviewed, secret in (
        ("Permits need two signatures", True, False),
        ("Draft idea for later", False, False),
        ("Salary bands are private", True, True),
    ):
        fact = store.add_candidate(
            text,
            source="s",
            scope=app.ws.kb_scope,
            sensitivity="sensitive" if secret else "normal",
        )
        if reviewed:
            store.review(fact.fid)
    assert app.handle("check_rules", {})["rules"] == ["Permits need two signatures"]
    store.close()


def test_only_the_page_may_send_a_large_file(made):
    import threading

    from ghostcursor.workspace.app import MAX_BODY, make_server
    from tests.test_workspace_app import call

    app = made(Gateway())
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        big = {
            "name": "a.txt",
            "data": base64.b64encode(b"a" * (MAX_BODY + 9)).decode(),
        }
        status, body = call(port, "/api/file_text", big)
        assert status == 400 and b"100,000" in body  # read, then refused for its length
        assert call(port, "/api/file_text", big, token="wrong")[0] == 403
        assert call(port, "/api/ask_file", big)[0] == 403
    finally:
        server.shutdown()
        server.server_close()


def test_without_speech_parts_the_microphone_stays_shut(made, monkeypatch):
    """The packaged app leaves Whisper out: it must not open the microphone."""

    from ghostcursor.workspace import app as appmod

    real = appmod._voice_ready
    import importlib.util

    find = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda m, *a: None if m == "faster_whisper" else find(m, *a)
    )
    assert real() is False
    app = made(Gateway())
    for action in ("voice", "plan_from_video"):
        with pytest.raises(ValueError, match="not part of this build"):
            app.handle(action, {})
    source = appmod.Path(appmod.__file__).read_text(encoding="utf-8")
    assert "settings.listening() if _voice_ready() else (False, None)" in source


def test_offline_says_whose_choice_it_was(made, monkeypatch):
    from ghostcursor import policy, settings

    app = made(Gateway())
    monkeypatch.setattr(settings, "local_only", lambda: True)
    monkeypatch.setattr(policy, "org_max_egress", lambda: policy.PICTURES)
    assert "Settings, Setup" in app.ws.research("x", record=False)
    with pytest.raises(PermissionError, match="keep everything on this computer"):
        app.handle("read_link", {"url": "https://example.com"})
    monkeypatch.setattr(policy, "org_max_egress", lambda: policy.LOCAL)
    assert "organisation" in app.ws.research("x", record=False)


def test_a_rewrite_that_loses_the_month_is_caught():
    assert "June" in writing.warnings("Moved to 9 June.", "Moved to the 9th.")[0]


def test_a_crafted_word_file_is_given_up_on_at_the_text_limit():
    """Nested paragraphs used to copy the same text once per level, holding up
    every thread (the ESC poll too): a 2 KB file took seconds and 600 MB."""

    import tracemalloc

    text = "<w:r><w:t>" + "a" * 2_000_000 + "</w:t></w:r>"
    nested = docx(f"<w:document {W}>" + "<w:p>" * 300 + text + "</w:p>" * 300 + "</w:document>")
    flat = docx(word(*["a" * 50] * 5000))
    for crafted in (nested, flat):
        assert len(crafted) < 64 * 1024
        tracemalloc.start()
        try:
            with pytest.raises(ValueError, match="100,000"):
                documents.text_of("a.docx", crafted)
            assert tracemalloc.get_traced_memory()[1] < 5_000_000
        finally:
            tracemalloc.stop()
    # A little text inside a lot of nesting is still read once, not per level.
    small = docx(f"<w:document {W}>" + "<w:p>" * 300 + "<w:r><w:t>Once</w:t></w:r>" + "</w:p>" * 300 + "</w:document>")
    assert documents.text_of("a.docx", small) == "Once"


def test_a_file_is_not_read_beside_a_run(made):
    app = made(Gateway())
    app.busy = "Acting"
    with pytest.raises(ValueError, match="busy"):
        app.handle("file_text", {"name": "a.txt", "data": base64.b64encode(b"hi").decode()})
    app.busy = ""


def test_a_word_file_packed_another_way_is_refused():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_BZIP2) as package:
        package.writestr("word/document.xml", word("Hi"))
    with pytest.raises(ValueError):
        documents.text_of("a.docx", out.getvalue())
