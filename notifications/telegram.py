"""
Telegram notifications dengan throttling per kategori.
Sesuai keputusan user: daily summary + critical errors only.
"""
import os
import time
import html as _html
import requests
from collections import defaultdict
from loguru import logger

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

THROTTLE_WINDOWS = {
    "general": 3600,
    "error_api": 1800,
    "error_network": 1800,
    "error_unknown": 600,
    "circuit_breaker": 0,
    "daily_summary": 0,
    "withdrawal": 0,
    "startup": 0,
    "shutdown": 0,
    "review": 0,
}

_last_sent: dict[str, float] = defaultdict(float)


def _esc(s: str) -> str:
    """Escape HTML special chars for Telegram HTML parse mode."""
    return _html.escape(str(s), quote=False)


def _post(text: str, parse_mode: str = "HTML") -> bool:
    # Bug #15: use HTML instead of Markdown to avoid parse failures on special chars
    if not TOKEN or not CHAT_ID:
        logger.warning("Telegram not configured")
        return False

    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": text, "parse_mode": parse_mode},
            timeout=10,
        )
        if r.status_code == 200:
            return True
        logger.warning(f"Telegram failed: {r.status_code} {r.text[:200]}")
    except Exception as e:
        logger.warning(f"Telegram exception: {e}")
    return False


def send(text: str, category: str = "general", force: bool = False) -> bool:
    if not force:
        window = THROTTLE_WINDOWS.get(category, 3600)
        if window > 0:
            elapsed = time.time() - _last_sent[category]
            if elapsed < window:
                return False

    success = _post(text)
    if success:
        _last_sent[category] = time.time()
    return success


def notify_startup(version: str = "v4-phase-a"):
    msg = f"🟢 <b>Solvira started</b>\nVersion: <code>{_esc(version)}</code>"
    send(msg, "startup", force=True)


def notify_shutdown(reason: str = "normal"):
    send(f"🔴 <b>Solvira stopped</b>\nReason: {_esc(reason)}", "shutdown", force=True)


def notify_daily_summary(stats: dict):
    """Daily summary, counted per POSITION (asset, entry time), never per row.
    Net P&L is after fees; it comes from fills where the row has a recorded
    exit fill, otherwise from logged pnl_usd (flagged)."""
    net = float(stats.get("net_pnl_usd", 0.0))
    pnl_emoji = "📈" if net >= 0 else "📉"
    bal = stats.get("balance") or {}
    # Unified account: marginSummary.accountValue = total tradeable equity
    # (spot+perp USDC merged). Fallback ke stats["capital"] kalau balance
    # dict tidak ada (mis. di test path).
    unified_equity = float(bal.get("perp_equity", stats.get("capital", 0)))
    pending_withdraw = float(
        stats.get("pending_withdraw", stats.get("usdt_wallet", 0))
    )
    positions = stats.get("positions") or []
    n_pos = int(stats.get("positions_count", len(positions)))

    msg = (
        f"📊 <b>Solvira Daily Summary</b>\n"
        f"Date: <code>{_esc(stats['date'])}</code>\n\n"
        f"Positions with closes today: {n_pos}\n"
        f"{pnl_emoji} Net P&amp;L (after fees): ${net:+.2f}\n"
    )
    for p in positions[:10]:
        flag = " (logged)" if p.get("logged_rows") else ""
        msg += f"• {_esc(p['asset'])}: ${float(p['net_pnl_usd']):+.2f}{flag}\n"
    if len(positions) > 10:
        msg += f"• … {len(positions) - 10} more\n"
    n_logged = int(stats.get("positions_on_logged_pnl", 0))
    if n_logged:
        msg += (f"<i>{n_logged}/{n_pos} on logged P&amp;L (decision mid, "
                f"excludes exit slippage)</i>\n")
    msg += (
        f"\n💰 <b>Unified equity: ${unified_equity:.2f}</b>\n"
        f"💵 Pending withdraw: ${pending_withdraw:.2f}\n"
    )

    send(msg, "daily_summary", force=True)


def notify_critical_error(error_msg: str, error_type: str = "unknown"):
    truncated = _esc(error_msg[:500])
    msg = (
        f"🚨 <b>CRITICAL ERROR</b>\n"
        f"Type: <code>{_esc(error_type)}</code>\n"
        f"<pre>{truncated}</pre>"
    )
    send(msg, f"error_{error_type}")


def notify_circuit_breaker(reason: str):
    msg = f"⏸️ <b>BOT HALTED</b>\n{_esc(reason)}\n\nManual review required."
    send(msg, "circuit_breaker", force=True)


def notify_withdrawal(amount_usd: float, tx_hash: str, status: str = "complete"):
    short_hash = f"{tx_hash[:10]}...{tx_hash[-8:]}" if len(tx_hash) > 20 else tx_hash
    emoji = "💸" if status == "complete" else "⏳"
    msg = (
        f"{emoji} <b>Withdrawal {_esc(status)}</b>\n"
        f"${amount_usd:.2f} → USDT-Arbitrum\n"
        f"Tx: <code>{_esc(short_hash)}</code>"
    )
    send(msg, "withdrawal", force=True)


def send_alert(text: str, category: str = "general") -> bool:
    """Generic alert with HTML escaping — safe for any text content."""
    return send(f"⚠️ {_esc(text)}", category, force=True)


def notify_weekly_report(report_text: str):
    """Deterministic weekly performance report (plain numbers, no suggestions)."""
    msg = (
        f"📝 <b>Weekly Performance Report</b>\n\n"
        f"<pre>{_esc(report_text[:3500])}</pre>"
    )
    send(msg, "review", force=True)
