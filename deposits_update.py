"""Release check and update for the team server.

    python deposits_update.py check     prints the newest release; exit 0 when it is newer
                                        than VERSION
    python deposits_update.py apply     stop the server (server.pid), copy the newest release
                                        over this folder, install packages, upgrade the db,
                                        start run_server.sh / .bat again

Kept on update: .env, .venv, backups/, logs/, the db, server.pid, server.log.
RELEASES (env TEAMSERVER_RELEASES) is the GitHub repo URL; its /releases/latest redirects to
/releases/tag/<tag>.
"""
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import zipfile

VERSION = '2.5.2'

# Newest release tag of the server's last check (deposits_server._update_check).
found = None

RELEASES = (os.environ.get('TEAMSERVER_RELEASES')
            or 'https://github.com/Fumlop/EDRhinoSpotterTeamServer')
HERE = os.path.dirname(os.path.abspath(__file__))

# PID_FILE: tests, a second server.
PID_FILE = os.environ.get('PID_FILE') or os.path.join(HERE, 'server.pid')

KEEP = ('.env', '.venv', 'backups', 'logs', 'server.pid', 'server.log', '.git')
TIMEOUT_S = 20

# Windows GetExitCodeProcess value of a process that still runs.
STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _numbers(tag):
    """'v1.2.3' -> (1, 2, 3); None when the tag is not X.Y.Z."""
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', tag or '')
    if not match:
        return None

    return tuple(int(n) for n in match.groups())


def latest():
    """Tag of the newest release, or None (no network, no release, not X.Y.Z)."""
    try:
        with urllib.request.urlopen(f'{RELEASES}/releases/latest', timeout=TIMEOUT_S) as answer:
            final = answer.geturl()
    except OSError:
        return None

    match = re.search(r'/releases/tag/([^/?#]+)$', final)
    if not match or not _numbers(match.group(1)):
        return None

    return match.group(1)


def newer(tag):
    """Whether `tag` is a release after VERSION."""
    return _numbers(tag) is not None and _numbers(tag) > _numbers(VERSION)


def _answers():
    """Whether the server answers /health on HOST:PORT of .env
    (0.0.0.0 / :: asked on 127.0.0.1)."""
    import deposits_config

    host = deposits_config.get('HOST', '127.0.0.1')
    if host in ('0.0.0.0', '::', ''):
        host = '127.0.0.1'

    url = f'http://{host}:{deposits_config.get("PORT", 9000)}/health'

    try:
        with urllib.request.urlopen(url, timeout=5) as answer:
            return answer.status == 200
    except OSError:
        return False


def _stop():
    """End the server: the pid in server.pid, only while /health answers (a stale file after a
    crash can name another process). Returns 'stopped', 'not running', 'unsure' (pid alive, no
    /health: a hung server or another process), or 'still running' after 10 s."""
    try:
        pid = int(open(PID_FILE, encoding='utf-8').read().strip())
    except (OSError, ValueError):
        return 'not running'

    if not _alive(pid):
        return 'not running'

    if not _answers():
        return 'unsure'

    # Windows: TerminateProcess.
    os.kill(pid, signal.SIGTERM)

    for _ in range(100):
        if not _alive(pid):
            return 'stopped'
        time.sleep(0.1)

    return 'still running'


def _alive(pid):
    """Whether process `pid` runs."""
    if os.name == 'nt':
        return _alive_windows(pid)

    try:
        os.kill(pid, 0)
    except OSError:
        return False

    return True


def _alive_windows(pid):
    """Whether process `pid` runs: OpenProcess + GetExitCodeProcess."""
    import ctypes

    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False

    code = ctypes.c_ulong()
    kernel.GetExitCodeProcess(handle, ctypes.byref(code))
    kernel.CloseHandle(handle)

    return code.value == STILL_ACTIVE


def _download(tag):
    """The release zip of `tag`. Raises OSError or zipfile.BadZipFile."""
    url = f'{RELEASES}/archive/refs/tags/{tag}.zip'

    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as answer:
        return zipfile.ZipFile(io.BytesIO(answer.read()))


