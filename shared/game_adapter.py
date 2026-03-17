"""
Game adapter abstraction.

Implement this interface to plug in any tick-based simultaneous-action game.
The engine calls these methods; the adapter owns all game state.
"""

from abc import ABC, abstractmethod
from typing import Any


class GameAdapter(ABC):
    """
    Interface for a tick-based simultaneous-action game.

    Lifecycle:
        reset() -> loop { build_observation, apply_actions, is_terminal } -> result()
    """

    @abstractmethod
    def reset(self) -> dict:
        """Reset the game to initial state. Returns initial config/metadata."""
        ...

    @abstractmethod
    def build_observation(self, player_id: str) -> dict:
        """Build a player-specific observation for the current game state."""
        ...

    @abstractmethod
    def apply_actions(self, actions: dict[str, dict]) -> None:
        """
        Apply simultaneous actions from all players and advance one tick.
        actions: {player_id: action_data_dict}
        Missing players will have fallback actions filled in by the engine.
        """
        ...

    @abstractmethod
    def is_terminal(self) -> bool:
        """Return True if the game has ended."""
        ...

    @abstractmethod
    def result(self) -> dict:
        """
        Return the match result.
        Should include at minimum: {"winner": player_id | "draw" | None, "reason": str}
        Only valid after is_terminal() returns True.
        """
        ...

    @abstractmethod
    def get_fallback_action(self, player_id: str) -> dict:
        """
        Return the fallback action for a player who missed the deadline.
        Default policy: repeat last action. Override for noop or other policies.
        """
        ...

    @abstractmethod
    def get_player_ids(self) -> list[str]:
        """Return the list of player IDs in this game."""
        ...


class StubGame(GameAdapter):
    """
    Minimal stub game for proving the runtime architecture.

    Rules:
    - Two players each submit {"move": "left"|"right"|"stay"} each tick.
    - A 5x5 grid. Players start at opposite ends.
    - Game runs for a fixed number of ticks.
    - Score = number of ticks where player moved (didn't stay).
    - Highest score wins. Tie = draw.

    This is intentionally trivial — just enough to exercise the full engine loop.
    """

    GRID_SIZE = 5
    MAX_TICKS = 20
    VALID_MOVES = {"left", "right", "stay"}

    def __init__(self) -> None:
        self._players: list[str] = ["player_a", "player_b"]
        self._positions: dict[str, int] = {}
        self._scores: dict[str, int] = {}
        self._last_actions: dict[str, dict] = {}
        self._tick: int = 0
        self._done: bool = False

    def reset(self) -> dict:
        self._positions = {"player_a": 0, "player_b": self.GRID_SIZE - 1}
        self._scores = {"player_a": 0, "player_b": 0}
        self._last_actions = {p: {"move": "stay"} for p in self._players}
        self._tick = 0
        self._done = False
        return {
            "grid_size": self.GRID_SIZE,
            "max_ticks": self.MAX_TICKS,
            "valid_moves": list(self.VALID_MOVES),
        }

    def build_observation(self, player_id: str) -> dict:
        return {
            "positions": dict(self._positions),
            "scores": dict(self._scores),
            "tick": self._tick,
            "your_position": self._positions[player_id],
        }

    def apply_actions(self, actions: dict[str, dict]) -> None:
        for pid, action in actions.items():
            move = action.get("move", "stay")
            if move not in self.VALID_MOVES:
                move = "stay"

            pos = self._positions[pid]
            if move == "left":
                self._positions[pid] = max(0, pos - 1)
                self._scores[pid] += 1
            elif move == "right":
                self._positions[pid] = min(self.GRID_SIZE - 1, pos + 1)
                self._scores[pid] += 1
            # "stay" scores nothing

            self._last_actions[pid] = action

        self._tick += 1
        if self._tick >= self.MAX_TICKS:
            self._done = True

    def is_terminal(self) -> bool:
        return self._done

    def result(self) -> dict:
        sa, sb = self._scores["player_a"], self._scores["player_b"]
        if sa > sb:
            winner = "player_a"
        elif sb > sa:
            winner = "player_b"
        else:
            winner = "draw"
        return {
            "winner": winner,
            "reason": "max_ticks_reached",
            "scores": dict(self._scores),
            "final_positions": dict(self._positions),
        }

    def get_fallback_action(self, player_id: str) -> dict:
        """Repeat last action (configurable default)."""
        return dict(self._last_actions.get(player_id, {"move": "stay"}))

    def get_player_ids(self) -> list[str]:
        return list(self._players)
