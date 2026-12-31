"""US market trading days, so report windows reach back past weekends and holidays."""
import datetime as dt

# Full-day NYSE closures (nyse.com). Early closes are trading days. Add 2029 before it starts:
# after the last year listed, only weekends are treated as closed.
HOLIDAYS = {dt.date.fromisoformat(d) for d in """
2026-12-25
2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24
2028-01-17 2028-02-21 2028-04-14 2028-05-29 2028-06-19 2028-07-04 2028-09-04 2028-11-23 2028-12-25
""".split()}


def previous_trading_day(day):
    """The last trading day before this date."""
    day -= dt.timedelta(days=1)
    while day.weekday() >= 5 or day in HOLIDAYS:
        day -= dt.timedelta(days=1)
    return day


def lookback_hours(day):
    """30 hours after a normal trading day, plus 24 for each closed day in between (78 on a normal Monday)."""
    return 30 + 24 * ((day - previous_trading_day(day)).days - 1)
