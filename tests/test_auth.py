import pytest

from app.auth import FREE_ATTEMPTS, LOCKOUT_MAX, LOCKOUT_START, Auth, Locked


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_disabled_without_pin():
    auth = Auth("")
    assert not auth.enabled
    assert auth.login("") is None


def test_login_check_logout():
    auth = Auth("246810")
    assert auth.login("000000") is None
    token = auth.login("246810")
    assert token and auth.check(token)
    assert not auth.check("forged") and not auth.check(None)
    auth.logout(token)
    assert not auth.check(token)


def test_session_expires():
    clock = Clock()
    auth = Auth("246810", session_ttl=100, clock=clock)
    token = auth.login("246810")
    clock.t += 99
    assert auth.check(token)
    clock.t += 2
    assert not auth.check(token)


def test_lockout_grows_and_is_capped():
    clock = Clock()
    auth = Auth("246810", clock=clock)
    for _ in range(FREE_ATTEMPTS - 1):
        assert auth.login("1") is None
    assert auth.login("1") is None  # this one starts the lockout
    with pytest.raises(Locked) as e:
        auth.login("246810")  # even the right PIN waits
    assert e.value.retry_in == LOCKOUT_START
    clock.t += LOCKOUT_START
    auth.login("1")
    with pytest.raises(Locked) as e:
        auth.login("1")
    assert e.value.retry_in == 2 * LOCKOUT_START
    for _ in range(10):
        clock.t += LOCKOUT_MAX
        auth.login("1")
    with pytest.raises(Locked) as e:
        auth.login("246810")
    assert e.value.retry_in == LOCKOUT_MAX


def test_right_pin_resets_failures():
    clock = Clock()
    auth = Auth("246810", clock=clock)
    for _ in range(FREE_ATTEMPTS - 1):
        auth.login("1")
    assert auth.login("246810")
    for _ in range(FREE_ATTEMPTS - 1):
        assert auth.login("1") is None  # no lockout yet


def test_short_pin_warns(caplog):
    Auth("1234")
    assert "shorter" in caplog.text
