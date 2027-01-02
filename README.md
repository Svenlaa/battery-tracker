# Cadence

A calm, zero-dependency personal Linux dashboard for **AI usage & quota**, **battery endurance & charging**, and **screen time / digital wellbeing**—styled with **Noto Sans** and **Catppuccin Latte** (light) / **Mocha** (dark).

## Features

- **Antigravity AI usage & quota**:
  - Incremental local transcript parsing for input, cache read, and output tokens, estimated API value, top models, tools, workspaces, and heaviest conversations
  - 5-hour and 7-day quota runway tracking via `agy usage --json`
- **Battery endurance & charging**:
  - Separates active (awake) runtime from sleep/suspended gaps using Linux `CLOCK_BOOTTIME` vs. `CLOCK_MONOTONIC`
  - Healthy usable range (**80% → 20%**), average/longest run, full-charge runtime (**100% → 0%**), average draw (W), and sleep drain (`%/hr`)
  - Session inspector with full `%` and `W` curve, USB-C PD/PPS charger wattage, and sleep intervals
  - Instant history bootstrap from `upower` over system D-Bus (no root required)
- **Digital wellbeing & screen time**:
  - Daily screen time, focus blocks, late-night activity, and hourly patterns read directly from GNOME Shell `session-active-history.json`
- **Zero external dependencies**: Pure Python 3 standard library backend + vanilla HTML/CSS/SVG frontend + local SQLite database (`~/.local/share/cadence/cadence.db`).

## Requirements

- Linux laptop with `/sys/class/power_supply/`
- Python 3.10+
- Optional: `upower` & `gdbus` (standard on GNOME/KDE/Fedora/Ubuntu) for importing historical battery logs
- Optional: `systemd --user` for automatic background tracking

## Quick Start

```bash
git clone https://github.com/Svenlaa/cadence.git
cd cadence
```

### Option 1: Built-in local server (works out of the box on any Linux distro)

Try it immediately in the foreground:

```bash
./bin/cadence serve --open
```

Or install it as a background `systemd --user` service + desktop app launcher (served on `http://127.0.0.1:8765`):

```bash
./bin/cadence install-service --serve
./bin/cadence open --local
```

### Option 2: Event-driven static mode with Caddy / nginx / `vhost`

Zero open localhost ports and **0% idle CPU**—`upowerd` handles continuous wattage logging, a tiny user-space D-Bus watcher (`cadence-watch.service`) triggers snapshots the instant you **plug in, unplug, suspend, or resume**, and a coalesced **15-minute** timer (`AccuracySec=1min`) keeps long sessions up to date in `web/data/`:

```bash
./bin/cadence install-service
```

Then serve `web/` with any static server:
- With [`vhost`](https://github.com/Svenlaa/vhost) (Caddy):
  ```bash
  vhost link cadence . --static --root web
  # Open https://cadence.test
  ```
- Or with a standalone `Caddyfile`:
  ```caddyfile
  cadence.test {
      root * /path/to/cadence/web
      encode zstd gzip
      file_server
  }
  ```

## Verification & Installed Paths

```bash
./bin/cadence status                                    # Verify sensor, wellbeing & AI summary
systemctl --user list-timers cadence.timer          # Verify static mode timer
systemctl --user status cadence-watch.service       # Verify D-Bus event watcher
ls -lh web/data/                                    # Verify generated static JSONs
```

Files created by `install-service` (all user-scoped, no root required):
- Database: `~/.local/share/cadence/cadence.db` (SQLite WAL)
- Systemd units: `~/.config/systemd/user/cadence.{service,timer}` and `cadence-watch.service`
- CLI & app launcher: `~/.local/bin/cadence`, `~/.local/share/applications/cadence.desktop`
- Static snapshots (static mode): `<repo>/web/data/dashboard-{24h,7d,30d,all}.json`

## CLI Reference

```bash
./bin/cadence status                  # Print current battery, wellbeing & 7-day AI summary
./bin/cadence update -v               # Record a snapshot & regenerate web/data/*.json
./bin/cadence serve [--port 8765]     # Run built-in local HTTP server
./bin/cadence install-service         # Install event watcher + 15min static timer + desktop entry
./bin/cadence install-service --serve # Install local HTTP server service + desktop entry
./bin/cadence uninstall-service       # Stop and remove systemd units & desktop entry
./bin/cadence open                    # Open dashboard in browser
```

## Environment Variables

- `CADENCE_DB` — Custom SQLite database path (default: `~/.local/share/cadence/cadence.db`)
- `CADENCE_URL` — Custom static/vhost URL for `cadence open` (default: `https://cadence.test`)
- `CADENCE_PORT` — Default port for `serve` mode (default: `8765`)

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
