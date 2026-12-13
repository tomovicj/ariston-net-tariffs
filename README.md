# ariston-net-tariffs

Track how much electricity an Ariston heat pump uses each day, split into the **cheap (night) tariff** and the **expensive (day) tariff**.

The official Ariston NET app shows consumption, but it can't split it by tariff. This tool reads the same data from the Ariston NET cloud, keeps it in a local SQLite database, and shows it in a small web page with charts and tables.

- A background task fetches consumption blocks from Ariston NET every hour and stores them.
- A web server shows a page with charts and tables, and a JSON API.
- Both run in one process, in one Docker container.

> This is an unofficial project. It is not affiliated with or endorsed by Ariston. It uses the community library [`ariston`](https://github.com/fustom/python-ariston-api), which talks to the same cloud API as the app. The API is not documented and can change.

## Status

Written for an Ariston Nimbus heat pump on Ariston NET (a GALEVO system). It has been tested with unit tests and sample data only, not yet against a real account. Run `probe` first (see below) to see what your device returns.

## How the data works

- For GALEVO systems (boilers and heat pumps), the cloud returns electricity use in **2-hour blocks** for the "last day" period. The values come without timestamps.
- Blocks start on even UTC hours. In Central European winter time (UTC+1) that is 21–23, 23–01, 01–03 and so on in local time; in summer time it is 22–24, 00–02 and so on.
- The cloud keeps only the last 24 blocks (about two days), so the app has to keep running. If it does not run for longer than that, those days will have gaps.
- The cloud moves its list forward some minutes after a block ends, not exactly on the hour. The collector remembers the last list it saw and detects how far the new list moved, so an early fetch does not shift the timestamps.
- A block that crosses a tariff change (for example 21–23 with a cheap tariff from 22:00) is split by time, half and half in that example. The tool can't know when inside the block the power was used, so this part is an **estimate**. The page shows how many kWh were estimated.
- Days that miss blocks are marked as incomplete.
- Everything the cloud returns is also stored raw in the `raw_fetches` table, so the data can be recalculated later if needed.

The block timing comes from the work in the [Ariston NET Home Assistant integration](https://github.com/fustom/ariston-remotethermo-home-assistant-v3) (issues #552 and #553), where it was confirmed on a Genus One boiler in winter.

## Requirements

- An Ariston NET account with the device registered
- A machine that is always on (a Raspberry Pi, a home server, a small VPS) with Docker and Docker Compose
- A free Cloudflare account and a domain managed there, to reach the page from outside your home

## Deploy with Docker

One container runs everything: the web page, the JSON API and the hourly fetch from Ariston NET. A second container, `cloudflared`, connects it to Cloudflare. No port is opened on your machine, and Cloudflare Access asks people to log in before they can see the page. The app itself has no login.

> The cloud keeps only about two days of blocks, so the container must keep running. If it is stopped for longer than that, those days will have gaps. `restart: unless-stopped` brings it back after a reboot.

### 1. Get the code and configure it

```bash
git clone https://github.com/tomovicj/ariston-net-tariffs.git
cd ariston-net-tariffs
cp .env.example .env
cp config.example.toml config.toml
chmod 600 .env
```

- In `.env`, set `ARISTON_USERNAME` and `ARISTON_PASSWORD` (your Ariston NET login). `.env` is in `.gitignore`, so your password will not be committed.
- In `config.toml`, set your time zone and the hours of your cheap tariff. See [Configuration](#configuration).

### 2. Create the Cloudflare Tunnel

1. In the Cloudflare dashboard, open **Zero Trust > Networks > Tunnels** and create a tunnel of type **Cloudflared**.
2. Copy the tunnel token and put it in `.env` as `CLOUDFLARE_TUNNEL_TOKEN`.
3. Add a **public hostname** (for example `heat.example.com`) with the service type **HTTP** and the URL `http://app:8080`. `app` is the name of the app container in `docker-compose.yml`.

### 3. Protect it with Cloudflare Access

Do this before you share the address.

1. Open **Zero Trust > Access > Applications** and add a **Self-hosted** application.
2. Use the same hostname as the public hostname above.
3. Add a policy with the action **Allow** and the rule **Emails** set to the people in your household.

The Access free plan covers up to 50 users, which is plenty for a household. If an outside monitor needs to call `/healthz` without logging in, add a second Access application for the same hostname with the path `healthz` and a policy with the action **Bypass**. The more specific path wins over the main application. Otherwise leave it out.

### 4. Start it

```bash
docker compose up -d --build
docker compose logs -f app
```

Open your hostname. Cloudflare asks you to log in, then the page loads. On first start the app fetches data right away, so the table fills in within a minute or so.

### Useful commands

```bash
# Check what the cloud returns for your device (nothing is saved)
docker compose exec app python -m ariston_tariffs probe

# Fetch once now
docker compose exec app python -m ariston_tariffs collect

# Load a saved JSON file instead of calling the cloud
docker compose cp sample.json app:/tmp/sample.json
docker compose exec app python -m ariston_tariffs import-json /tmp/sample.json

# Update after pulling new code
git pull && docker compose up -d --build

# Back up the database (the data lives in the `data` volume)
docker compose exec app python -c "import sqlite3; s=sqlite3.connect('/data/ariston.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d)"
docker compose cp app:/data/backup.db ./backup.db
```

Run `probe` first on a new setup. It prints your devices and the consumption sequences, for example `k= 20 (central heating, electricity), p=1, 24 values`.

- `k=20` is central heating electricity and `k=21` is hot water electricity. These are the defaults in `config.toml` (`[blocks] kinds`).
- If your device reports electricity under other kinds, change `kinds`.
- If you see a different number of values, or the blocks look like 1 hour, change `[blocks] hours` and open an issue.

To debug locally without the tunnel, uncomment the `ports:` lines in `docker-compose.yml` and open http://127.0.0.1:8080.

### Fetching, status and `/healthz`

The app fetches once an hour, at the minute set in `[collector] minute` (default 40). If a fetch fails because of a network problem, it retries after 5, 15 and 30 minutes. If the login is wrong, it does not retry until the next hour. Ariston NET limits how many requests you can make (HTTP 429), so one fetch per hour is enough.

- The page shows the time of the last successful fetch. If the last fetch failed, a warning with the error text is shown at the top.
- `/healthz` returns JSON with `status` (`ok`, `starting` or `stale`), `last_success` and `last_error`. It answers 200 when there was a successful fetch in the last 3 hours, and 503 when not. Docker uses it for the container health check (`docker compose ps` shows `healthy` or `unhealthy`).

### The web page and API

The page is a small single-page app (plain JavaScript, no build step) in English or Serbian, with a switch in the header. It has three views:

- **Overview** (`/#/`): presets (7, 30 or 90 days, this month, last month, this year) or your own date range, grouped by day, week or month. It shows summary cards, a stacked chart of cheap and expensive kWh with the cheap share, and a table. The range and grouping are in the address, so you can bookmark a view. `/?days=60` still opens the last 60 days. Click a day in the chart or the table to open it.
- **Day** (`/#/day/2026-12-10`): the 2-hour blocks of one day. For each block it shows its tariff, the kWh per kind, whether it was split by time (estimated) and whether it is missing.
- **Status** (`/#/status`): health, the last successful fetch, the last error, the settings in use and the fetch log.

The page reads everything from the JSON API:

- `/api/days?from=2026-12-01&to=2026-12-31` returns JSON per day with `cheap_kwh`, `expensive_kwh`, `total_kwh`, `cheap_share`, `estimated_kwh`, `by_kind_kwh`, `complete`, and `cost` split into `cost_cheap` and `cost_expensive`. Add `group=week` or `group=month` to get one entry per ISO week or calendar month. Every period that overlaps the range is listed, also one without data (its kWh and cost are then `null`). `start` and `end` are the part of the period inside the range, `period_start` and `period_end` the whole week or month, and `partial` is true when they differ. Each period also has `days_with_data`, `missing_days` (days with no data at all) and `incomplete_days` (days with some blocks missing). Neither count includes a day that is not over and fetched yet: today, and yesterday until the first successful fetch after its last block. `finished_days`, `finished_kwh` and `finished_cost` are the days with data before that and their kWh and cost, for averages per day. A range can be up to 366 days.
- `/api/blocks?day=2026-12-10` returns the blocks of one local day: `start_local`, `end_local`, and the `by_kind_kwh`, `total_kwh`, `cheap_kwh`, `expensive_kwh` and `cost` of the part of the block that falls on that day, so the blocks add up to the day's total. A block that crosses midnight has an `in_day_share` below 1, and `block_kwh` is the whole block. The flag `estimated` marks blocks split across a tariff change. A block without data is `missing` if it ended before the last successful fetch, and `pending` otherwise; `ended` tells a pending block that waits for the next fetch from one that is not over yet.
- `/api/status` returns the health, the last fetch, the last successful fetch and the last 50 entries of the fetch log.
- `/api/config` returns the settings the page needs: time zone, cheap windows, prices, kinds and block hours, plus `today` and `open_from`, the first day that is not over and fetched yet. It never returns the login.

If you set `price_cheap` and `price_expensive` in `config.toml`, the page shows the cost of each tariff and the total cost in the cards, tables and chart tooltips. It is a simple price per kWh, so tiered pricing is not included.

## Run without Docker

Python 3.11 or newer is needed.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.toml config.toml
export ARISTON_USERNAME=you@example.com ARISTON_PASSWORD=...
.venv/bin/python -m ariston_tariffs serve
```

The page is at http://127.0.0.1:8080. [`contrib/systemd`](contrib/systemd) has an example systemd user service that keeps this running (it expects the project in `~/ariston-net-tariffs`):

```bash
mkdir -p ~/.config/systemd/user
cp contrib/systemd/ariston-net-tariffs.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ariston-net-tariffs.service
journalctl --user -u ariston-net-tariffs.service   # logs
```

The other commands work the same way, for example `.venv/bin/python -m ariston_tariffs probe`.

## Configuration

See [`config.example.toml`](config.example.toml). Environment variables override the file.

| Setting | Environment variable | Meaning |
| --- | --- | --- |
| `[ariston] username` | `ARISTON_USERNAME` | Ariston NET login. Prefer the environment variable. |
| `[ariston] password` | `ARISTON_PASSWORD` | Ariston NET password. Prefer the environment variable. |
| `[ariston] gateway` | `ARISTON_GATEWAY` | Which device to use if the account has more than one. |
| `database` | `ARISTON_TARIFFS_DATABASE` | Path of the SQLite file. Docker sets `/data/ariston.db`. |
| `[web] host` | `ARISTON_TARIFFS_HOST` | Address to listen on. Docker sets `0.0.0.0`. |
| `[web] port` | `ARISTON_TARIFFS_PORT` | Port to listen on (default 8080). |
| | `ARISTON_TARIFFS_CONFIG` | Path of `config.toml`. Docker sets `/config/config.toml`. |
| `[collector] minute` | | Minute of each hour for the fetch (default 40). |
| `[tariff] cheap` | | Cheap tariff windows in local time, for example `[["22:00", "06:00"]]`. A window may cross midnight. |
| `[tariff] timezone` | | Your time zone, for example `Europe/Belgrade`. |
| `[blocks] kinds` | | Which consumption kinds to sum. |

## Tests

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -t .
```

## Credits

- [fustom/python-ariston-api](https://github.com/fustom/python-ariston-api) for the Ariston NET client
- [Chart.js](https://www.chartjs.org) (MIT) for the charts, bundled in `ariston_tariffs/web/static/vendor`
- [fustom/ariston-remotethermo-home-assistant-v3](https://github.com/fustom/ariston-remotethermo-home-assistant-v3) for the work on how the consumption blocks are timed

## License

MIT
