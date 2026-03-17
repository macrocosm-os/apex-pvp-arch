"""
Authoritative PvP game engine server.

Architecture:
- Fixed-rate tick loop driven by monotonic clock (never waits on agents).
- One Unix domain socket per player (full-duplex, persistent connection).
- Per-player connection handler with rate limiting, size validation, violation tracking.
- First valid action per tick wins (strict competitive policy).
- Automatic forfeit on excessive protocol violations.

The engine never imports ML dependencies and never calls agent inference.
"""

import asyncio
import logging
import time
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared.protocol import (
    MsgType, read_message, write_message, validate_message,
    make_observation, make_match_start, make_match_end, make_forfeit, make_error,
)
from shared.game_adapter import GameAdapter, StubGame

log = logging.getLogger("engine")


# --- Configuration ---

class EngineConfig:
    tick_rate_hz: float = 2.0          # Ticks per second
    deadline_fraction: float = 0.8     # Fraction of tick period given as action deadline
    max_violations: int = 10           # Forfeit threshold
    rate_limit_per_tick: int = 5       # Max messages accepted per player per tick period
    socket_dir: str = "/tmp/pvp_sockets"

    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)

    @property
    def tick_period(self) -> float:
        return 1.0 / self.tick_rate_hz

    @property
    def deadline_offset(self) -> float:
        return self.tick_period * self.deadline_fraction


# --- Per-player connection state ---

class PlayerConnection:
    """
    Manages one player's socket connection, action buffer, and violation tracking.
    All enforcement is here — this is the trust boundary.
    """

    def __init__(self, player_id: str, config: EngineConfig):
        self.player_id = player_id
        self.config = config
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.connected = False
        self.forfeited = False
        self.forfeit_reason: str = ""

        # Action buffer: stores the accepted action for current tick (first-write-wins)
        self._current_tick_action: dict | None = None
        self._current_tick: int = -1

        # Violation tracking
        self.violations: int = 0
        self.violation_log: list[str] = []

        # Rate limiting: message count in current tick window
        self._msg_count_this_tick: int = 0

        # Metrics
        self.actions_accepted: int = 0
        self.actions_rejected: int = 0
        self.deadlines_missed: int = 0

    def reset_tick(self, tick: int) -> None:
        """Called at start of each tick to reset per-tick state."""
        self._current_tick = tick
        self._current_tick_action = None
        self._msg_count_this_tick = 0

    def get_action(self) -> dict | None:
        """Get the accepted action for current tick (or None if missed)."""
        return self._current_tick_action

    def record_violation(self, reason: str) -> None:
        self.violations += 1
        self.violation_log.append(f"tick={self._current_tick}: {reason}")
        log.warning(f"[{self.player_id}] VIOLATION #{self.violations}: {reason}")
        if self.violations >= self.config.max_violations:
            self.forfeited = True
            self.forfeit_reason = f"exceeded max violations ({self.violations})"
            log.error(f"[{self.player_id}] FORFEITED: {self.forfeit_reason}")

    def process_action(self, msg: dict, now: float, deadline: float) -> bool:
        """
        Process an incoming action message. Returns True if accepted.

        Policy: FIRST valid action per tick wins. Later submissions for the same tick
        are protocol violations. This is the strict competitive interpretation —
        players must commit to their action.
        """
        # Rate limit check
        self._msg_count_this_tick += 1
        if self._msg_count_this_tick > self.config.rate_limit_per_tick:
            self.record_violation("rate limit exceeded")
            return False

        # Validate message structure
        valid, err = validate_message(msg, MsgType.ACTION)
        if not valid:
            self.record_violation(f"malformed action: {err}")
            return False

        # Player ID must match
        if msg["player_id"] != self.player_id:
            self.record_violation(f"wrong player_id: {msg['player_id']}")
            return False

        msg_tick = msg["tick"]

        # Stale tick (action for a past tick)
        if msg_tick < self._current_tick:
            self.record_violation(f"stale tick {msg_tick} (current: {self._current_tick})")
            return False

        # Future tick (shouldn't happen)
        if msg_tick > self._current_tick:
            self.record_violation(f"future tick {msg_tick} (current: {self._current_tick})")
            return False

        # Past deadline
        if now > deadline:
            self.actions_rejected += 1
            log.debug(f"[{self.player_id}] action for tick {msg_tick} arrived after deadline")
            return False

        # Duplicate action for this tick — FIRST WRITE WINS, later ones are violations
        if self._current_tick_action is not None:
            self.record_violation(f"duplicate action for tick {msg_tick}")
            self.actions_rejected += 1
            return False

        # Accept!
        self._current_tick_action = msg["data"]
        self.actions_accepted += 1
        log.info(f"[{self.player_id}] action ACCEPTED for tick {msg_tick} "
                 f"(latency: {(now - (deadline - self.config.deadline_offset)) * 1000:.1f}ms)")
        return True


