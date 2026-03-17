"""
Integration tests for the engine server.

These tests spin up a real engine + simulated clients over Unix sockets
to verify the core architectural properties:
- tick independence from agent latency
- first-write-wins duplicate handling
- deadline miss -> fallback action
- violation tracking -> forfeit
- rate limiting
"""

import asyncio
import os
import time
import pytest
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared.protocol import (
    read_message, write_message, encode_message,
    make_hello, make_action,
    MsgType, MAX_MESSAGE_SIZE,
)
from shared.game_adapter import StubGame
from engine.server import Engine, EngineConfig


# Use a unique socket dir per test to avoid collisions
def make_config(**overrides) -> EngineConfig:
    defaults = dict(
        tick_rate_hz=20.0,      # Fast ticks for quick tests
        deadline_fraction=0.8,
        max_violations=5,
        rate_limit_per_tick=5,
        socket_dir=f"/tmp/pvp_test_{os.getpid()}_{id(overrides)}",
    )
    defaults.update(overrides)
    return EngineConfig(**defaults)


async def connect_player(player_id: str, config: EngineConfig):
    """Connect a test client to the engine socket."""
    sock_path = os.path.join(config.socket_dir, f"{player_id}.sock")
    for _ in range(50):
        try:
            reader, writer = await asyncio.open_unix_connection(sock_path)
            await write_message(writer, make_hello(player_id))
            return reader, writer
        except (FileNotFoundError, ConnectionRefusedError):
            await asyncio.sleep(0.05)
    raise ConnectionError(f"Could not connect to {sock_path}")


