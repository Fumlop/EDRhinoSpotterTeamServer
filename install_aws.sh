#!/bin/bash
# Install or update the team server on Amazon Linux 2023 (Lightsail, EC2).
#   sudo bash install_aws.sh            installs the release this script lies in
#   sudo bash install_aws.sh FOLDER     installs the release in FOLDER
#   sudo bash install_aws.sh FOLDER NAME   also https for the host name NAME, whose DNS points here;
#                                          kept for later runs (/etc/deposits_server/domain)
#   sudo bash install_aws.sh FOLDER NAME ADMIN_NAME   also the admin page on the internet, at
#                                          https://ADMIN_NAME, with password and authenticator code;
#                                          kept in /etc/deposits_server/admin_domain. Off again:
#                                          delete that file and run the script (ADMIN_TOTP stays:
#                                          the SSH tunnel then asks for the code, too)
# The release folder is only the source: delete it afterwards. Run again: settings, database, keys
# and backups are kept; when the new version does not answer, the old one and its database return.
#
# Updates itself every third day at 04:00 (deposits-upgrade.timer): system, Python packages, and the
# team server when GitHub has a newer release. Now: sudo systemctl start deposits-upgrade
# Last run: sudo journalctl -u deposits-upgrade
#
# /opt/deposits_server/<version>-<time>   program and .venv, owned by root; "current" links to it
# /etc/deposits_server/env        settings and admin password, root writes, the service reads
# /var/lib/deposits_server        database and backups/, service user only
# /var/log/deposits_server        logs, service user only
#
# nginx passes only POST /submit, POST / (as /submit), GET /health, GET /robots.txt and /key/
# (one-time links) to 127.0.0.1:9000. With NAME: https on port 443,
# certificate from Let's Encrypt (its terms are accepted, no mail address given), renewed by
# certbot-renew.timer; port 80 then only redirects and answers the renewal. Without NAME: plain
# http on port 80. Ports 9000 and 9001 (admin) listen on 127.0.0.1 only. "sudo deposits-phone"
# shows the authenticator key as a QR code.
set -euo pipefail

SVC=deposits-server
RUN_AS=deposits
APP=/opt/deposits_server
CONF=/etc/deposits_server
DATA=/var/lib/deposits_server
DB=$DATA/ed_deposits.db
LOGS=/var/log/deposits_server
ACME=/var/www/acme