# --- Receiver task: reads messages from a player's socket ---

async def player_receiver(conn: PlayerConnection, engine: "Engine") -> None:
    """
    Continuously read messages from a player connection.
    Runs as an independent task — engine tick loop never blocks on this.
    """
    assert conn.reader is not None
    try:
        while not conn.forfeited and not engine.done:
            try:
                msg = await read_message(conn.reader)
            except asyncio.IncompleteReadError:
                log.info(f"[{conn.player_id}] disconnected (EOF)")
                conn.connected = False
                break
            except ValueError as e:
                conn.record_violation(f"bad message frame: {e}")
                continue
            except Exception as e:
                log.error(f"[{conn.player_id}] read error: {e}")
                conn.connected = False
                break

            if msg is None:
                break

            msg_type = msg.get("type")

            if msg_type == MsgType.ACTION:
                conn.process_action(msg, time.monotonic(), engine.current_deadline)
            else:
                conn.record_violation(f"unexpected message type: {msg_type}")

    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.error(f"[{conn.player_id}] receiver crashed: {e}")


# --- Main engine ---

class Engine:
    def __init__(self, game: GameAdapter, config: EngineConfig | None = None):
        self.game = game
        self.config = config or EngineConfig()
        self.players: dict[str, PlayerConnection] = {}
        self.tick: int = 0
        self.done: bool = False
        self.current_deadline: float = 0.0
        self._receiver_tasks: list[asyncio.Task] = []

        # Metrics
        self.tick_timings: list[dict] = []

    async def run(self) -> dict:
        """Run a complete match. Returns the match result."""
        player_ids = self.game.get_player_ids()
        for pid in player_ids:
            self.players[pid] = PlayerConnection(pid, self.config)

        # Wait for player connections
        await self._accept_connections()

        # Send match start
        config = self.game.reset()
        for pid, conn in self.players.items():
            if conn.connected:
                await write_message(conn.writer, make_match_start(pid, config))

        # Start receiver tasks
        for pid, conn in self.players.items():
            task = asyncio.create_task(player_receiver(conn, self))
            self._receiver_tasks.append(task)

        # Run tick loop
        result = await self._tick_loop()

        # Send match end
        for pid, conn in self.players.items():
            if conn.connected and not conn.forfeited:
                try:
                    await write_message(conn.writer, make_match_end(result))
                except Exception:
                    pass

        # Send forfeit notifications
        for pid, conn in self.players.items():
            if conn.forfeited and conn.connected:
                try:
                    await write_message(conn.writer, make_forfeit(conn.forfeit_reason))
                except Exception:
                    pass

        self.done = True
        for task in self._receiver_tasks:
            task.cancel()
        await asyncio.gather(*self._receiver_tasks, return_exceptions=True)

        # Close connections
        for conn in self.players.values():
            if conn.writer:
                conn.writer.close()

        self._print_summary(result)
        return result

    async def _accept_connections(self) -> None:
        """Start Unix socket servers and wait for all players to connect."""
        os.makedirs(self.config.socket_dir, exist_ok=True)

        connected = asyncio.Event()
        pending = set(self.players.keys())

        async def handle_connection(reader, writer, expected_pid):
            try:
                msg = await asyncio.wait_for(read_message(reader), timeout=5.0)
            except Exception as e:
                log.error(f"Handshake failed for {expected_pid}: {e}")
                writer.close()
                return

            valid, err = validate_message(msg, MsgType.HELLO)
            if not valid or msg.get("player_id") != expected_pid:
                log.error(f"Bad hello from {expected_pid}: {err}")
                writer.close()
                return

            conn = self.players[expected_pid]
            conn.reader = reader
            conn.writer = writer
            conn.connected = True
            log.info(f"[{expected_pid}] connected")
            pending.discard(expected_pid)
            if not pending:
                connected.set()

        servers = []
        for pid in self.players:
            sock_path = os.path.join(self.config.socket_dir, f"{pid}.sock")
            if os.path.exists(sock_path):
                os.unlink(sock_path)

            server = await asyncio.start_unix_server(
                lambda r, w, p=pid: handle_connection(r, w, p),
                path=sock_path,
            )
            servers.append(server)
            log.info(f"Listening for {pid} on {sock_path}")

        # Wait for all players with timeout
        try:
            await asyncio.wait_for(connected.wait(), timeout=30.0)
        except asyncio.TimeoutError:
            log.error(f"Timeout waiting for players: {pending} never connected")
            for pid in pending:
                self.players[pid].forfeited = True
                self.players[pid].forfeit_reason = "failed to connect"

        for s in servers:
            s.close()

    async def _tick_loop(self) -> dict:
        """Main authoritative tick loop driven by monotonic clock."""
        tick_period = self.config.tick_period
        deadline_offset = self.config.deadline_offset

        while not self.game.is_terminal():
            tick_start = time.monotonic()
            self.current_deadline = tick_start + deadline_offset

            # Check for forfeits
            active_players = [p for p, c in self.players.items() if not c.forfeited]
            if len(active_players) < 2:
                # One or both players forfeited — game over
                remaining = active_players[0] if active_players else None
                return {
                    "winner": remaining,
                    "reason": "opponent_forfeit",
                    "scores": {},
                }

            # Reset per-tick state
            for conn in self.players.values():
                conn.reset_tick(self.tick)

            # Build and send observations
            for pid, conn in self.players.items():
                if conn.connected and not conn.forfeited:
                    obs = self.game.build_observation(pid)
                    try:
                        await write_message(
                            conn.writer,
                            make_observation(self.tick, self.current_deadline, obs, pid),
                        )
                    except Exception as e:
                        log.error(f"[{pid}] failed to send observation: {e}")

            # Wait until deadline (engine clock — never depends on agent latency)
            sleep_time = self.current_deadline - time.monotonic()
            if sleep_time > 0:
                await asyncio.sleep(sleep_time)

            # Sample actions at deadline
            actions: dict[str, dict] = {}
            tick_info = {"tick": self.tick, "actions": {}}

            for pid, conn in self.players.items():
                if conn.forfeited:
                    continue

                action = conn.get_action()
                if action is not None:
                    actions[pid] = action
                    tick_info["actions"][pid] = "accepted"
                else:
                    # Missed deadline — use fallback
                    fallback = self.game.get_fallback_action(pid)
                    actions[pid] = fallback
                    conn.deadlines_missed += 1
                    tick_info["actions"][pid] = "fallback"
                    log.info(f"[{pid}] MISSED deadline tick={self.tick}, using fallback")

            # Advance game
            self.game.apply_actions(actions)

            # Record timing
            tick_end = time.monotonic()
            tick_info["duration_ms"] = (tick_end - tick_start) * 1000
            tick_info["deadline_ts"] = self.current_deadline
            self.tick_timings.append(tick_info)

            log.info(f"TICK {self.tick} | duration={tick_info['duration_ms']:.1f}ms | "
                     f"actions={tick_info['actions']}")

            self.tick += 1

            # Maintain fixed tick rate: sleep for remainder of tick period
            elapsed = time.monotonic() - tick_start
            remaining = tick_period - elapsed
            if remaining > 0:
                await asyncio.sleep(remaining)

        return self.game.result()

    def _print_summary(self, result: dict) -> None:
        """Print match summary with metrics."""
        print("\n" + "=" * 60)
        print("MATCH SUMMARY")
        print("=" * 60)
        print(f"Result: {result}")
        print(f"Ticks played: {self.tick}")
        print()
        for pid, conn in self.players.items():
            print(f"  [{pid}]")
            print(f"    Actions accepted:  {conn.actions_accepted}")
            print(f"    Actions rejected:  {conn.actions_rejected}")
            print(f"    Deadlines missed:  {conn.deadlines_missed}")
            print(f"    Violations:        {conn.violations}")
            print(f"    Forfeited:         {conn.forfeited}")
            if conn.forfeited:
                print(f"    Forfeit reason:    {conn.forfeit_reason}")
            if conn.violation_log:
                print(f"    Violation log:")
                for v in conn.violation_log:
                    print(f"      - {v}")
        print("=" * 60)

        if self.tick_timings:
            durations = [t["duration_ms"] for t in self.tick_timings]
            print(f"Tick timing: min={min(durations):.1f}ms, "
                  f"max={max(durations):.1f}ms, "
                  f"avg={sum(durations)/len(durations):.1f}ms")
        print()


# --- Entry point ---

async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    config = EngineConfig(
        tick_rate_hz=float(os.environ.get("TICK_RATE", "2")),
        deadline_fraction=float(os.environ.get("DEADLINE_FRACTION", "0.8")),
        max_violations=int(os.environ.get("MAX_VIOLATIONS", "10")),
        socket_dir=os.environ.get("SOCKET_DIR", "/tmp/pvp_sockets"),
    )

    game = StubGame()
    engine = Engine(game, config)
    await engine.run()


if __name__ == "__main__":
    asyncio.run(main())
