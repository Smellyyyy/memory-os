"""`python -m kb` entry-point behaviour.

The hook path must never fail the calling hook: an unknown flag, a missing
subcommand or any exception has to come back as exit 0 with nothing on stdout.
"""

import subprocess
import sys


def _run(args):
    return subprocess.run(
        [sys.executable, "-m", "kb"] + args,
        capture_output=True,
        text=True,
    )


def test_hook_flag_swallows_argparse_error():
    proc = _run(["recall", "--hook", "--bogus-flag"])
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_hook_json_flag_swallows_argparse_error():
    proc = _run(["recall", "--hook-json", "--bogus-flag"])
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_version_flag_prints_version():
    proc = _run(["--version"])
    assert proc.returncode == 0
    assert proc.stdout.strip() == "1.0.0"


def test_unknown_flag_without_hook_still_fails():
    proc = _run(["--bogus-flag"])
    assert proc.returncode == 2
