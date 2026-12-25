"""Shared fixtures — caches must not leak between tests.

The route cache (by OD pair) and the weather cache (by points + window)
would serve a previous test's data to the next one, so every test starts
cold and ends clean.
"""
import pytest

from routing.services import routing as rt
from routing.services import weather as wx


@pytest.fixture(autouse=True)
def _clear_caches():
    rt.clear_cache()
    wx.clear_cache()
    yield
    rt.clear_cache()
    wx.clear_cache()