async def read_until_type(reader, msg_type: str, timeout: float = 5.0) -> dict:
    """Read messages until we get one of the expected type."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        msg = await asyncio.wait_for(read_message(reader), timeout=timeout)
        if msg.get("type") == msg_type:
            return msg
    raise TimeoutError(f"Never received message type {msg_type}")


async def drain_messages(reader, timeout: float = 0.5) -> list[dict]:
    """Read all available messages until timeout."""
    msgs = []
    try:
        while True:
            msg = await asyncio.wait_for(read_message(reader), timeout=timeout)
            msgs.append(msg)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError):
        pass
    return msgs


class TestNormalMatch:
    """Test that a normal match with two well-behaved agents runs to completion."""

    @pytest.mark.asyncio
    async def test_full_match_completes(self):
        config = make_config(tick_rate_hz=50.0)
        game = StubGame()
        engine = Engine(game, config)

        async def agent(pid):
            r, w = await connect_player(pid, config)
            # Read match_start
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                msg = await read_message(r)
                if msg["type"] == MsgType.OBSERVATION:
                    await write_message(w, make_action(msg["tick"], pid, {"move": "right"}))
                elif msg["type"] == MsgType.MATCH_END:
                    w.close()
                    return msg["result"]
                elif msg["type"] == MsgType.FORFEIT:
                    w.close()
                    return None

        engine_task = asyncio.create_task(engine.run())
        a_task = asyncio.create_task(agent("player_a"))
        b_task = asyncio.create_task(agent("player_b"))

        result = await asyncio.wait_for(engine_task, timeout=15.0)
        result_a = await asyncio.wait_for(a_task, timeout=2.0)
        result_b = await asyncio.wait_for(b_task, timeout=2.0)

        assert result["reason"] == "max_ticks_reached"
        assert result["winner"] == "draw"  # Both always move right -> same score
        assert result_a == result
        assert result_b == result
        assert engine.tick == StubGame.MAX_TICKS

        # Verify metrics
        for pid, conn in engine.players.items():
            assert conn.actions_accepted == StubGame.MAX_TICKS
            assert conn.deadlines_missed == 0
            assert conn.violations == 0


class TestDeadlineMiss:
    """Test that missed deadlines result in fallback actions."""

    @pytest.mark.asyncio
    async def test_silent_agent_gets_fallback(self):
        config = make_config(tick_rate_hz=50.0)
        game = StubGame()
        game.MAX_TICKS = 5  # Short match
        engine = Engine(game, config)

        async def responsive_agent(pid):
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                msg = await read_message(r)
                if msg["type"] == MsgType.OBSERVATION:
                    await write_message(w, make_action(msg["tick"], pid, {"move": "right"}))
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    w.close()
                    return

        async def silent_agent(pid):
            """Connects but never sends actions."""
            r, w = await connect_player(pid, config)
            msgs = await drain_messages(r, timeout=5.0)
            w.close()

        engine_task = asyncio.create_task(engine.run())
        a_task = asyncio.create_task(responsive_agent("player_a"))
        b_task = asyncio.create_task(silent_agent("player_b"))

        result = await asyncio.wait_for(engine_task, timeout=15.0)
        await asyncio.wait_for(a_task, timeout=2.0)
        await asyncio.wait_for(b_task, timeout=2.0)

        # player_a moved every tick, player_b missed every deadline
        conn_a = engine.players["player_a"]
        conn_b = engine.players["player_b"]
        assert conn_a.actions_accepted == 5
        assert conn_b.deadlines_missed == 5
        assert conn_b.actions_accepted == 0
        # player_a should win (moves score, fallback "stay" doesn't)
        assert result["winner"] == "player_a"


class TestDuplicateHandling:
    """Test first-write-wins policy for duplicate actions."""

    @pytest.mark.asyncio
    async def test_first_action_wins_duplicates_are_violations(self):
        config = make_config(tick_rate_hz=10.0, max_violations=100)
        game = StubGame()
        game.MAX_TICKS = 3
        engine = Engine(game, config)

        async def normal_agent(pid):
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                msg = await read_message(r)
                if msg["type"] == MsgType.OBSERVATION:
                    await write_message(w, make_action(msg["tick"], pid, {"move": "right"}))
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    w.close()
                    return

        async def duplicate_agent(pid):
            """Sends first action as 'left', then duplicates as 'right'."""
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                msg = await read_message(r)
                if msg["type"] == MsgType.OBSERVATION:
                    tick = msg["tick"]
                    # First action: left
                    await write_message(w, make_action(tick, pid, {"move": "left"}))
                    # Duplicate: right (should be rejected)
                    await write_message(w, make_action(tick, pid, {"move": "right"}))
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    w.close()
                    return

        engine_task = asyncio.create_task(engine.run())
        a_task = asyncio.create_task(normal_agent("player_a"))
        b_task = asyncio.create_task(duplicate_agent("player_b"))

        result = await asyncio.wait_for(engine_task, timeout=15.0)
        await asyncio.wait_for(a_task, timeout=2.0)
        await asyncio.wait_for(b_task, timeout=2.0)

        conn_b = engine.players["player_b"]
        # 3 ticks, 1 duplicate per tick = 3 violations
        assert conn_b.violations == 3
        assert conn_b.actions_accepted == 3  # First action still accepted
        # Verify first-write-wins: player_b scored with "left" (the first action)
        assert result["scores"]["player_b"] == 3  # 3 ticks of "left"


class TestForfeit:
    """Test that excessive violations trigger automatic forfeit."""

    @pytest.mark.asyncio
    async def test_spam_causes_forfeit(self):
        config = make_config(tick_rate_hz=10.0, max_violations=5, rate_limit_per_tick=20)
        game = StubGame()
        engine = Engine(game, config)

        async def normal_agent(pid):
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                msg = await read_message(r)
                if msg["type"] == MsgType.OBSERVATION:
                    await write_message(w, make_action(msg["tick"], pid, {"move": "right"}))
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    w.close()
                    return

        async def spam_agent(pid):
            """Sends many duplicates per tick to trigger forfeit."""
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                try:
                    msg = await read_message(r)
                except asyncio.IncompleteReadError:
                    break
                if msg["type"] == MsgType.OBSERVATION:
                    tick = msg["tick"]
                    for i in range(8):  # First is valid, rest are duplicates
                        await write_message(w, make_action(tick, pid, {"move": "right"}))
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    break
            w.close()

        engine_task = asyncio.create_task(engine.run())
        a_task = asyncio.create_task(normal_agent("player_a"))
        b_task = asyncio.create_task(spam_agent("player_b"))

        result = await asyncio.wait_for(engine_task, timeout=15.0)
        await asyncio.wait_for(a_task, timeout=2.0)
        await asyncio.wait_for(b_task, timeout=2.0)

        conn_b = engine.players["player_b"]
        assert conn_b.forfeited
        assert conn_b.violations >= 5
        assert result["reason"] == "opponent_forfeit"
        assert result["winner"] == "player_a"


class TestMalformedMessages:
    """Test that malformed messages are handled as violations."""

    @pytest.mark.asyncio
    async def test_malformed_action_is_violation(self):
        config = make_config(tick_rate_hz=10.0, max_violations=100)
        game = StubGame()
        game.MAX_TICKS = 3
        engine = Engine(game, config)

        async def normal_agent(pid):
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                msg = await read_message(r)
                if msg["type"] == MsgType.OBSERVATION:
                    await write_message(w, make_action(msg["tick"], pid, {"move": "right"}))
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    w.close()
                    return

        async def malformed_agent(pid):
            """Sends valid action + malformed message each tick."""
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                msg = await read_message(r)
                if msg["type"] == MsgType.OBSERVATION:
                    tick = msg["tick"]
                    await write_message(w, make_action(tick, pid, {"move": "left"}))
                    # Send garbage
                    await write_message(w, {"type": "action", "garbage": True})
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    w.close()
                    return

        engine_task = asyncio.create_task(engine.run())
        a_task = asyncio.create_task(normal_agent("player_a"))
        b_task = asyncio.create_task(malformed_agent("player_b"))

        result = await asyncio.wait_for(engine_task, timeout=15.0)
        await asyncio.wait_for(a_task, timeout=2.0)
        await asyncio.wait_for(b_task, timeout=2.0)

        conn_b = engine.players["player_b"]
        assert conn_b.violations == 3  # One malformed msg per tick
        assert conn_b.actions_accepted == 3  # Valid actions still accepted


class TestTickTimingIndependence:
    """Test that the engine tick rate is independent of agent behavior."""

    @pytest.mark.asyncio
    async def test_tick_duration_consistent(self):
        config = make_config(tick_rate_hz=20.0)
        game = StubGame()
        game.MAX_TICKS = 10
        engine = Engine(game, config)

        async def agent(pid):
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                msg = await read_message(r)
                if msg["type"] == MsgType.OBSERVATION:
                    await write_message(w, make_action(msg["tick"], pid, {"move": "right"}))
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    w.close()
                    return

        engine_task = asyncio.create_task(engine.run())
        a_task = asyncio.create_task(agent("player_a"))
        b_task = asyncio.create_task(agent("player_b"))

        await asyncio.wait_for(engine_task, timeout=15.0)
        await asyncio.wait_for(a_task, timeout=2.0)
        await asyncio.wait_for(b_task, timeout=2.0)

        # Tick timings should be close to the expected period (50ms at 20Hz)
        expected_ms = 1000.0 / config.tick_rate_hz  # 50ms
        for t in engine.tick_timings:
            # Allow 30ms tolerance for test environments / CI
            assert t["duration_ms"] < expected_ms + 30, (
                f"Tick {t['tick']} took {t['duration_ms']:.1f}ms, expected ~{expected_ms}ms"
            )


class TestRateLimit:
    """Test that rate limiting kicks in on message floods."""

    @pytest.mark.asyncio
    async def test_rate_limit_triggers_violations(self):
        config = make_config(tick_rate_hz=10.0, rate_limit_per_tick=3, max_violations=100)
        game = StubGame()
        game.MAX_TICKS = 2
        engine = Engine(game, config)

        async def normal_agent(pid):
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                msg = await read_message(r)
                if msg["type"] == MsgType.OBSERVATION:
                    await write_message(w, make_action(msg["tick"], pid, {"move": "right"}))
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    w.close()
                    return

        async def flood_agent(pid):
            """Sends way more messages than the rate limit allows."""
            r, w = await connect_player(pid, config)
            await read_until_type(r, MsgType.MATCH_START)
            while True:
                try:
                    msg = await read_message(r)
                except asyncio.IncompleteReadError:
                    break
                if msg["type"] == MsgType.OBSERVATION:
                    tick = msg["tick"]
                    # Send 6 messages (limit is 3)
                    for _ in range(6):
                        await write_message(w, make_action(tick, pid, {"move": "right"}))
                elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
                    break
            w.close()

        engine_task = asyncio.create_task(engine.run())
        a_task = asyncio.create_task(normal_agent("player_a"))
        b_task = asyncio.create_task(flood_agent("player_b"))

        await asyncio.wait_for(engine_task, timeout=15.0)
        await asyncio.wait_for(a_task, timeout=2.0)
        await asyncio.wait_for(b_task, timeout=2.0)

        conn_b = engine.players["player_b"]
        # Should have violations from both rate limiting and duplicate actions
        assert conn_b.violations > 0