fail() { echo "ERROR: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "run with sudo: sudo bash $0"
. /etc/os-release
[ "$ID:$VERSION_ID" = amzn:2023 ] || fail "made for Amazon Linux 2023, this is $PRETTY_NAME"

SRC=$(cd "${1:-$(dirname "$0")}" && pwd)
[ -f "$SRC/deposits_server.py" ] || fail "no deposits_server.py in $SRC: not a release folder"
VERSION=$(sed -nE "s/^VERSION *= *['\"]([0-9.]+)['\"].*/\1/p" "$SRC"/deposits_*.py | head -1)
[ -n "$VERSION" ] || fail "no VERSION in $SRC"
NEW=$APP/$VERSION-$(date -u +%Y%m%d%H%M%S)
DOMAIN=${2:-$(cat $CONF/domain 2>/dev/null || true)}
ADMIN_DOMAIN=${3:-$(cat $CONF/admin_domain 2>/dev/null || true)}
for name in $DOMAIN $ADMIN_DOMAIN; do
    [[ $name =~ ^([a-z0-9-]+\.)+[a-z]+$ ]] || fail "not a host name: $name"
done
if [ -n "$ADMIN_DOMAIN" ]; then
    [ -n "$DOMAIN" ] && [ "$DOMAIN" != "$ADMIN_DOMAIN" ] || fail "ADMIN_NAME needs a NAME, another one"
    # Before it the admin page had no login limit that works behind a proxy.
    [ -f "$SRC/deposits_login.py" ] || fail "$VERSION has no deposits_login.py: not for a public admin page"
fi

# dnf needs more than the 0.5 GB of the smallest server: killed without swap.
if [ "$(awk '/^MemTotal/ {print int($2/1024)}' /proc/meminfo)" -lt 900 ] && [ ! -e /swapfile ]; then
    echo "== 1 GB swap file"
    install -m 600 /dev/null /swapfile
    dd if=/dev/zero of=/swapfile bs=1M count=1024 status=none
    mkswap /swapfile >/dev/null
    echo '/swapfile none swap defaults 0 0' >> /etc/fstab
    swapon /swapfile
fi

echo "== System updates and packages"
dnf upgrade -y -q --releasever=latest
dnf install -y -q python3.13 python3.13-pip nginx dnf-utils ${DOMAIN:+certbot} ${ADMIN_DOMAIN:+qrencode}

echo "== SSH: keys only, no root login"
cat > /etc/ssh/sshd_config.d/00-deposits.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF
chmod 600 /etc/ssh/sshd_config.d/00-deposits.conf
sshd -t || { rm /etc/ssh/sshd_config.d/00-deposits.conf; fail "sshd refused the settings; removed them"; }
systemctl reload sshd

echo "== User and folders"
id "$RUN_AS" >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir "$DATA" --shell /sbin/nologin "$RUN_AS"
install -d -m 755 "$APP"
install -d -m 750 -o root -g "$RUN_AS" "$CONF"
install -d -m 700 -o "$RUN_AS" -g "$RUN_AS" "$DATA" "$LOGS"
[ -z "$DOMAIN" ] || echo "$DOMAIN" > "$CONF/domain"
[ -z "$ADMIN_DOMAIN" ] || echo "$ADMIN_DOMAIN" > "$CONF/admin_domain"

echo "== Program $VERSION"
mkdir "$NEW"
install -m 644 "$SRC"/deposits_*.py "$SRC/requirements.txt" "$SRC/example.env" "$NEW/"
install -m 644 "$0" "$NEW/install_aws.sh"
python3.13 -m venv "$NEW/.venv"
# Wheels only: no package code runs as root during the install.
"$NEW/.venv/bin/python" -m pip install -q --disable-pip-version-check --only-binary :all: -r "$NEW/requirements.txt"

if [ ! -f "$CONF/env" ]; then
    install -m 640 -o root -g "$RUN_AS" /dev/null "$CONF/env"
    cat > "$CONF/env" <<EOF
# Every key: $APP/current/example.env. Restart after a change: sudo systemctl restart $SVC
DEPOSITS_DB=$DB
LOG_DIR=$LOGS
ADMIN_PASSWORD=$(python3.13 -c 'import secrets; print(secrets.token_urlsafe(24))')
EOF
fi

[ -z "$DOMAIN" ] || grep -q '^TEAM_URL=.' "$CONF/env" || echo "TEAM_URL=https://$DOMAIN/submit" >> "$CONF/env"

if [ -n "$ADMIN_DOMAIN" ]; then
    grep -q '^ADMIN_TOTP=.' "$CONF/env" || python3.13 -c 'import base64, secrets
print("ADMIN_TOTP=" + base64.b32encode(secrets.token_bytes(20)).decode())' >> "$CONF/env"
    grep -q '^ADMIN_PROXY=.' "$CONF/env" || echo 'ADMIN_PROXY=127.0.0.1' >> "$CONF/env"
fi
# Own additions of this server (deposits_util.LOCAL_DIR), root's, read by the service.
install -d -o root -g "$RUN_AS" -m 750 "$CONF/local"
grep -q '^LOCAL_DIR=.' "$CONF/env" || echo "LOCAL_DIR=$CONF/local" >> "$CONF/env"

cat > /usr/local/sbin/deposits-phone <<EOF
#!/bin/sh
# The authenticator key of the admin page as a QR code and as text.
KEY=\$(sed -n 's/^ADMIN_TOTP=//p' $CONF/env)
[ -n "\$KEY" ] || { echo "No ADMIN_TOTP in $CONF/env"; exit 1; }
printf 'otpauth://totp/RhinoSpotter%%20admin?secret=%s&issuer=RhinoSpotter' "\$KEY" | qrencode -t ANSIUTF8
echo "Key to type in instead: \$KEY"
EOF
chmod 755 /usr/local/sbin/deposits-phone

# "sudo deposits ..." runs deposits_cli.py as the service user.
cat > /usr/local/sbin/deposits <<EOF
#!/bin/sh
cd $DATA && exec runuser -u $RUN_AS -- env DEPOSITS_ENV=$CONF/env PYTHONDONTWRITEBYTECODE=1 $APP/current/.venv/bin/python $APP/current/deposits_cli.py "\$@"
EOF
chmod 755 /usr/local/sbin/deposits

echo "== Service"
cat > /etc/systemd/system/$SVC.service <<EOF
[Unit]
Description=RhinoSpotter Team Server
After=network-online.target
Wants=network-online.target

[Service]
User=$RUN_AS
Group=$RUN_AS
WorkingDirectory=$APP/current
Environment=DEPOSITS_ENV=$CONF/env PID_FILE=/run/$SVC/server.pid PYTHONDONTWRITEBYTECODE=1
ExecStart=$APP/current/.venv/bin/uvicorn deposits_server:app --host 127.0.0.1 --port 9000 --limit-concurrency 20
Restart=on-failure
RestartSec=5
RuntimeDirectory=$SVC
UMask=0077
MemoryMax=300M
TasksMax=100

NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ReadWritePaths=$DATA $LOGS
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged @resources

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload

PREV=$(readlink "$APP/current" || true)
undo() {
    echo "ERROR: $VERSION does not work, last log lines:" >&2
    journalctl -u $SVC -n 30 --no-pager -o cat >&2
    [ -n "$PREV" ] || exit 1
    systemctl stop $SVC || true
    ln -sfn "$PREV" "$APP/current"
    if [ -f "$DATA/before-upgrade.db" ]; then
        rm -f "$DB" "$DB"-wal "$DB"-shm "$DB"-journal
        mv "$DATA/before-upgrade.db" "$DB"
    fi
    rm -rf "$NEW"
    systemctl start $SVC
    echo "ERROR: went back to $(basename "$PREV") and its database" >&2
    exit 1
}
trap undo EXIT
systemctl stop $SVC
ln -sfn "$NEW" "$APP/current"

if [ -f "$DB" ]; then
    chown "$RUN_AS:$RUN_AS" "$DB"
    cp -p "$DB" "$DATA/before-upgrade.db"
    deposits upgrade
else
    deposits init
fi
systemctl enable -q $SVC
systemctl start $SVC

echo "== Check"
answers() {
    for _ in $(seq 30); do
        curl -fsS -o /dev/null "$@" 2>/dev/null && return
        sleep 1
    done
    return 1
}
answers http://127.0.0.1:9000/health || fail "/health does not answer"
trap - EXIT
rm -f "$DATA/before-upgrade.db"

echo "== nginx"
SITE=/etc/nginx/conf.d/$SVC.conf
COMMON='server_tokens off;
    client_max_body_size 256k;
    client_header_timeout 10s;
    client_body_timeout 10s;'
PATHS='location = /submit {
        limit_except POST { deny all; }
        proxy_pass http://127.0.0.1:9000;
        proxy_set_header Host $host;
        proxy_read_timeout 60s;
    }
    # The same without /submit, for a shorter address in the plugin.
    location = / {
        limit_except POST { deny all; }
        proxy_pass http://127.0.0.1:9000/submit;
        proxy_set_header Host $host;
        proxy_read_timeout 60s;
    }
    location = /health {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:9000;
        access_log off;
    }
    # No crawler on any path (2.4.2).
    location = /robots.txt {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:9000;
        access_log off;
    }
    # Own additions of this server (2.4.2): files kept outside the repo, none is fine.
    include /etc/deposits_server/nginx-local*.conf;
    # One-time links to an access key (2.2.0); they stay out of the log.
    location ^~ /key/ {
        limit_except GET POST { deny all; }
        access_log off;
        proxy_pass http://127.0.0.1:9000;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
    location / { return 404; }'
RENEWAL="location ^~ /.well-known/acme-challenge/ { root $ACME; }"

# New site from stdin; the old one returns when nginx refuses it.
set_site() {
    [ ! -f "$SITE" ] || cp "$SITE" "$SITE.old"
    cat > "$SITE"
    if ! nginx -t -q; then
        rm "$SITE"
        [ ! -f "$SITE.old" ] || mv "$SITE.old" "$SITE"
        fail "nginx refused the new site; the old one stays"
    fi
    rm -f "$SITE.old"
    systemctl enable -q nginx
    systemctl reload-or-restart nginx
}

http_site() {
    set_site <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    $COMMON

    $RENEWAL
    $PATHS
}
EOF
}

