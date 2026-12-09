import subprocess

import pytest

from tests import powershell_helpers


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
