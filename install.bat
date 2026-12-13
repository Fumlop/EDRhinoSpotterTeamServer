@echo off
rem First setup or update: .venv with requirements.txt, .env from example.env, database created or upgraded.
rem Run again after an update; it keeps .env, the database and the keys.
cd /d "%~dp0"
set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 13))" 2>nul || (echo Python 3.13 or newer not found. Install it from python.org and run again. & exit /b 1)
if not exist .venv\Scripts\python.exe %PY% -m venv .venv || (echo Could not create .venv. & exit /b 1)
.venv\Scripts\python.exe -m pip install -q --upgrade pip
.venv\Scripts\python.exe -m pip install -q -r requirements.txt || (echo Package install failed, see above. & exit /b 1)
if exist .env goto envdone
copy example.env .env >nul
for /f %%p in ('.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(18))"') do echo ADMIN_PASSWORD=%%p>> .env
echo Created .env from example.env with an admin password - change port or limits there if needed.
:envdone
.venv\Scripts\python.exe -c "import deposits_orm, sys; sys.exit(0 if deposits_orm.missing_columns() == [] else 1)" 2>nul && (echo Database up to date.& goto next)
.venv\Scripts\python.exe -c "import deposits_orm, sqlalchemy, sys; sys.exit(0 if sqlalchemy.inspect(deposits_orm.engine).get_table_names() else 1)" 2>nul && (.venv\Scripts\python.exe deposits_cli.py upgrade & goto next)
.venv\Scripts\python.exe deposits_cli.py init
:next
echo.
.venv\Scripts\python.exe -c "import deposits_admin as a; print(f'Admin UI: http://{a.HOST}:{a.PORT}/ once the server runs, password: ADMIN_PASSWORD in .env' if a.PASSWORD else 'Admin UI off: set ADMIN_PASSWORD in .env (12+ characters) and restart the server.')"
echo Next:
echo   run_server.bat                                        (start; put an https proxy in front, see README.md)
echo   add commanders in the admin UI, or: .venv\Scripts\python.exe deposits_cli.py add "CMDR Name"