def _target(root, name):
    """Where archive entry `name` goes below `root`, or None for an entry that is skipped:
    a folder, a KEEP entry, the db, or one that would land outside `root`."""
    # GitHub wraps everything in <repo>-<tag>/.
    parts = name.split('/', 1)
    if len(parts) < 2 or not parts[1] or name.endswith('/'):
        return None

    relative = parts[1]
    kept = relative.split('/')[0] in KEEP or relative.startswith('ed_deposits.db')
    if kept or '\\' in relative or ':' in relative:
        return None

    target = os.path.realpath(os.path.join(root, *relative.split('/')))
    if os.path.commonpath([root, target]) != root or target == root:
        return None

    return target


def _copy(archive):
    """Copy the files of `archive` over HERE, KEEP left alone; entries that would land outside
    HERE skipped."""
    root = os.path.realpath(HERE)

    for name in archive.namelist():
        target = _target(root, name)
        if target is None:
            continue

        os.makedirs(os.path.dirname(target), exist_ok=True)
        with archive.open(name) as src, open(target, 'wb') as dst:
            shutil.copyfileobj(src, dst)

    if os.name == 'nt':
        return

    for script in ('install.sh', 'run_server.sh', 'update.sh'):
        path = os.path.join(HERE, script)
        if os.path.exists(path):
            os.chmod(path, 0o755)


def _start():
    """run_server.sh / run_server.bat in the background; log in logs/ (deposits_log). Linux:
    the output before deposits_log.start() and a crash go to server.log. Windows: the server
    opens a console of its own (DETACHED_PROCESS), server.log stays empty."""
    log = open(os.path.join(HERE, 'server.log'), 'ab')

    if os.name == 'nt':
        command = ['cmd', '/c', os.path.join(HERE, 'run_server.bat')]
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        subprocess.Popen(command, cwd=HERE, stdout=log, stderr=log, creationflags=flags)
    else:
        command = [os.path.join(HERE, 'run_server.sh')]
        subprocess.Popen(command, cwd=HERE, stdout=log, stderr=log, start_new_session=True)


def _install(tag, archive, state):
    """Backup, copy `archive`, run install.sh / install.bat; start the server again when
    `state` is 'stopped'. Returns the exit code."""
    # .env read here, not on import of this module.
    import deposits_orm, deposits_util       # noqa: E401

    if os.path.exists(deposits_orm.DB_FILEPATH):
        print(f'Backup: {os.path.basename(deposits_util.backup())}')

    if os.name == 'nt':
        install = ['cmd', '/c', os.path.join(HERE, 'install.bat')]
    else:
        install = ['sh', os.path.join(HERE, 'install.sh')]

    code = 0
    try:
        _copy(archive)
        print(f'Files of {tag} copied; .env, db and backups kept.')
        subprocess.run(install, cwd=HERE, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f'Update failed ({type(exc).__name__}); see above. '
              f'The backup in backups/ holds the db from before.')
        code = 1

    if state == 'stopped':
        _start()
        print('Server started again; log in logs/.')

    return code


def main(argv):
    command = argv[1] if len(argv) > 1 else 'check'

    tag = latest()
    if tag is None:
        print('No release found (no network, or none published yet).')
        return 1

    if not newer(tag):
        print(f'Up to date: {VERSION} (newest release {tag}).')
        return 1

    if command == 'check':
        print(f'Update available: {tag} (running {VERSION}). Run update.sh / update.bat.')
        return 0

    try:
        archive = _download(tag)
    except (OSError, zipfile.BadZipFile) as exc:
        print(f'Download of {tag} failed ({type(exc).__name__}); nothing changed, '
              f'the server keeps running. Try again later.')
        return 1

    state = _stop()

    if state == 'still running':
        print('The server did not stop within 10 s; nothing changed. '
              'Stop it yourself, then run the update again.')
        return 1

    if state == 'unsure':
        print('server.pid names a running process that does not answer /health; nothing changed. '
              'Stop the server yourself, or delete server.pid if that process is not the server, '
              'then run the update again.')
        return 1

    print('Server stopped.' if state == 'stopped' else 'Server was not running.')

    return _install(tag, archive, state)


if __name__ == '__main__':
    sys.exit(main(sys.argv))
