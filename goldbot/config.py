"""Config for the gold bot. Everything the user might tune lives in config.json."""
import json
import os
from pathlib import Path

DEFAULTS = {
    # his instrument: Exness US Tech 100 (USTEC). Switched from gold on 10 Dec.
    "symbol": "USTEC",
    "feed_provider": "cnbc",       # cnbc = CME Nasdaq future (yahoo behind it), twelvedata = old gold spot series
    "feed_symbol": "@ND.1",
    "yahoo_symbol": "NQ=F",
    "zone_levels_per_side": 2,
    "timezone": "Africa/Cairo",
    "plan_time": "08:00",
    "eod_time": "22:00",
    "alert_interval_minutes": 5,
    "bars_refresh_minutes": 10,
    "backfill_days": 10,
    "approach_points": 56.0,      # gold 8 at 3800; the same 0.21% at 26500
    "break_buffer_points": 10.0,
    "sweep_min_points": 7.0,
    "calibration_max_age_hours": 12,
    "calibration_sane_band": 840.0,
    "day_anchor_utc_hour": 0,
    "h4_anchor_utc_hour": 0,
    # Asia session in Egypt time. The 02:00 start is his own answer (10 Dec):
    # "الساعة ٢", asked because the window I had was my number, not his.
    "asia_start_hour": 2,
    "asia_end_hour": 10,
    "usd_per_point_per_lot": 0.0,   # his USTEC contract value, not mine to guess
    "chart_tf": "15m",
    "chart_bars": 80,
    "chart_levels": 8,
    "chart_range_points": 840.0,
    "muted": False,
    "pushes_off": False,
    "send_morning_plan": True,
    "send_eod": True,
    "send_events": True,
}


class Config:
    def __init__(self, path):
        self.path = Path(path)
        self.data = dict(DEFAULTS)
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update({k: v for k, v in loaded.items() if v is not None})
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