# certificate NAME: from Let's Encrypt, unless there is one.
certificate() {
    [ ! -f "/etc/letsencrypt/live/$1/fullchain.pem" ] || return 0
    certbot certonly -n -q --webroot -w "$ACME" -d "$1" --agree-tos \
        --register-unsafely-without-email --deploy-hook "systemctl reload nginx" \
        || fail "no certificate for $1: does its DNS point here, is port 80 open? nginx unchanged"
}

tls() {
    echo "ssl_certificate /etc/letsencrypt/live/$1/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/$1/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:SSL:1m;"
}

# The visitor's address replaces what the visitor sent in X-Forwarded-For.
ADMIN_PROXY_TO='proxy_pass http://127.0.0.1:9001;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host "";
        proxy_set_header Forwarded "";'
admin_site() {
    cat <<EOF
server {
    listen 80;
    listen [::]:80;
    server_name $ADMIN_DOMAIN;
    $COMMON

    $RENEWAL
    location / { return 301 https://$ADMIN_DOMAIN\$request_uri; }
}
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name $ADMIN_DOMAIN;
    $(tls "$ADMIN_DOMAIN")
    $COMMON

    # One-time links stay out of the log.
    location ~ ^/(invite|key)/ {
        access_log off;
        $ADMIN_PROXY_TO
    }
    location / {
        $ADMIN_PROXY_TO
    }
}
EOF
}

