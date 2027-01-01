# Battery Tracker

A minimal, zero-dependency Linux GUI utility that tracks **how long you last on battery** and **when and how fast you charge**—styled with **Noto Sans** and **Catppuccin Latte** (light) / **Mocha** (dark).

## Features

- **Battery endurance clarity**: Separates active (awake) runtime from sleep/suspended gaps using Linux `CLOCK_BOOTTIME` vs. `CLOCK_MONOTONIC`, showing:
  - Healthy usable range (**80% → 20%**) when a charge threshold is active
  - Actual in-practice run duration between charges
  - Theoretical full-charge runtime (**100% → 0%**) and average awake power draw (W)
  - Sleep drain (`%/hr`)
- **Charging schedule & speed**:
  - **When I Charge**: 24-hour distribution distinguishing awake charging vs. overnight/asleep charging
  - **Charge Speed by Level**: average & peak wattage across every 10% battery band
  - **Session Inspector**: click any battery or charging session to view its full `%` and `W` curve, USB-C PD/PPS charger wattage, and sleep intervals
- **Instant history bootstrap**: Imports existing battery history from `upower` over system D-Bus (no root required) on first run.
- **Zero external dependencies**: Pure Python 3 standard library backend + vanilla HTML/CSS/SVG frontend + local SQLite database (`~/.local/share/battery-tracker/battery.db`).

## Requirements

- Linux laptop with `/sys/class/power_supply/`
- Python 3.10+
- Optional: `upower` & `gdbus` (standard on GNOME/KDE/Fedora/Ubuntu) for importing historical battery logs
- Optional: `systemd --user` for automatic background tracking

## Quick Start

```bash
git clone https://github.com/Svenlaa/battery-tracker.git
cd battery-tracker
```

### Option 1: Built-in local server (works out of the box on any Linux distro)

Try it immediately in the foreground:

```bash
./battery-tracker serve --open
```

Or install it as a background `systemd --user` service + desktop app launcher (served on `http://127.0.0.1:8765`):

```bash
./battery-tracker install-service --serve
./battery-tracker open --local
```

### Option 2: Event-driven static mode with Caddy / nginx / `vhost`

Zero open localhost ports and **0% idle CPU**—`upowerd` handles continuous wattage logging, a tiny user-space D-Bus watcher (`battery-tracker-watch.service`) triggers snapshots the instant you **plug in, unplug, suspend, or resume**, and a coalesced **30-minute** timer (`AccuracySec=5min`) keeps long sessions up to date in `web/data/`:

```bash
./battery-tracker install-service
```

Then serve `web/` with any static server:
- With [`vhost`](https://github.com/Svenlaa/vhost) (Caddy):
  ```bash
  vhost link battery . --static --root web
  # Open https://battery.test
  ```
- Or with a standalone `Caddyfile`:
  ```caddyfile
  battery.test {
      root * /path/to/battery-tracker/web
      encode zstd gzip
      file_server
  }
  ```

## Verification & Installed Paths

```bash
./battery-tracker status                                    # Verify sensor & UPower history
systemctl --user list-timers battery-tracker.timer          # Verify static mode timer
systemctl --user status battery-tracker-watch.service       # Verify D-Bus event watcher
ls -lh web/data/                                            # Verify generated static JSONs
```

Files created by `install-service` (all user-scoped, no `sudo` required):
- Database: `~/.local/share/battery-tracker/battery.db` (SQLite WAL)
- Systemd units: `~/.config/systemd/user/battery-tracker.{service,timer}` and `battery-tracker-watch.service`
- CLI & app launcher: `~/.local/bin/battery-tracker`, `~/.local/share/applications/battery-tracker.desktop`
- Static snapshots (static mode): `<repo>/web/data/dashboard-{24h,7d,30d,all}.json`

## CLI Reference

```bash
./battery-tracker status                  # Print current battery & 7-day summary
./battery-tracker update -v               # Record a snapshot & regenerate web/data/*.json
./battery-tracker serve [--port 8765]     # Run built-in local HTTP server
./battery-tracker install-service         # Install event watcher + 30min static timer + desktop entry
./battery-tracker install-service --serve # Install local HTTP server service + desktop entry
./battery-tracker uninstall-service       # Stop and remove systemd units & desktop entry
./battery-tracker open                    # Open dashboard in browser
```

## Environment Variables

- `BATTERY_TRACKER_DB` — Custom SQLite database path (default: `~/.local/share/battery-tracker/battery.db`)
- `BATTERY_TRACKER_URL` — Custom static/vhost URL for `battery-tracker open` (default: `https://battery.test`)
- `BATTERY_TRACKER_PORT` — Default port for `serve` mode (default: `8765`)

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
