"""Log files of the server: logs/server-<date>.<n>.log beside it (LOG_DIR). A new file each day
and once one holds LOG_MB MB; LOG_DAYS days and at most LOG_DAYS files are kept.

Dated names instead of a rename: Windows refuses to rename a file another program has open.
"""
import contextlib
import datetime
import logging
import os
import re
import stat

import deposits_config

_HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = deposits_config.get('LOG_DIR', os.path.join(_HERE, 'logs'))

# Days kept, and files kept: a flood fills LOG_DAYS * LOG_MB MB at most.
LOG_DAYS = deposits_config.get('LOG_DAYS', 14)
LOG_MB = deposits_config.get('LOG_MB', 10)

FORMAT = '%(asctime)s %(levelname)s %(message)s'
_NAME = re.compile(r'server-(\d{4}-\d\d-\d\d)\.(\d+)\.log')
_KEY_LINK = re.compile(r'/key/.*')

logger = logging.getLogger('deposits_server')


def _today():
    """Local date, as in the log lines."""
    return datetime.date.today()


class DayFiles(logging.Handler):
    """Writes each record to server-<date>.<n>.log in `folder`; `days` and `max_bytes` as
    LOG_DAYS and LOG_MB. Raises OSError when `folder` cannot be written."""

    def __init__(self, folder, days, max_bytes):
        super().__init__()
        self.folder = folder
        self.days = days
        self.max_bytes = max_bytes
        self.day = None
        self.file = None

        os.makedirs(folder, exist_ok=True)
        self._open(_today(), 0)

    def emit(self, record):
        try:
            line = (self.format(record) + '\n').encode('utf-8', 'backslashreplace')
            day = _today()

            if (self.file is None or day != self.day
                    or self.file.tell() + len(line) > self.max_bytes):
                self._open(day, len(line))

            self.file.write(line)
        except Exception:
            self.handleError(record)

    def _files(self):
        return log_files(self.folder)

    def _open(self, day, need):
        """Continue the newest file of `day`, or start the next one when `need` more bytes do
        not fit; then delete old files."""
        if self.file is not None:
            self.file.close()
            self.file = None

        date = day.isoformat()
        number = max((n for d, n, _ in self._files() if d == date), default=1)
        path = os.path.join(self.folder, f'server-{date}.{number}.log')
        size = os.path.getsize(path) if os.path.exists(path) else 0

        if size and size + need > self.max_bytes:
            path = os.path.join(self.folder, f'server-{date}.{number + 1}.log')

        self.file = open(path, 'ab', buffering=0)
        self.day = day
        self._prune(day)

    def _prune(self, day):
        """Delete files from before the last `days` days, and the oldest over `days` files."""
        oldest = (day - datetime.timedelta(days=self.days - 1)).isoformat()
        files = self._files()

        for index, (date, _, path) in enumerate(files):
            if date < oldest or index < len(files) - self.days:
                # Open in another program on Windows: the next new file tries again.
                with contextlib.suppress(OSError):
                    os.remove(path)


def log_files(folder):
    """(date, n, path) of every log file in `folder`, oldest first."""
    found = []
    for name in os.listdir(folder):
        match = _NAME.fullmatch(name)
        if match:
            found.append((match.group(1), int(match.group(2)), os.path.join(folder, name)))

    return sorted(found)


def newest_file():
    """Path of the newest log file in LOG_DIR; None without one or when LOG_DIR cannot be read."""
    try:
        found = log_files(LOG_DIR)
    except OSError:
        return None

    return found[-1][2] if found else None


def _is_file(stream):
    """Whether `stream` is redirected to a file (update.sh: server.log)."""
    try:
        return stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
    except (AttributeError, OSError, ValueError):
        return False


def _hide_key_link(record):
    """Filter of uvicorn.access: the token of a key link nobody opened yet would open it."""
    if isinstance(record.args, tuple):
        record.args = tuple(_KEY_LINK.sub('/key/...', value) if isinstance(value, str) else value
                            for value in record.args)

    return True


def start():
    """Server and uvicorn log into DayFiles. A terminal, pipe or journal keeps its output; one
    redirected to a file ends here, nothing would ever shorten that file."""
    logging.getLogger('uvicorn.access').addFilter(_hide_key_link)

    try:
        handler = DayFiles(LOG_DIR, LOG_DAYS, LOG_MB * 1024 * 1024)
    except OSError as exc:
        logger.error(f'no log files: LOG_DIR cannot be written ({type(exc).__name__}); '
                     f'log stays on the console')
        return

    handler.setFormatter(logging.Formatter(FORMAT))
    logger.info(f'log files: {os.path.basename(os.path.normpath(LOG_DIR))}/server-<date>.<n>.log')

    # uvicorn and uvicorn.access do not propagate to the root logger.
    for name in (None, 'uvicorn', 'uvicorn.access'):
        target = logging.getLogger(name)

        for console in list(target.handlers):
            if isinstance(console, logging.StreamHandler) and _is_file(console.stream):
                target.removeHandler(console)

        target.addHandler(handler)
