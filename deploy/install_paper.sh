#!/usr/bin/env bash
# Installs the paper trader (simulated money only). Never starts, stops or changes the live bot. Safe to run again.
set -euo pipefail
cd "$(dirname "$0")/.."
test -x venv/bin/python || { echo "GAGAL: venv tidak ditemukan di $PWD"; exit 1; }
venv/bin/python -c "import pandas, numpy, requests" || { echo "GAGAL: paket Python kurang"; exit 1; }
sudo cp deploy/solvira-paper.service deploy/solvira-paper.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now solvira-paper.timer
sudo systemctl start --no-block solvira-paper.service
echo
echo "PAPER TRADING TERPASANG. Putaran pertama sedang berjalan, sekitar 15-25 menit."
echo "Jadwal harian: 07:10 WIB. Cek hasil: cd $PWD && venv/bin/python scripts/paper_portfolio.py --status"
echo "Status bot lama (uang sungguhan): $(systemctl is-active solvira 2>/dev/null || true) / $(systemctl is-enabled solvira 2>/dev/null || true)"
