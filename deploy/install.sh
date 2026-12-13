#!/usr/bin/env bash
# Install vigil as a systemd service. Run as root:  sudo bash deploy/install.sh
set -euo pipefail

REPO="${VIGIL_REPO:-https://github.com/ademmrewind/vigil.git}"

id vigil >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin vigil
python3 -m venv /opt/vigil/venv
/opt/vigil/venv/bin/pip install --quiet --upgrade "git+${REPO}"

install -d -m 750 -o root -g vigil /etc/vigil
if [ ! -f /etc/vigil/vigil.toml ]; then
  /opt/vigil/venv/bin/vigil init /etc/vigil/vigil.toml
  chgrp vigil /etc/vigil/vigil.toml && chmod 640 /etc/vigil/vigil.toml
fi
if [ ! -f /etc/vigil/env ]; then
  install -m 640 -o root -g vigil /dev/null /etc/vigil/env
  echo 'VIGIL_TELEGRAM_TOKEN=' > /etc/vigil/env
fi

install -m 644 "$(dirname "$0")/vigil.service" /etc/systemd/system/vigil.service
systemctl daemon-reload

cat <<MSG

vigil is installed. Next:
  1. Put your bot token in /etc/vigil/env          (VIGIL_TELEGRAM_TOKEN=...)
  2. Edit the checks and chat_ids in /etc/vigil/vigil.toml
  3. Try it:   sudo -u vigil env \$(cat /etc/vigil/env) /opt/vigil/venv/bin/vigil check -c /etc/vigil/vigil.toml
  4. Start it: systemctl enable --now vigil && journalctl -u vigil -f
MSG
