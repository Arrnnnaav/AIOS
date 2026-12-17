"""Every way a model can fail is said as what the person can do."""

from ghostcursor.providers.errors import FailureKind, ProviderError
from ghostcursor.workspace.session import why_unavailable


def test_each_failure_says_what_to_do():
    said = {k: why_unavailable(ProviderError(k)) for k in FailureKind}
    assert "key" in said[FailureKind.AUTH_FAILED]
    assert "too long" in said[FailureKind.TIMEOUT]
    assert "request limit" in said[FailureKind.BUDGET_EXCEEDED]
    assert "Settings" in said[FailureKind.NOT_CONFIGURED]
    for text in said.values():  # no codes or library names
        assert "_" not in text and "Error" not in text and "HTTP" not in text
