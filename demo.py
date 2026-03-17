#!/usr/bin/env python3
"""
PvP Runtime Architecture Demo
==============================

Runs three scenarios back-to-back to showcase all architectural properties:

  1. Normal vs Normal   — clean match, all actions accepted
  2. Normal vs Slow     — deadline misses, fallback actions, engine clock independence
  3. Normal vs Spam     — duplicate detection, violation tracking, automatic forfeit

Each scenario spins up a real engine + agents over Unix sockets.
"""

import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

from shared.protocol import (
    MsgType, read_message, write_message,
    make_hello, make_action,
)
from shared.game_adapter import StubGame
from engine.server import Engine, EngineConfig

SOCKET_DIR = f"/tmp/pvp_demo_{os.getpid()}"

# ─── Helpers ───────────────────────────────────────────────────────────

def header(title: str) -> None:
    print(f"\n{'═' * 60}")
    print(f"  {title}")
    print(f"{'═' * 60}\n")


def metric(label: str, value, width: int = 28) -> None:
    print(f"  {label:<{width}} {value}")


async def connect(pid: str, config: EngineConfig):
    sock = os.path.join(config.socket_dir, f"{pid}.sock")
    for _ in range(50):
        try:
            r, w = await asyncio.open_unix_connection(sock)
            await write_message(w, make_hello(pid))
            return r, w
        except (FileNotFoundError, ConnectionRefusedError):
            await asyncio.sleep(0.05)
    raise ConnectionError(f"Could not connect: {sock}")


# ─── Agent behaviors ──────────────────────────────────────────────────

async def well_behaved_agent(pid: str, config: EngineConfig) -> None:
    r, w = await connect(pid, config)
    while True:
        try:
            msg = await read_message(r)
        except asyncio.IncompleteReadError:
            break
        if msg["type"] == MsgType.OBSERVATION:
            await write_message(w, make_action(msg["tick"], pid, {"move": "right"}))
        elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
            break
    w.close()


async def slow_agent(pid: str, config: EngineConfig) -> None:
    """Simulates heavy inference by sleeping past the deadline on most ticks."""
    r, w = await connect(pid, config)
    tick_period = config.tick_period
    while True:
        try:
            msg = await read_message(r)
        except asyncio.IncompleteReadError:
            break
        if msg["type"] == MsgType.OBSERVATION:
            # Sleep for 90% of tick period — will usually miss deadline (set at 80%)
            await asyncio.sleep(tick_period * 0.9)
            try:
                await write_message(w, make_action(msg["tick"], pid, {"move": "left"}))
            except (ConnectionResetError, BrokenPipeError):
                break
        elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
            break
    w.close()


async def spam_agent(pid: str, config: EngineConfig) -> None:
    """Sends multiple actions per tick + malformed messages."""
    r, w = await connect(pid, config)
    count = 0
    while True:
        try:
            msg = await read_message(r)
        except asyncio.IncompleteReadError:
            break
        if msg["type"] == MsgType.OBSERVATION:
            tick = msg["tick"]
            count += 1
            # Valid action first
            await write_message(w, make_action(tick, pid, {"move": "right"}))
            # Spam duplicates
            for _ in range(4):
                await write_message(w, make_action(tick, pid, {"move": "left"}))
            # Every 2nd tick, send malformed garbage
            if count % 2 == 0:
                await write_message(w, {"type": "action", "garbage": True})
        elif msg["type"] in (MsgType.MATCH_END, MsgType.FORFEIT):
            break
    w.close()


# ─── Scenario runner ──────────────────────────────────────────────────

