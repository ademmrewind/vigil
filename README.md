# vigil 👁

**A self-hosted server monitor that talks to you on Telegram.** vigil watches your server's:

- CPU, memory, disk and load;
- websites;
- TLS certificates;
- ports, systemd services and processes.

When something breaks it sends you a message, and another one when it is fixed. You can ask it for a status report from your phone at any time.

[![CI](https://github.com/ademmrewind/vigil/actions/workflows/ci.yml/badge.svg)](https://github.com/ademmrewind/vigil/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

```
🔴 Critical: disk / on web-01
Disk / 93% (3.1 GB free)

⚠️ Warning: website on web-01
https://shop.example.com/ 200 in 2140 ms

✅ Resolved: website on web-01 (after 12m)
https://shop.example.com/ 200 in 310 ms
```

It is a single small process: one TOML file, the `psutil` library and no database. It talks to the Telegram Bot API directly, with no bot framework.

---

## Features

**Checks**

| Type | What it measures | Thresholds are… |
| --- | --- | --- |
| `cpu` | CPU usage | % |
| `memory` | RAM in use (excluding cache) | % |
| `disk` | Usage of a mount point | % |
| `load` | 1-minute load average per CPU core | load per core |
| `http` | Status code, optional text on the page, response time | milliseconds |
| `tls` | Days until the certificate expires, and whether it is valid | days left (lower is worse) |
| `tcp` | Whether a port accepts connections (Postgres, Redis, SSH, SMTP…) | milliseconds |
| `systemd` | Whether a unit is `active` | — |
| `process` | At least *N* processes match a name or command line | — |

**Alerting that does not cry wolf**

- **Confirmation.** With `confirm = 3`, an alert is only sent after three bad rounds in a row, so a short CPU spike does not wake you up.
- **State changes only.** You get a message when a check goes wrong, when it gets worse or better (*warning ↔ critical*), and when it is **resolved**, with how long it lasted. You are not messaged on every check round.
- **Reminders.** Problems that are still open are repeated every `reminder` seconds.
- **Daily report.** A summary is sent at a time you choose.
- **Mute.** `/mute 2h` silences alerts during maintenance. vigil keeps tracking state while muted, so when the mute ends it still knows what is broken.
- **Errors are alerts.** A check that crashes is reported as critical instead of failing silently.

**Telegram commands**

| Command | |
| --- | --- |
| `/status` | Every check with its latest result, worst first |
| `/check` | Run all checks right now |
| `/problems` | Only what is wrong, and for how long |
| `/mute 30m` · `/unmute` | Silence alerts (`s`, `m`, `h`, `d`; default 1 hour) |
| `/uptime` | Server uptime, vigil uptime and number of check rounds |
| `/id` | This chat's id, for the config file |

**Secure by default**

- Only the chat ids listed in the config can use the bot. Everyone else is ignored, except for `/id`.
- The bot token is read from an **environment variable**, never from the config file. It is also kept out of error messages and logs.
- The included systemd unit runs vigil as an unprivileged user with a read-only file system view.

## Quick start

### 1. Create a bot

1. In Telegram, talk to [@BotFather](https://t.me/BotFather) and send `/newbot`.
2. Copy the token it gives you.
3. Send any message to your new bot, so it is allowed to write to you.

### 2. Install and configure

```bash
pip install git+https://github.com/ademmrewind/vigil.git
vigil init vigil.toml                       # writes a commented example config
export VIGIL_TELEGRAM_TOKEN="<your token>"
```

Edit `vigil.toml` and set your checks. To find your chat id, start vigil once with any id and send `/id` to the bot.

### 3. Try it

```console
$ vigil check -c vigil.toml          # runs every check once, no Telegram needed
Ok        cpu             CPU 8%
Ok        memory          Memory 52% (16.4 / 31.7 GB)
Ok        disk /          Disk / 75% (234.4 GB free)
Ok        website         https://ademmrewind.github.io/ 200 in 303 ms
Ok        tls github.com  github.com certificate expires in 45 days (2027-01-27)
Critical  postgres        127.0.0.1:5432 closed (Connection refused)

Overall: Critical
$ vigil test -c vigil.toml           # checks the token and sends a test message
$ vigil run -c vigil.toml            # start monitoring
```

`vigil check` exits with `0`, `1` or `2` (ok, warning, critical), so it also works in cron jobs and CI.

## Running as a service (Linux)

```bash
git clone https://github.com/ademmrewind/vigil.git
sudo bash vigil/deploy/install.sh
```

The script does the following:

- creates a `vigil` system user;
- installs vigil into `/opt/vigil/venv`;
- writes `/etc/vigil/vigil.toml` and `/etc/vigil/env`, for the token (mode 640);
- installs the hardened [`vigil.service`](deploy/vigil.service) unit.

Then:

```bash
sudoedit /etc/vigil/env           # VIGIL_TELEGRAM_TOKEN=...
sudoedit /etc/vigil/vigil.toml    # your checks and chat_ids
sudo systemctl enable --now vigil
journalctl -u vigil -f
```

## Configuration

```toml
[telegram]
token_env = "VIGIL_TELEGRAM_TOKEN"   # name of the environment variable holding the token
chat_ids = [123456789]              # who receives alerts and may send commands

[monitor]
interval = 60           # seconds between check rounds
reminder = 3600         # repeat unresolved alerts every N seconds (0 = never)
daily_report = "09:00"  # local time, "" to disable

[[check]]
type = "disk"
path = "/"
warning = 80
critical = 90

[[check]]
type = "http"
name = "shop"
url = "https://shop.example.com/health"
contains = "ok"
warning = 1500          # ms
critical = 5000
confirm = 2

[[check]]
type = "tls"
host = "shop.example.com"
warning = 21            # days
critical = 7
```

Every check accepts the following options:

- `name`, which defaults to something like `disk /` or `tcp 127.0.0.1:5432`;
- `warning` and `critical` thresholds;
- `confirm`, the number of bad rounds in a row before an alert (default 1).

Unknown options are rejected with a clear error, so typos such as `treshold` do not go unnoticed. See [`examples/vigil.toml`](examples/vigil.toml) for every check type.

## How it works

```
             ┌─────────── every `interval` ───────────┐
config ──►   checks run in a thread pool (one slow check
             cannot block the others; 60 s timeout each)
                        │ Result(status, summary, value)
                        ▼
             Monitor: confirm → state change? → Event
                        │ alert / escalate / improve / resolved / reminder
                        ▼
             Telegram sendMessage  ◄── muted? (state still tracked)

Telegram getUpdates (long polling) ──► commands (/status, /mute, …)
```

- The state machine in [`monitor.py`](src/vigil/monitor.py) is synchronous and takes the time as a parameter, so every alerting scenario is unit-tested without sleeping.
- The Telegram client in [`telegram.py`](src/vigil/telegram.py) has an injectable transport, so the bot is tested end to end without a network.

## Development

```bash
git clone https://github.com/ademmrewind/vigil.git && cd vigil
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q            # uses local HTTP/TCP servers, no internet or Telegram needed
ruff check . && ruff format --check .
```

## Limitations

- vigil monitors the host it runs on, plus whatever that host can reach over the network. It cannot tell you that the host itself is down. For that, run a second vigil elsewhere with an `http` or `tcp` check pointing at the first.
- `systemd` checks need a systemd-based Linux. The other checks also work on macOS and Windows.

## License

[MIT](LICENSE) © Adem
