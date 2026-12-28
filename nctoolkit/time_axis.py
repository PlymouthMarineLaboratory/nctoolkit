import re

import cftime
import netCDF4

# units of the time steps, and the units CDO should store the times in.
# CDO would otherwise store months and years as they are, which xarray cannot read
UNITS = {
    "second": "seconds",
    "minute": "minutes",
    "hour": "hours",
    "day": "days",
    "week": "days",
    "month": "days",
    "year": "days",
}


def parse_start(start):
    """Get the year, month, day, hour, minute and second of a date"""
    if isinstance(start, str):
        found = re.fullmatch(
            r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T ]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?",
            start.strip(),
            re.A,
        )
        if found is None:
            raise ValueError(
                f'{start} is not a valid start. Use the form "YYYY-MM-DD" or "YYYY-MM-DD HH:MM:SS"'
            )
        return [int(x or 0) for x in found.groups()]

    # datetime, pandas and cftime dates
    if all(hasattr(start, x) for x in ["year", "month", "day"]):
        return [int(getattr(start, x, 0)) for x in ["year", "month", "day", "hour", "minute", "second"]]

    raise TypeError("start must be a str or a datetime")


def parse_step(step):
    """Get the number and the units of a time step"""
    if not isinstance(step, str):
        raise TypeError('step must be a str, such as "1 month" or "6 hours"')
    found = re.fullmatch(rf"(\d+)?\s*({'|'.join(UNITS)})s?", step.strip().lower(), re.A)
    if found is None:
        raise ValueError(
            f'{step} is not a valid step. Use a whole number of {", ".join(x + "s" for x in UNITS)}, such as "6 hours"'
        )
    number = int(found.group(1) or 1)
    if number == 0:
        raise ValueError("step must be more than 0")
    return number, found.group(2)


def file_calendar(ff):
    """The calendar of a file. This is standard if it does not say"""
    try:
        with netCDF4.Dataset(ff) as ds:
            for variable in ds.variables.values():
                calendar = getattr(variable, "calendar", None)
                if isinstance(calendar, str):
                    return calendar.lower()
    except OSError:
        pass
    return "standard"


def set_time_axis(self, start=None, step=None):
    """
    set_time_axis: Replace the times of a dataset with evenly spaced ones

    Use this when times are wrong or missing. The data does not change, and existing times are ignored.
    This only works on single file datasets.

    Parameters
    -------------
    start : str or datetime
        Time of the first time step. If a str, this must have the form "YYYY-MM-DD", "YYYY-MM-DD HH:MM"
        or "YYYY-MM-DD HH:MM:SS".
    step : str
        Time between time steps. This is a whole number followed by the units, which can be seconds, minutes,
        hours, days, weeks, months or years. For example "1 month", "6 hours" or "10 days".

    Notes
    -------------
    The calendar of the dataset is kept, so 29 February is skipped if it does not have leap years.
    Time bounds are removed, as they would no longer match the times.
    This is run straight away, along with any earlier commands, so that later methods use the new times.

    If monthly time steps start at the end of a month, they stay at the end where months are shorter.
    For example, 31 January is followed by 28 or 29 February and then 31 March.

    Examples
    -------------
    If you wanted monthly time steps, starting in January 2000, you would do this:

    >>> ds.set_time_axis(start="2000-01-01", step="1 month")

    If you wanted 6-hourly time steps, starting at midday:

    >>> ds.set_time_axis(start="2000-01-01 12:00", step="6 hours")

    """
    if start is None or step is None:
        raise ValueError("Please supply start and step")

    date = parse_start(start)
    number, units = parse_step(step)

    if len(self) == 0:
        raise ValueError("Failure due to empty dataset!")

    # there will only be one file if a merge is still to be run
    if len(self) > 1 and not self._merged:
        raise ValueError(
            "set_time_axis only works on single file datasets, as every file would get the same times. "
            "Please use a method such as merge first"
        )

    # CDO would accept dates that do not exist
    calendar = file_calendar(self[0])
    try:
        cftime.datetime(*date, calendar=calendar)
    except ValueError as error:
        raise ValueError(f"{start} does not exist in the {calendar} calendar") from error

    year, month, day, hour, minute, second = date
    time = f"{year:04d}-{month:02d}-{day:02d},{hour:02d}:{minute:02d}:{second:02d}"
    stored = UNITS[units]
    if units == "week":
        number, units = number * 7, "day"

    self.cdo_command(
        f"-setreftime,{time},{stored} -settaxis,{time},{number}{units}", ensemble=False
    )
    # some methods, such as subset, use the times in the files, which would still be the old ones
    self.run()
