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
