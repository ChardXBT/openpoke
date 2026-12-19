"""Behaviour tests for the shared user-timezone helpers."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import server.utils.timezones as timezones
from server.services.timezone_store import TimezoneStore


@pytest.fixture
def install_timezone_store(tmp_path, monkeypatch):
    """Install a real file-backed store rooted in tmp_path at the module boundary."""

    def install(contents=None):
        path = tmp_path / "timezone.txt"
        if contents is not None:
            path.write_text(contents, encoding="utf-8")
        store = TimezoneStore(path)
        monkeypatch.setattr(timezones, "get_timezone_store", lambda: store)
        return store

    return install


def test_get_user_timezone_name_returns_stored_timezone(install_timezone_store):
    store = install_timezone_store()
    store.set_timezone("America/Toronto")

    assert timezones.get_user_timezone_name() == "America/Toronto"


def test_get_user_timezone_name_uses_passed_default_when_file_is_missing(install_timezone_store):
    install_timezone_store()

    assert timezones.get_user_timezone_name() == "UTC"
    assert timezones.get_user_timezone_name("Europe/Lisbon") == "Europe/Lisbon"


def test_get_user_timezone_name_treats_empty_file_as_missing(install_timezone_store):
    install_timezone_store("   \n")

    assert timezones.get_user_timezone_name() == "UTC"


@pytest.mark.parametrize(
    "malformed",
    [
        "Not/AZone",
        "",
        "é/",
        "UTC\0x",
        "A" * 10_000,
    ],
)
def test_resolve_user_timezone_falls_back_for_malformed_stored_names(install_timezone_store, malformed):
    install_timezone_store(malformed)

    resolved = timezones.resolve_user_timezone("Europe/Lisbon")

    assert resolved.key == "Europe/Lisbon"


def test_resolve_user_timezone_returns_zoneinfo_for_stored_name(install_timezone_store):
    store = install_timezone_store()
    store.set_timezone("Asia/Tokyo")

    resolved = timezones.resolve_user_timezone()

    assert isinstance(resolved, ZoneInfo)
    assert resolved.key == "Asia/Tokyo"


def test_now_in_user_timezone_returns_current_instant_in_stored_timezone(install_timezone_store, monkeypatch):
    store = install_timezone_store()
    store.set_timezone("America/Toronto")
    fixed_utc = datetime(2024, 7, 1, 12, 30, 45, tzinfo=timezone.utc)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_utc.replace(tzinfo=None)
            return fixed_utc.astimezone(tz)

    monkeypatch.setattr(timezones, "datetime", FrozenDatetime)

    current = timezones.now_in_user_timezone()

    assert isinstance(current, datetime)
    assert current.tzinfo is not None
    assert current.utcoffset().total_seconds() == -4 * 3600
    assert current.replace(tzinfo=None) == datetime(2024, 7, 1, 8, 30, 45)
    assert current.astimezone(timezone.utc) == fixed_utc


def test_now_in_user_timezone_formats_output_and_empty_format(install_timezone_store, monkeypatch):
    install_timezone_store()
    fixed_utc = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_utc.astimezone(tz) if tz is not None else fixed_utc.replace(tzinfo=None)

    monkeypatch.setattr(timezones, "datetime", FrozenDatetime)

    assert timezones.now_in_user_timezone("%Y%m%d %H:%M ") == "20240102 03:04 "
    assert timezones.now_in_user_timezone("") == ""


def test_convert_to_user_timezone_treats_naive_datetime_as_utc(install_timezone_store):
    store = install_timezone_store()
    store.set_timezone("America/Toronto")

    converted = timezones.convert_to_user_timezone(datetime(2024, 7, 1, 12, 0, 0))

    assert converted.utcoffset().total_seconds() == -4 * 3600
    assert converted.replace(tzinfo=None) == datetime(2024, 7, 1, 8, 0, 0)
    assert converted.astimezone(timezone.utc) == datetime(2024, 7, 1, 12, 0, tzinfo=timezone.utc)


def test_convert_to_user_timezone_preserves_instant_across_dst(install_timezone_store):
    store = install_timezone_store()
    store.set_timezone("America/Toronto")
    source = datetime(2024, 1, 1, 12, 0, tzinfo=ZoneInfo("Europe/Lisbon"))

    converted = timezones.convert_to_user_timezone(source)

    assert converted.astimezone(timezone.utc) == source.astimezone(timezone.utc)
    assert converted.utcoffset().total_seconds() == -5 * 3600
    assert converted.replace(tzinfo=None) == datetime(2024, 1, 1, 7, 0)


def test_convert_to_user_timezone_falls_back_to_default_for_malformed_store(install_timezone_store):
    install_timezone_store("Not/AZone")
    source = datetime(2024, 3, 10, 7, 30, tzinfo=timezone.utc)

    converted = timezones.convert_to_user_timezone(source, default="Europe/Lisbon")

    assert converted.tzinfo is not None
    assert converted.utcoffset() == ZoneInfo("Europe/Lisbon").utcoffset(converted)
    assert converted.astimezone(timezone.utc) == source


@pytest.mark.parametrize(
    ("source", "stored_timezone"),
    [
        (datetime(1, 1, 1, 0, 0, tzinfo=timezone.utc), "America/New_York"),
        (datetime(9999, 12, 31, 23, 59, tzinfo=timezone.utc), "Asia/Tokyo"),
    ],
)
def test_convert_to_user_timezone_boundary_overflow_falls_back_to_utc_default(
    install_timezone_store, source, stored_timezone
):
    path_store = install_timezone_store()
    # Boundary datetimes cannot be represented after shifting into these zones. Write the
    # preference through the real store API, then use a timestamp whose conversion overflows.
    path_store.set_timezone(stored_timezone)

    converted = timezones.convert_to_user_timezone(source)

    assert converted == source
    assert converted.utcoffset() == timedelta(0)
