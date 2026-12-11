"""Config for the gold bot. Everything the user might tune lives in config.json."""
import json
import os
from pathlib import Path

# Per-instrument tuning. The one setting that picks between them is "symbol" in
# config.json: XAUUSD (Twelve Data path, spot gold) or USTEC (CNBC Nasdaq future,
# Yahoo behind it). Everything not in a profile is common to both.
PROFILES = {
    "XAUUSD": {
        "feed_provider": "twelvedata",
        "feed_symbol": "GC=F",
        "yahoo_symbol": "GC=F",
        "zone_levels_per_side": 0,      # supply/demand zones were built for the Nasdaq only
        "approach_points": 8.0,
        # both buffers are the parent's numbers (11 Dec, 15:10), not his: the
        # measured broker-versus-feed gap runs 0.5 to 1.5 points, so a buffer
        # smaller than that would call breaks and sweeps on the feed's own noise
        "break_buffer_points": 2.5,
        "sweep_min_points": 2.5,
        "calibration_sane_band": 120.0,
        "usd_per_point_per_lot": 100.0,
        "chart_range_points": 120.0,
    },
    "USTEC": {
        "feed_provider": "cnbc",        # CME Nasdaq future, yahoo behind it
        "feed_symbol": "@ND.1",
        "yahoo_symbol": "NQ=F",
        "zone_levels_per_side": 2,
        "approach_points": 56.0,        # gold 8 at 3800; the same 0.21% at 26500
        "break_buffer_points": 10.0,
        "sweep_min_points": 7.0,
        "calibration_sane_band": 840.0,
        "usd_per_point_per_lot": 0.0,   # his USTEC contract value, not mine to guess
        "chart_range_points": 840.0,
        "stress_gap_points": 50.0,
    },
}

DEFAULTS = {
    "symbol": "XAUUSD",
    **PROFILES["XAUUSD"],
    "timezone": "Africa/Cairo",
    "plan_time": "08:00",
    "eod_time": "22:00",
    "alert_interval_minutes": 5,
    "bars_refresh_minutes": 10,
    "backfill_days": 10,
    "calibration_max_age_hours": 12,
    "day_anchor_utc_hour": 0,
    "h4_anchor_utc_hour": 0,
    # Asia session in Egypt time. The 02:00 start is his own answer (10 Dec):
    # "الساعة ٢", asked because the window I had was my number, not his.
    "asia_start_hour": 2,
    "asia_end_hour": 10,
    "chart_tf": "15m",
    "chart_bars": 80,
    "chart_levels": 8,
    "muted": False,
    "pushes_off": False,
    "send_morning_plan": True,
    "send_eod": True,
    "send_events": True,
    # the level report path, on its own switch: he is dictating the exact text of
    # a level report himself (11 Dec 20:39), so it is held off without touching
    # the plan, the EOD or a CRT alert
    "send_level_reports": True,
}


class Config:
    def __init__(self, path):
        self.path = Path(path)
        self.data = dict(DEFAULTS)
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    loaded = {k: v for k, v in loaded.items() if v is not None}
                    # the symbol picks the instrument profile; explicit keys still win
                    self.data["symbol"] = loaded.get("symbol", self.data["symbol"])
                    self.data.update(PROFILES.get(self.data["symbol"], {}))
                    self.data.update(loaded)
            except Exception:
                pass
        self.data.setdefault("chat_id", None)

    def __getitem__(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def token(self):
        """Bot token: env var first, then token.txt next to the project, then config."""
        env = os.environ.get("GOLDBOT_TOKEN")
        if env:
            return env.strip()
        for cand in (self.path.parent / "token.txt", Path("token.txt")):
            if cand.exists():
                txt = cand.read_text(encoding="utf-8").strip()
                if txt:
                    return txt
        tok = self.data.get("token")
        return tok.strip() if isinstance(tok, str) and tok.strip() else None
