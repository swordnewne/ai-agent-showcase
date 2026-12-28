import unittest

from src.trading_agent.experience import (
    Bar,
    build_context,
    make_card,
    select_cards,
    triple_barrier_label,
)


def bar(i, close=100.0, high=101.0, low=99.0):
    return Bar(i * 1000, (i + 1) * 1000, high, low, close)


class ExperienceTest(unittest.TestCase):
    def test_only_closed_bars_before_as_of_are_visible(self):
        bars = [bar(0, close=100), bar(1, close=100), bar(2, close=200, high=999, low=1)]
        label = triple_barrier_label(100, 90, 120, "LONG", bars, start_ms=0, as_of_ms=2000)
        self.assertEqual(label.tb_label, "time")
        self.assertEqual(label.mfe_R, 0.1)

    def test_same_bar_stop_and_target_uses_stop_first(self):
        label = triple_barrier_label(100, 90, 110, "LONG", [bar(0, high=112, low=88)], start_ms=0, as_of_ms=1000)
        self.assertEqual(label.tb_label, "sl")

    def test_short_label_tracks_favorable_and_adverse_excursions(self):
        bars = [bar(0, close=95, high=103, low=90)]
        label = triple_barrier_label(100, 110, 85, "SHORT", bars, start_ms=0, as_of_ms=1000)
        self.assertEqual(label.tb_label, "time")
        self.assertAlmostEqual(label.mfe_R, 1.0)
        self.assertAlmostEqual(label.mae_R, -0.3)

    def test_missing_completed_bars_and_bad_risk_fail_closed(self):
        with self.assertRaises(ValueError):
            triple_barrier_label(100, 90, 120, "LONG", [bar(1)], start_ms=0, as_of_ms=1000)
        with self.assertRaises(ValueError):
            triple_barrier_label(100, 100, 120, "LONG", [bar(0)], start_ms=0, as_of_ms=1000)

    @staticmethod
    def card(episode, side_label, created, start=1000, end=2000, regime="trend"):
        label = type("L", (), {"tb_label": side_label, "tb_bar": 1, "mfe_R": 1.0, "mae_R": -0.2, "hold_to_time_R": 1.0})()
        from src.trading_agent.experience import TripleBarrierLabel
        real = TripleBarrierLabel(side_label, 1, 1.0, -0.2, 1.0)
        return make_card(episode, "TEST", "LONG", regime, start, end, created, real)

    def test_context_excludes_future_unresolved_and_overlapping_cards(self):
        cards = [
            self.card("old-win", "tp", 2500, 0, 500, "trend"),
            self.card("overlap-win", "tp", 2500, 900, 1100, "trend"),
            self.card("future-win", "tp", 3500, 0, 500, "trend"),
            self.card("loss", "sl", 2500, 0, 500, "trend"),
            self.card("timeout", "time", 2500, 0, 500, "trend"),
        ]
        context = build_context(
            cards, as_of_ms=3000, regime="trend",
            query_interval_ms=(1000, 1200), overlap_padding_ms=100,
        )
        self.assertEqual([c.episode_id for c in context["winning_cards"]], ["old-win"])
        self.assertEqual([c.episode_id for c in context["losing_cards"]], ["loss"])

    def test_selection_prefers_regime_then_recency_and_respects_limit(self):
        cards = [
            self.card("other-new", "tp", 4000, 1, 3900, "range"),
            self.card("trend-old", "tp", 3000, 1, 2900, "trend"),
            self.card("trend-new", "tp", 3900, 1, 3800, "trend"),
        ]
        selected = select_cards(cards, "win", 2, as_of_ms=5000, regime="trend")
        self.assertEqual([c.episode_id for c in selected], ["trend-new", "trend-old"])


if __name__ == "__main__":
    unittest.main()
