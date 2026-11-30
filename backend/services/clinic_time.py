from datetime import datetime
from zoneinfo import ZoneInfo

from config.settings import settings


def clinic_time(value: datetime) -> datetime:
    zone = ZoneInfo(settings.CLINIC_TIMEZONE)
    return value.astimezone(zone) if value.tzinfo else value.replace(tzinfo=zone)


def appointment_storage_time(value: datetime, *, sqlite: bool) -> datetime:
    local = clinic_time(value)
    return local.replace(tzinfo=None) if sqlite else local
