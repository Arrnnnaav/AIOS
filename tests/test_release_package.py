"""The zip a trial laptop gets: packed here, installed from a path with
spaces by double-clicking Install.cmd (Windows PowerShell 5.1, no Python)."""

import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is not installed")
def test_the_release_zip_holds_everything_a_laptop_needs(tmp_path):
    build = tmp_path / "build"
    (build / "_internal").mkdir(parents=True)
    (build / "Orbyn.exe").write_text("exe", encoding="utf-8")
    (build / "_internal" / "lib.dll").write_text("dll", encoding="utf-8")
    store = tmp_path / "ollama"
    manifest = store / "manifests/registry.ollama.ai/library/tiny/1b"
    manifest.parent.mkdir(parents=True)
    (store / "blobs").mkdir()
    for name in ("sha256-aa", "sha256-bb", "sha256-other"):
        (store / "blobs" / name).write_text(name, encoding="utf-8")
    manifest.write_text(
        '{"config":{"digest":"sha256:aa"},"layers":[{"digest":"sha256:bb"}]}', encoding="utf-8"
    )
    out = tmp_path / "out"

    def pack(*extra):
        return subprocess.run(
            ["pwsh", "-NoProfile", "-File", str(ROOT / "tools" / "make_release.ps1"),
             "-SourceDir", str(build), "-OutputDir", str(out), *extra],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "OLLAMA_MODELS": str(store)},
        )  # fmt: skip

    assert pack("-Model", "absent:1b").returncode != 0
    done = pack("-Model", "tiny:1b")
    assert done.returncode == 0, done.stderr
    (made,) = out.glob("*.zip")
    names = [n.replace("\\", "/").split("/", 1)[1] for n in zipfile.ZipFile(made).namelist()]
    assert {
        "Install.cmd", "Uninstall.cmd", "Install-Orbyn.ps1", "INSTALL.txt", "TRIAL.md",
        "Orbyn/Orbyn.exe", "Orbyn/_internal/lib.dll",
        "models/blobs/sha256-aa", "models/blobs/sha256-bb",
        "models/manifests/registry.ollama.ai/library/tiny/1b",
    } <= set(names)  # fmt: skip
    assert "models/blobs/sha256-other" not in names  # only the model asked for
    voice = tmp_path / "voice"
    (voice / "hub").mkdir(parents=True)
    (voice / "hub" / "model.bin").write_text("w", encoding="utf-8")
    setup = tmp_path / "Setup.exe"
    setup.write_text("s", encoding="utf-8")
    all_of_it = ("-Folder", "-Model", "tiny:1b", "-VoiceDir", str(voice), "-OllamaSetup", str(setup))
    assert pack(*all_of_it).returncode != 0  # no wake word there: said, not left out
    (voice / "kws").mkdir()
    (voice / "kws" / "tokens.txt").write_text("t", encoding="utf-8")
    done = pack(*all_of_it)
    assert done.returncode == 0, done.stderr
    (folder,) = (p for p in out.iterdir() if p.is_dir())
    for name in ("Install.cmd", "Orbyn/Orbyn.exe", "OllamaSetup.exe", "voice/hub/model.bin",
                 "voice/kws/tokens.txt", "models/blobs/sha256-aa"):  # fmt: skip
        assert (folder / name).is_file(), name
        assert name.replace("/", "\\") in (folder / "SHA256SUMS.txt").read_text(encoding="utf-8-sig")
    digest = (out / (made.name + ".sha256")).read_text(encoding="ascii").split()[0]
    import hashlib

    assert hashlib.sha256(made.read_bytes()).hexdigest() == digest


def test_install_cmd_works_from_a_folder_with_spaces(tmp_path):
    """Runs a stand-in installer: the real one would touch the Start menu."""

    kit = tmp_path / "My Downloads (1)" / "Orbyn & kit"
    (kit / "Orbyn").mkdir(parents=True)
    for name in ("Install.cmd", "Uninstall.cmd"):
        shutil.copy(ROOT / "tools" / name, kit / name)
    (kit / "Install-Orbyn.ps1").write_text(
        "param([switch]$Uninstall, [string]$SourceDir)\n"
        "Set-Content -LiteralPath (Join-Path $PSScriptRoot 'ran.txt') -Value \"$Uninstall|$SourceDir\"\n"
        "if (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'fail')) { throw 'no' }\n",
        encoding="utf-8",
    )

    def run(name):
        return subprocess.run(
            [str(kit / name)], cwd=tmp_path, capture_output=True, text=True, timeout=60,
            stdin=subprocess.DEVNULL, env={**os.environ, "ORBYN_QUIET": "1"},
        )  # fmt: skip

    early = run("Install.cmd")  # not unzipped: no exe beside it
    assert early.returncode == 1 and "Unzip the whole folder" in early.stdout
    (kit / "Orbyn" / "Orbyn.exe").write_text("exe", encoding="utf-8")
    assert run("Install.cmd").returncode == 0
    ran, source = (kit / "ran.txt").read_text(encoding="utf-8-sig").strip().split("|")
    assert ran == "False" and Path(source) == kit / "Orbyn"
    assert run("Uninstall.cmd").returncode == 0
    # The complete pack: models go where Orbyn and Ollama look for them, and an
    # Ollama that will not install never undoes the rest.
    for name in ("voice/hub/m/a.bin", "voice/kws/d/tokens.txt", "models/blobs/sha256-aa"):
        (kit / name).parent.mkdir(parents=True, exist_ok=True)
        (kit / name).write_text("x", encoding="utf-8")
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe", kit / "OllamaSetup.exe")
    home = tmp_path / "new home"
    home.mkdir()
    done = subprocess.run(
        [str(kit / "Install.cmd")], cwd=tmp_path, capture_output=True, text=True, timeout=60,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "ORBYN_QUIET": "1", "USERPROFILE": str(home), "LOCALAPPDATA": str(home / "local")},
    )  # fmt: skip
    assert done.returncode == 0 and "Done" in done.stdout, done.stdout
    assert "Ollama was not installed" in done.stdout
    for name in (".cache/huggingface/hub/m/a.bin", "local/GhostCursor/kws/d/tokens.txt", ".ollama/models/blobs/sha256-aa"):
        assert (home / name).is_file(), name
    (kit / "fail").write_text("", encoding="utf-8")
    assert run("Install.cmd").returncode == 1  # a failed install never says "Done"


@pytest.mark.parametrize("name", ["Install-Orbyn.ps1", "Install.cmd", "Uninstall.cmd"])
def test_laptop_scripts_are_plain_ascii(name):
    """Windows PowerShell 5.1 reads a UTF-8 script without a mark as ANSI."""

    (ROOT / "tools" / name).read_bytes().decode("ascii")
