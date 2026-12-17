"""The address the harvester gives the sites it reads, and where it may appear.

The harvest names a contact in every request: in the User-Agent, and as the
``mailto`` that puts Crossref requests in its polite pool. That address is a
shared project mailbox, written once, in :data:`harvest.CONTACT_EMAIL`, so that
changing it is one edit and no copy goes stale. A run's logs are public on a
public repository, so they do not print every request URL either.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import pytest

from harvest import CONTACT_EMAIL, USER_AGENT
from harvest.cli import _configure_logging

ROOT = Path(__file__).resolve().parent.parent


class TestTheAddressIsWrittenOnce:
    def test_the_user_agent_carries_it(self) -> None:
        assert CONTACT_EMAIL in USER_AGENT

    def test_no_other_tracked_file_spells_it_out(self) -> None:
        """A second copy is how the last address outlived its owner's role:
        five files and one hard-coded call site each named it."""
        try:
            tracked = subprocess.run(
                ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True,
            ).stdout.decode().split("\0")
        except (OSError, subprocess.CalledProcessError):
            pytest.skip("not a git checkout")
        holders = []
        for name in filter(None, tracked):
            path = ROOT / name
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if CONTACT_EMAIL in text:
                holders.append(name)
        assert holders == ["harvest/__init__.py"]


class TestTheRunLogDoesNotListEveryRequest:
    @pytest.fixture(autouse=True)
    def _restore(self):
        logger = logging.getLogger("httpx")
        level = logger.level
        yield
        logger.setLevel(level)

    def test_httpx_request_lines_are_off_by_default(self) -> None:
        _configure_logging(verbose=False)
        assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
        assert logging.getLogger("httpx").isEnabledFor(logging.WARNING)

    def test_verbose_keeps_them_for_debugging_a_source(self) -> None:
        logging.getLogger("httpx").setLevel(logging.NOTSET)
        _configure_logging(verbose=True)
        # Not raised: httpx follows the root logger, which --verbose sets to DEBUG.
        assert logging.getLogger("httpx").level == logging.NOTSET
