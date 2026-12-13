"""Release check and update for the team server.

    python deposits_update.py check     prints the newest release; exit 0 when it is newer than VERSION
    python deposits_update.py apply     stop the server (server.pid), copy the newest release over this folder,
                                        install packages, upgrade the db, start run_server.sh / .bat again

Kept on update: .env, .venv, backups/, the db, server.pid, server.log. RELEASES (env TEAMSERVER_RELEASES)
is the GitHub repo URL; its /releases/latest redirects to /releases/tag/<tag>.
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

VERSION = '1.0.0'
RELEASES = os.environ.get('TEAMSERVER_RELEASES') or 'https://github.com/Fumlop/EDRhinoSpotterTeamServer'
HERE = os.path.dirname(os.path.abspath(__file__))
PID_FILE = os.path.join(HERE, 'server.pid')
KEEP = ('.env', '.venv', 'backups', 'server.pid', 'server.log', '.git')
TIMEOUT_S = 20


def _numbers(tag):
    """'v1.2.3' -> (1, 2, 3); None when the tag is not X.Y.Z."""
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', tag or '')
    return tuple(int(n) for n in match.groups()) if match else None


def latest():
    """Tag of the newest release, or None (no network, no release, not X.Y.Z)."""
    try:
        with urllib.request.urlopen(f'{RELEASES}/releases/latest', timeout=TIMEOUT_S) as answer:
            final = answer.geturl()
    except OSError:
        return None
    match = re.search(r'/releases/tag/([^/?#]+)$', final)
    return match.group(1) if match and _numbers(match.group(1)) else None


def newer(tag):
    """Whether `tag` is a release after VERSION."""
    return _numbers(tag) is not None and _numbers(tag) > _numbers(VERSION)


def _stop():
    """End the process in server.pid and wait up to 10 s. False when it was not running."""
    try:
        pid = int(open(PID_FILE, encoding='utf-8').read().strip())
    except (OSError, ValueError):
        return False
    if not _alive(pid):
        return False
    os.kill(pid, signal.SIGTERM)            # Windows: TerminateProcess
    for _ in range(100):
        if not _alive(pid):
            break
        time.sleep(0.1)
    return True


def _alive(pid):
    """Whether process `pid` runs."""
    if os.name == 'nt':                     # OpenProcess + GetExitCodeProcess; 259 = STILL_ACTIVE
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return code.value == 259
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _copy(tag):
    """Download the release zip of `tag` and copy its files over HERE, KEEP left alone."""
    with urllib.request.urlopen(f'{RELEASES}/archive/refs/tags/{tag}.zip', timeout=TIMEOUT_S) as answer:
        archive = zipfile.ZipFile(io.BytesIO(answer.read()))
    for name in archive.namelist():
        parts = name.split('/', 1)          # GitHub wraps everything in <repo>-<tag>/
        if len(parts) < 2 or not parts[1] or name.endswith('/'):
            continue
        relative = parts[1]
        if relative.split('/')[0] in KEEP or relative.startswith('ed_deposits.db') or '..' in relative.split('/'):
            continue
        target = os.path.join(HERE, *relative.split('/'))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with archive.open(name) as src, open(target, 'wb') as dst:
            shutil.copyfileobj(src, dst)
    if os.name != 'nt':
        for script in ('install.sh', 'run_server.sh', 'update.sh'):
            path = os.path.join(HERE, script)
            if os.path.exists(path):
                os.chmod(path, 0o755)


def _start():
    """run_server.sh / run_server.bat in the background, output appended to server.log."""
    log = open(os.path.join(HERE, 'server.log'), 'ab')
    if os.name == 'nt':
        subprocess.Popen(['cmd', '/c', os.path.join(HERE, 'run_server.bat')], cwd=HERE, stdout=log, stderr=log,
                         creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS)
    else:
        subprocess.Popen([os.path.join(HERE, 'run_server.sh')], cwd=HERE, stdout=log, stderr=log, start_new_session=True)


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
    was_running = _stop()
    print('Server stopped.' if was_running else 'Server was not running (no server.pid).')
    _copy(tag)
    print(f'Files of {tag} copied; .env, db and backups kept.')
    install = ['sh', os.path.join(HERE, 'install.sh')] if os.name != 'nt' else ['cmd', '/c', os.path.join(HERE, 'install.bat')]
    subprocess.run(install, cwd=HERE, check=True)
    if was_running:
        _start()
        print('Server started again; output in server.log.')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
