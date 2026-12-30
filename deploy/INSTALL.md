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

# Paper portfolio (no real money) — VPS install

Runs `scripts/paper_portfolio.py` once a day at 00:10 UTC (07:10 WIB). It reads public market data only, needs no private
key, and can run while the live bot is stopped. One run takes about 10 minutes because of the API rate limit.

```bash
cd ~/solvira && git pull
# Optional: Telegram report. Copy ONLY these two values from the bot's settings.
printf 'TELEGRAM_BOT_TOKEN=...\nTELEGRAM_CHAT_ID=...\n' > .env.paper && chmod 600 .env.paper
sudo cp deploy/solvira-paper.service deploy/solvira-paper.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now solvira-paper.timer
sudo systemctl start solvira-paper.service        # first run now
venv/bin/python scripts/paper_portfolio.py --status
```

- State: `data/paper_portfolio.db`. Deleting it starts again from USD 1,000 of virtual money.
- A failed run changes nothing; run it again the same day. `journalctl -u solvira-paper.service` shows why.
