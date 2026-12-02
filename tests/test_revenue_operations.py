"""Regression coverage for the compact, evidence-preserving dashboard build."""
from ace import dashdata, site


def test_compaction_drops_only_zero_signal_windows():
    windows = {
        "7": {"status": "insufficient_data", "metric": "search_clicks", "before": 0, "after": None, "ratio": None},
        "14": {"status": "insufficient_data", "metric": "search_clicks", "before": 2},
        "28": {"status": "insufficient_data", "metric": "search_clicks", "before": 0, "after": 0},
        "56": {"status": "regression", "metric": "search_clicks", "before": 20, "after": 0},
    }
    result = dashdata._lift_windows(windows)
    assert set(result) == {"14", "28", "56"}
    assert result["28"]["after"] == 0
    assert result["56"]["status"] == "regression"
    assert "7" in windows  # the source remains unchanged


def test_indexed_trend_preserves_missing_days_and_lag():
    trends = [
        {"dates": ["2026-12-01", "2026-12-02"], "google": [3, 4]},
        {"dates": ["2026-12-01"], "google": [2]},
    ]
    assert site._trend_total(trends, ["2026-12-01", "2026-12-02"], "google") == [5, None]
    assert site._trend_total(trends, ["2026-11-30"], "google") == [None]
