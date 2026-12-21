from datetime import datetime
from unittest.mock import Mock
from app.bot.functions import validating
import pytest


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 21, 12, tzinfo=validating.MOSCOW_TZ)
    monkeypatch.setattr(validating, "datetime", clock)


@pytest.mark.asyncio
class TestValidateDatePair:
    async def test_valid_date_pairs(self):
        for value in ("01.12.2026 21.12.2026", "29.02.2024 01.03.2024", "01.01.2026 01.01.2026"):
            result = await validating.validate_date_pair(value)
            assert result.validation_status, value

    async def test_invalid_format(self):
        for value in ("", "2026-01-01 2026-02-01", "1.01.2026 02.01.2026", "01.01.2026"):
            result = await validating.validate_date_pair(value)
            assert not result.validation_status, value
            assert "формат" in result.status_description

    async def test_invalid_calendar_dates(self):
        for value in (
            "01.13.2026 01.12.2026", "01.01.2026 01.00.2026",
            "00.01.2026 10.01.2026", "01.01.2026 32.01.2026",
            "29.02.2025 01.03.2025", "01.02.2026 30.02.2026",
            "31.04.2026 01.05.2026", "01.04.2026 31.04.2026",
        ):
            result = await validating.validate_date_pair(value)
            assert not result.validation_status, value

    async def test_future_and_reversed_dates(self):
        for value, expected in (
            ("22.12.2026 23.12.2026", "Первая дата"),
            ("01.12.2026 22.12.2026", "Вторая дата"),
            ("20.12.2026 01.12.2026", "раньше первой"),
        ):
            result = await validating.validate_date_pair(value)
            assert not result.validation_status
            assert expected in result.status_description