# Port 443 without the right name (scanners by address): handshake refused.
https_site() {
    set_site <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    $COMMON

    $RENEWAL
    location / { return 301 https://$DOMAIN\$request_uri; }
}
server {
    listen 443 ssl default_server;
    listen [::]:443 ssl default_server;
    ssl_reject_handshake on;
}
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name $DOMAIN;
    $(tls "$DOMAIN")
    $COMMON

    $PATHS
}
$([ -z "$ADMIN_DOMAIN" ] || admin_site)
EOF
}

install -d -m 755 "$ACME"
URL=http://127.0.0.1
if [ -n "$DOMAIN" ]; then
    [ -f "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ] || http_site
    certificate "$DOMAIN"
    [ -z "$ADMIN_DOMAIN" ] || certificate "$ADMIN_DOMAIN"
    https_site
    systemctl enable -q --now certbot-renew.timer
    URL=https://$DOMAIN
    answers --resolve "$DOMAIN:443:127.0.0.1" "$URL/health" || fail "$URL/health does not answer"
    [ -z "$ADMIN_DOMAIN" ] || answers --resolve "$ADMIN_DOMAIN:443:127.0.0.1" "https://$ADMIN_DOMAIN/login" \
        || fail "https://$ADMIN_DOMAIN/login does not answer: journalctl -u $SVC"
else
    http_site
    answers "$URL/health" || fail "nginx does not answer"
fi

echo "== Updates every third day"
cat > /usr/local/sbin/deposits-upgrade <<'EOF'
#!/bin/bash
# Run by deposits-upgrade.timer; written by install_aws.sh.
set -euo pipefail
REPO=https://github.com/Fumlop/EDRhinoSpotterTeamServer
CURRENT=$(readlink -f /opt/deposits_server/current)
HAVE=$(basename "$CURRENT"); HAVE=${HAVE%-*}
SRC=$CURRENT

TAG=$(curl -fsSLI --retry 3 -o /dev/null -w '%{url_effective}' "$REPO/releases/latest" | sed 's|.*/||') || TAG=
if [[ ! $TAG =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "WARNING: newest release not found on GitHub (got '$TAG'); team server stays $HAVE"
elif [ "${TAG#v}" != "$HAVE" ] && [ "$(printf '%s\n' "$HAVE" "${TAG#v}" | sort -V | tail -1)" = "${TAG#v}" ]; then
    echo "Team server $HAVE -> ${TAG#v}"
    SRC=$(mktemp -d)
    trap 'rm -rf "$SRC"' EXIT
    curl -fsSL --retry 3 "$REPO/archive/refs/tags/$TAG.tar.gz" | tar xz -C "$SRC" --strip-components=1 --no-same-owner
else
    echo "Team server $HAVE is the newest"
fi

# Also without a new release: updates the system and the Python packages.
INSTALL=$SRC/install_aws.sh
[ -f "$INSTALL" ] || INSTALL=$CURRENT/install_aws.sh
bash "$INSTALL" "$SRC"

if ! needs-restarting -r >/dev/null; then
    echo "Restarting the machine for the system updates"
    shutdown -r +1
fi
EOF
chmod 755 /usr/local/sbin/deposits-upgrade
cat > /etc/systemd/system/deposits-upgrade.service <<'EOF'
[Unit]
Description=Update the system and the RhinoSpotter Team Server
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/deposits-upgrade
TimeoutStartSec=1h
EOF
# Days 1, 4, ... 31: 72 h apart, 24 to 72 h over the end of a month. Persistent: a missed run is
# made up for at the next start.
cat > /etc/systemd/system/deposits-upgrade.timer <<'EOF'
[Unit]
Description=Update every third day

[Timer]
OnCalendar=*-*-01/3 04:00:00 Europe/Berlin
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable -q --now deposits-upgrade.timer

# Older program folders; their data is in $DATA.
find "$APP" -mindepth 1 -maxdepth 1 -type d ! -path "$NEW" -exec rm -rf {} +

echo "Team server $VERSION runs; $URL/health answers."
echo "Admin password:  sudo grep ADMIN_PASSWORD $CONF/env"
echo "Admin page:      ssh -L 9001:127.0.0.1:9001 ec2-user@<server>, then http://127.0.0.1:9001/"
[ -z "$ADMIN_DOMAIN" ] || echo "                 or https://$ADMIN_DOMAIN/ ; code for the phone: sudo deposits-phone"
echo "Commands:        sudo deposits --help"
needs-restarting -r >/dev/null || echo "System updates need a restart: sudo reboot"
