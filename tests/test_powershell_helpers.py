import subprocess
from types import SimpleNamespace

import pytest

from tests import conftest, powershell_helpers


@pytest.mark.skipif(not powershell_helpers.HAS_PWSH, reason="pwsh not available")
def test_powershell_7_is_the_test_host():
    assert int(powershell_helpers.powershell_version().split(".")[0]) >= 7


def test_powershell_version_rejects_missing_pwsh(monkeypatch):
    monkeypatch.setattr(powershell_helpers, "PWSH", None)
    with pytest.raises(ValueError, match="pwsh.*not found"):
        powershell_helpers.powershell_version()


def test_powershell_version_rejects_old_host(monkeypatch):
    def old_host(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, "6.2.7\n", "")

    monkeypatch.setattr(powershell_helpers, "PWSH", "pwsh")
    monkeypatch.setattr(subprocess, "run", old_host)
    with pytest.raises(ValueError, match="required.*6.2.7"):
        powershell_helpers.powershell_version()


@pytest.fixture
def powershell_config(monkeypatch):
    monkeypatch.delenv("SPECKIT_TEST_REQUIRE_PWSH", raising=False)
    return SimpleNamespace(stash=pytest.Stash())


@pytest.mark.parametrize("required", [False, True], ids=["optional", "required"])
def test_configure_missing_pwsh(monkeypatch, powershell_config, required):
    monkeypatch.setattr(conftest, "HAS_PWSH", False)
    monkeypatch.setattr(powershell_helpers, "PWSH", None)
    if required:
        monkeypatch.setenv("SPECKIT_TEST_REQUIRE_PWSH", "1")
        with pytest.raises(pytest.UsageError, match="pwsh.*not found"):
            conftest.pytest_configure(powershell_config)
    else:
        conftest.pytest_configure(powershell_config)
        assert "pwsh not found on PATH" in conftest.pytest_report_header(powershell_config)

    assert conftest._PWSH_VERSION not in powershell_config.stash


@pytest.mark.parametrize("version", ["6.2.7", "7.5.11"], ids=["too-old", "supported"])
def test_configure_installed_pwsh(monkeypatch, powershell_config, version):
    monkeypatch.setattr(conftest, "HAS_PWSH", True)
    monkeypatch.setattr(conftest, "PWSH", "pwsh")
    monkeypatch.setattr(powershell_helpers, "PWSH", "pwsh")
    monkeypatch.setattr(
        subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(command, 0, version + "\n", "")
    )
    if version == "6.2.7":
        with pytest.raises(pytest.UsageError, match="required.*6.2.7"):
            conftest.pytest_configure(powershell_config)
        assert conftest._PWSH_VERSION not in powershell_config.stash
    else:
        conftest.pytest_configure(powershell_config)
        assert powershell_config.stash[conftest._PWSH_VERSION] == version
        assert conftest.pytest_report_header(powershell_config) == f"PowerShell {version} (pwsh)"
