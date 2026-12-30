# Candle archiver — VPS install (manual, one-time)

Units assume user `solvr`, repo at `/home/solvr/solvira`, venv at
`/home/solvr/solvira/venv`. Adjust `User=`, `WorkingDirectory=` and
`ExecStart=` in `solvira-archive.service` first if your layout differs.

```bash
cd ~/solvira
sudo cp deploy/solvira-archive.service deploy/solvira-archive.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now solvira-archive.timer

# Verify the timer is scheduled (next elapse: Sunday 02:00 UTC)
systemctl list-timers solvira-archive.timer

# Recommended: seed the archive immediately instead of waiting for Sunday
sudo systemctl start solvira-archive.service
journalctl -u solvira-archive.service -f
```

Notes:
- `Persistent=true` — a run missed while the VPS was down fires at next boot.
- Exit code 1 (>10% of assets failed / empty universe) shows as a failed unit:
  `systemctl status solvira-archive.service`.
- Archive lands in `~/solvira/data/candle_archive/` (`5m/YYYY-MM-DD/ASSET.json.gz`
  day-partitioned + `1h/ASSET.json.gz` deep history). `data/` is gitignored.
- Safe to run while the live bot is up — separate process, no shared state.

---

# Paper trading (no real money) — VPS install

Runs `scripts/paper_portfolio.py` once a day at 00:10 UTC (07:10 WIB): three strategies side by side, each with its own virtual
USD 1,000. It reads public market data only (Hyperliquid's API and Binance's public file archive), needs no private key and never
touches the live bot. One run takes 15 to 25 minutes because of the API rate limit; the first also downloads Binance history.

```bash
cd ~/solvira && git pull && bash deploy/install_paper.sh
```

- Telegram report (optional): copy ONLY these two values from the bot's settings, never a private key:
  `printf 'TELEGRAM_BOT_TOKEN=...\nTELEGRAM_CHAT_ID=...\n' > .env.paper && chmod 600 .env.paper`
- Results so far: `venv/bin/python scripts/paper_portfolio.py --status`
- State: `data/paper_*.db`, one file per strategy. Deleting one starts that strategy again from USD 1,000 of virtual money.
- A strategy that fails is reported, changes nothing and does not stop the others. Run the service again the same day to retry it:
  `sudo systemctl start solvira-paper.service`. `journalctl -u solvira-paper.service` shows why.
- Stop: `sudo systemctl disable --now solvira-paper.timer`
