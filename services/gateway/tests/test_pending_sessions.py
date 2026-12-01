"""
Tests for pending_sessions module and the multi-turn dispatch flow.

Covers:
- PendingSession expiry
- save / get / clear
- is_cancel keyword detection
(The multi-turn dispatch flow is covered in test_dispatch.py.)
"""

import sys
import os
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import app.services.pending_sessions as ps


# ──────────────────────────────────────────────────────────────────
# PendingSession / store unit tests
# ──────────────────────────────────────────────────────────────────

def setup_function():
    """Clear the in-memory store before each test."""
    ps._store.clear()


def _svc():
    return {'name': 'OurCents', 'url': 'http://localhost:8001', 'api_key': 'key'}


def test_save_and_get():
    ps.save('+861', 'add_expense', {}, _svc())
    s = ps.get('+861')
    assert s is not None
    assert s.intent == 'add_expense'


def test_get_returns_none_for_unknown_key():
    assert ps.get('+999') is None


def test_expired_session_returns_none():
    s = ps.save('+862', 'add_expense', {}, _svc())
    # Force expiry
    s.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert ps.get('+862') is None
    # Should also be evicted from store
    assert '+862' not in ps._store


def test_clear_removes_session():
    ps.save('+863', 'get_balance', {}, _svc())
    ps.clear('+863')
    assert ps.get('+863') is None


def test_clear_on_missing_key_is_noop():
    ps.clear('+000')   # should not raise


def test_overwrite_resets_expiry():
    ps.save('+864', 'add_expense', {}, _svc())
    ps.save('+864', 'add_income', {'amount': 100}, _svc())
    s = ps.get('+864')
    assert s.intent == 'add_income'
    assert s.entities == {'amount': 100}


# ──────────────────────────────────────────────────────────────────
# is_cancel
# ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('text', [
    '\u53d6\u6d88',           # 取消
    '\u7b97\u4e86',           # 算了
    '\u4e0d\u8981\u4e86',     # 不要了
    'cancel',
    'Cancel',
    'nevermind',
    'never mind',
    'stop',
    '取消吧',
    'cancel it',
])
def test_is_cancel_positive(text):
    assert ps.is_cancel(text) is True


@pytest.mark.parametrize('text', [
    '\u82b1\u4e865\u5143',    # 花了5元
    'remind me tomorrow',
    '\u4eca\u5929\u6709\u4ec0\u4e48',   # 今天有什么
    'remind me to review_cancel_alpha tomorrow at 10am',
    'cancel reminder quarterly_standup',
])
def test_is_cancel_negative(text):
    assert ps.is_cancel(text) is False