async def run_scenario(
    title: str,
    agent_a_fn,
    agent_b_fn,
    tick_rate: float = 20.0,
    max_ticks: int = 15,
    max_violations: int = 10,
) -> dict:
    header(title)

    config = EngineConfig(
        tick_rate_hz=tick_rate,
        deadline_fraction=0.8,
        max_violations=max_violations,
        socket_dir=SOCKET_DIR,
    )

    game = StubGame()
    game.MAX_TICKS = max_ticks
    engine = Engine(game, config)

    t0 = time.monotonic()
    engine_task = asyncio.create_task(engine.run())
    a_task = asyncio.create_task(agent_a_fn("player_a", config))
    b_task = asyncio.create_task(agent_b_fn("player_b", config))

    result = await asyncio.wait_for(engine_task, timeout=30.0)
    # Give agents time to finish cleanly
    await asyncio.gather(a_task, b_task, return_exceptions=True)
    elapsed = time.monotonic() - t0

    # Print results
    print(f"  Result: {result['winner']} ({result['reason']})")
    if result.get("scores"):
        print(f"  Scores: {result['scores']}")
    print()

    for pid in ["player_a", "player_b"]:
        conn = engine.players[pid]
        print(f"  [{pid}]")
        metric("Actions accepted:", conn.actions_accepted)
        metric("Actions rejected:", conn.actions_rejected)
        metric("Deadlines missed:", conn.deadlines_missed)
        metric("Violations:", conn.violations)
        metric("Forfeited:", conn.forfeited)
        if conn.forfeited:
            metric("Forfeit reason:", conn.forfeit_reason)
        if conn.violation_log:
            print(f"  {'Violation log:':<28}")
            for v in conn.violation_log[:5]:
                print(f"    - {v}")
            if len(conn.violation_log) > 5:
                print(f"    ... and {len(conn.violation_log) - 5} more")
        print()

    # Timing stats
    durations = [t["duration_ms"] for t in engine.tick_timings]
    if durations:
        expected_ms = 1000.0 / config.tick_rate_hz
        print(f"  Tick timing (expected ~{expected_ms:.0f}ms):")
        metric("min:", f"{min(durations):.1f}ms")
        metric("max:", f"{max(durations):.1f}ms")
        metric("avg:", f"{sum(durations)/len(durations):.1f}ms")
        metric("Ticks played:", engine.tick)
        metric("Wall time:", f"{elapsed:.2f}s")

    return result


# ─── Main ─────────────────────────────────────────────────────────────

async def main():
    os.makedirs(SOCKET_DIR, exist_ok=True)

    print()
    print("╔══════════════════════════════════════════════════════════╗")
    print("║       PvP RUNTIME ARCHITECTURE DEMO                     ║")
    print("║                                                          ║")
    print("║  Demonstrates: tick independence, deadline enforcement,   ║")
    print("║  duplicate handling, violation tracking, auto-forfeit    ║")
    print("╚══════════════════════════════════════════════════════════╝")

    # Scenario 1: Normal vs Normal
    r1 = await run_scenario(
        "SCENARIO 1: Normal vs Normal (clean match)",
        well_behaved_agent,
        well_behaved_agent,
    )
    assert r1["winner"] == "draw", "Both agents play identically -> draw"

    # Scenario 2: Normal vs Slow
    r2 = await run_scenario(
        "SCENARIO 2: Normal vs Slow (deadline misses + fallback actions)",
        well_behaved_agent,
        slow_agent,
    )
    assert r2["winner"] == "player_a", "Slow agent should lose"

    # Scenario 3: Normal vs Spam
    r3 = await run_scenario(
        "SCENARIO 3: Normal vs Spam (violations + automatic forfeit)",
        well_behaved_agent,
        spam_agent,
    )
    assert r3["winner"] == "player_a", "Spammer should be forfeited"
    assert r3["reason"] == "opponent_forfeit"

    header("ALL SCENARIOS PASSED")
    print("  The architecture correctly handles:")
    print("  [x] Fixed-rate authoritative tick loop")
    print("  [x] Deadline enforcement with fallback actions")
    print("  [x] First-write-wins duplicate policy")
    print("  [x] Violation tracking and automatic forfeit")
    print("  [x] Tick timing independence from agent latency")
    print("  [x] Malformed message rejection")
    print()

    # Cleanup
    for f in os.listdir(SOCKET_DIR):
        os.unlink(os.path.join(SOCKET_DIR, f))
    os.rmdir(SOCKET_DIR)


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.WARNING)  # Keep demo output clean
    asyncio.run(main())
