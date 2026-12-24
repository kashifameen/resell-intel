"""The tests' own safety net (conftest.py)."""

import gc

import httpx
import httpx2
import pytest
from fastapi import FastAPI


@pytest.mark.parametrize("web", [httpx, httpx2])
def test_no_test_reaches_the_internet(web):
    with pytest.raises(web.ConnectError, match="tests may not reach example.com"):
        web.get("https://example.com/")


@pytest.mark.parametrize("n", range(3))
def test_an_app_is_gone_after_its_test(client, n):
    """Kept in memory, some hundred apps made a test about speed fail now and then on GitHub."""
    gc.collect()
    assert sum(type(o) is FastAPI for o in gc.get_objects()) <= 3  # this one, the module's own and the last test's
