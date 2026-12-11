# ariston-net-tariffs

Track how much electricity an Ariston heat pump uses each day, split into the **cheap (night) tariff** and the **expensive (day) tariff**.

The official Ariston NET app shows consumption, but it can't split it by tariff. This tool reads the same data from the Ariston NET cloud, keeps it in a local SQLite database, and shows a daily table in a small web page.

- `collector` fetches consumption blocks from Ariston NET every hour and stores them.
- `web` serves a daily table and a JSON API.

> This is an unofficial project. It is not affiliated with or endorsed by Ariston. It uses the community library [`ariston`](https://github.com/fustom/python-ariston-api), which talks to the same cloud API as the app. The API is not documented and can change.

## Status

Written for an Ariston Nimbus heat pump on Ariston NET (a GALEVO system). It has been tested with unit tests and sample data only, not yet against a real account. Run `--probe` first (see below) to see what your device returns.

## How the data works

- For GALEVO systems (boilers and heat pumps), the cloud returns electricity use in **2-hour blocks** for the "last day" period. The values come without timestamps.
- Blocks start on even UTC hours. In Central European winter time (UTC+1) that is 21–23, 23–01, 01–03 and so on in local time; in summer time it is 22–24, 00–02 and so on.
- The cloud keeps only the last 24 blocks (about two days), so the collector has to run regularly. If it does not run for longer than that, those days will have gaps.
- The cloud moves its list forward some minutes after a block ends, not exactly on the hour. The collector remembers the last list it saw and detects how far the new list moved, so an early fetch does not shift the timestamps.
- A block that crosses a tariff change (for example 21–23 with a cheap tariff from 22:00) is split by time, half and half in that example. The tool can't know when inside the block the power was used, so this part is an **estimate**. The page shows how many kWh were estimated.
- Days that miss blocks are marked as incomplete.
- Everything the cloud returns is also stored raw in the `raw_fetches` table, so the data can be recalculated later if needed.

The block timing comes from the work in the [Ariston NET Home Assistant integration](https://github.com/fustom/ariston-remotethermo-home-assistant-v3) (issues #552 and #553), where it was confirmed on a Genus One boiler in winter.

## Requirements

- Python 3.11 or newer
- An Ariston NET account with the device registered
- Something that runs the collector regularly (a laptop with systemd, a Raspberry Pi, a server)

## Install

```bash
git clone https://github.com/tomovicj/ariston-net-tariffs.git
cd ariston-net-tariffs
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.toml config.toml
chmod 600 config.toml
```

Edit `config.toml`: your Ariston NET login and the hours of your cheap tariff. `config.toml` is in `.gitignore`, so your password will not be committed. You can also pass the login with the `ARISTON_USERNAME` and `ARISTON_PASSWORD` environment variables.

## Usage

### 1. Check what the cloud returns

```bash
.venv/bin/python -m ariston_tariffs.collector --probe
```

This prints your devices and the consumption sequences, for example `k= 20 (central heating, electricity), p=1, 24 values`. Nothing is saved.

- `k=20` is central heating electricity and `k=21` is hot water electricity. These are the defaults in `config.toml` (`[blocks] kinds`).
- If your device reports electricity under other kinds, change `kinds`.
- If you see a different number of values, or the blocks look like 1 hour, change `[blocks] hours` and open an issue.

### 2. Fetch every hour

Manually:

```bash
.venv/bin/python -m ariston_tariffs.collector
```

With a systemd user timer (the unit files expect the project in `~/ariston-net-tariffs`):

```bash
mkdir -p ~/.config/systemd/user
cp systemd/ariston-net-tariffs.service systemd/ariston-net-tariffs.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ariston-net-tariffs.timer
journalctl --user -u ariston-net-tariffs.service   # logs
```

The timer runs at :40 every hour. With `Persistent=true` it also runs right after the computer wakes up if it missed a run.

Ariston NET limits how many requests you can make (HTTP 429). One request per hour is enough.

### 3. Web page

```bash
.venv/bin/python -m ariston_tariffs.web
```

Open http://127.0.0.1:8080

- `/?days=60` shows the last 60 days.
- `/api/days?from=2026-12-01&to=2026-12-31` returns JSON per day with `cheap_kwh`, `expensive_kwh`, `total_kwh`, `cheap_share`, `estimated_kwh`, `by_kind_kwh`, `complete` and `cost`.

If you set `price_cheap` and `price_expensive` in `config.toml`, a cost column appears. It is a simple price per kWh, so tiered pricing is not included.

## Configuration

See [`config.example.toml`](config.example.toml). The main settings:

| Setting | Meaning |
| --- | --- |
| `[tariff] cheap` | Cheap tariff windows in local time, for example `[["22:00", "06:00"]]`. A window may cross midnight. |
| `[tariff] timezone` | Your time zone, for example `Europe/Belgrade`. |
| `[blocks] kinds` | Which consumption kinds to sum. |
| `[ariston] gateway` | Which device to use if the account has more than one. |

## Tests

```bash
python -m unittest discover -s tests -t .
```

## Credits

- [fustom/python-ariston-api](https://github.com/fustom/python-ariston-api) for the Ariston NET client
- [fustom/ariston-remotethermo-home-assistant-v3](https://github.com/fustom/ariston-remotethermo-home-assistant-v3) for the work on how the consumption blocks are timed

## License

MIT
