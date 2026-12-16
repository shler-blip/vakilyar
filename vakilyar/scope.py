import re

from .extract import normalize


def _leap_year(year):
    # Jalali break interval 1210..1634; accepted input is only 1300..1499.
    # The next break is outside that range, so no end-of-interval correction
    # is needed. Do not extend the accepted range without revisiting this.
    return ((year - 1210 + 1) % 33 - 1) % 4 == 0


def jalali_date(value):
    text = normalize(value).replace('-', '/')
    match = re.fullmatch(r'(1[34]\d{2})/(\d{1,2})/(\d{1,2})', text)
    if not match:
        raise ValueError('invalid date format')
    year, month, day = map(int, match.groups())
    last_day = 31 if month <= 6 else 30 if month <= 11 or _leap_year(year) else 29
    if not 1 <= month <= 12 or not 1 <= day <= last_day:
        raise ValueError('invalid date components')
    return f'{year:04}/{month:02}/{day:02}'


CATEGORY_LABELS = {'current': 'جاری', 'archived': 'مختومه'}
