"""Tests for the game adapter interface and stub implementation."""

import pytest
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared.game_adapter import StubGame


class TestStubGame:
    def setup_method(self):
        self.game = StubGame()
        self.config = self.game.reset()

    def test_reset_returns_config(self):
        assert "grid_size" in self.config
        assert "max_ticks" in self.config
        assert "valid_moves" in self.config

    def test_player_ids(self):
        ids = self.game.get_player_ids()
        assert ids == ["player_a", "player_b"]

    def test_initial_observations(self):
        for pid in self.game.get_player_ids():
            obs = self.game.build_observation(pid)
            assert "positions" in obs
            assert "scores" in obs
            assert "tick" in obs
            assert "your_position" in obs
            assert obs["tick"] == 0

    def test_apply_actions_advances_tick(self):
        obs_before = self.game.build_observation("player_a")
        self.game.apply_actions({
            "player_a": {"move": "right"},
            "player_b": {"move": "left"},
        })
        obs_after = self.game.build_observation("player_a")
        assert obs_after["tick"] == obs_before["tick"] + 1

    def test_movement_updates_position(self):
        # player_a starts at 0, move right -> 1
        self.game.apply_actions({
            "player_a": {"move": "right"},
            "player_b": {"move": "stay"},
        })
        obs = self.game.build_observation("player_a")
        assert obs["your_position"] == 1

    def test_stay_does_not_score(self):
        self.game.apply_actions({
            "player_a": {"move": "stay"},
            "player_b": {"move": "stay"},
        })
        obs = self.game.build_observation("player_a")
        assert obs["scores"]["player_a"] == 0
        assert obs["scores"]["player_b"] == 0

    def test_move_scores_point(self):
        self.game.apply_actions({
            "player_a": {"move": "left"},
            "player_b": {"move": "right"},
        })
        obs = self.game.build_observation("player_a")
        assert obs["scores"]["player_a"] == 1
        assert obs["scores"]["player_b"] == 1

    def test_boundary_clamp(self):
        # player_a starts at 0, can't go left
        self.game.apply_actions({
            "player_a": {"move": "left"},
            "player_b": {"move": "stay"},
        })
        obs = self.game.build_observation("player_a")
        # Still scores (moved, even if clamped)
        assert obs["scores"]["player_a"] == 1
        assert obs["your_position"] == 0

    def test_not_terminal_initially(self):
        assert not self.game.is_terminal()

    def test_terminal_after_max_ticks(self):
        for _ in range(StubGame.MAX_TICKS):
            assert not self.game.is_terminal()
            self.game.apply_actions({
                "player_a": {"move": "right"},
                "player_b": {"move": "left"},
            })
        assert self.game.is_terminal()

    def test_result_has_winner(self):
        # player_a always moves, player_b stays -> player_a wins
        for _ in range(StubGame.MAX_TICKS):
            self.game.apply_actions({
                "player_a": {"move": "right"},
                "player_b": {"move": "stay"},
            })
        result = self.game.result()
        assert result["winner"] == "player_a"
        assert "reason" in result
        assert "scores" in result

    def test_result_draw(self):
        for _ in range(StubGame.MAX_TICKS):
            self.game.apply_actions({
                "player_a": {"move": "right"},
                "player_b": {"move": "left"},
            })
        result = self.game.result()
        assert result["winner"] == "draw"

    def test_fallback_action_repeats_last(self):
        self.game.apply_actions({
            "player_a": {"move": "right"},
            "player_b": {"move": "left"},
        })
        fb = self.game.get_fallback_action("player_a")
        assert fb == {"move": "right"}

    def test_fallback_action_default_is_stay(self):
        # Before any actions, fallback should be stay
        fb = self.game.get_fallback_action("player_a")
        assert fb == {"move": "stay"}

    def test_invalid_move_treated_as_stay(self):
        self.game.apply_actions({
            "player_a": {"move": "INVALID"},
            "player_b": {"move": "stay"},
        })
        obs = self.game.build_observation("player_a")
        assert obs["scores"]["player_a"] == 0
        assert obs["your_position"] == 0
