"""More about the upload sandbox (twoface/sandbox.py): the details that could change without
test_sandbox.py noticing. Kept apart so that both files stay readable."""

import os
import sys

import pytest

from tests.api.test_sandbox import MIB, _settings  # noqa: F401 - _settings is a fixture
from twoface import sandbox

pytestmark = pytest.mark.skipif(not hasattr(os, "waitid"), reason="the sandbox needs os.waitid")


# --------------------------------------------------------------------------- the child's own peak


def test_on_linux_the_childs_peak_is_not_the_one_that_exec_keeps(monkeypatch, tmp_path):
    """getrusage's figure holds the server's peak too, so the child reads VmHWM."""
    import resource

    kept = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    status = tmp_path / "status"
    status.write_text("Name:\tpython\nVmPeak:\t  900000 kB\nVmHWM:\t    1234 kB\nVmRSS:\t    1000 kB\n")
    monkeypatch.setattr(sys, "platform", "linux")
    assert sandbox._own_peak(str(status)) == 1234 * 1024
    status.write_text("Name:\tpython\n")  # a system that does not say: too high is safe, 0 is not
    assert sandbox._own_peak(str(status)) >= kept > 0
    assert sandbox._own_peak(str(tmp_path / "gone")) >= kept


def test_the_childs_peak_does_not_carry_what_its_caller_has_held():
    """Only Linux keeps the figure across exec, so only there can this fail."""
    len(bytes([1]) * (400 * MIB))  # held and let go: this process's own peak is now over 400 MB
    usage: dict = {}
    sandbox.run("ping", b"", sandbox.Limits(memory_mb=sandbox.MAX_MB), usage=usage)
    assert usage["peak"] < 300 * MIB
