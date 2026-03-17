"""
Base agent client for connecting to the PvP engine.

Handles: socket connection, handshake, message receive loop, action sending.
Subclass and implement `decide()` to create an agent.

Client-side safeguards (double-send guard) are courtesy only —
all trust enforcement is server-side.
"""

import asyncio
import logging
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared.protocol import (
    MsgType, read_message, write_message,
    make_hello, make_action,
)

log = logging.getLogger("agent")


class BaseAgent:
    def __init__(self, player_id: str, socket_dir: str = "/tmp/pvp_sockets"):
        self.player_id = player_id
        self.socket_dir = socket_dir
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None

        # Courtesy double-send guard (server is the real enforcement)
        self._last_action_tick: int = -1

    async def connect(self) -> None:
        """Connect to the engine's Unix socket and send HELLO."""
        sock_path = os.path.join(self.socket_dir, f"{self.player_id}.sock")
        log.info(f"[{self.player_id}] connecting to {sock_path}")

        # Retry connection with backoff (engine may not be listening yet)
        for attempt in range(30):
            try:
                self.reader, self.writer = await asyncio.open_unix_connection(sock_path)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                await asyncio.sleep(0.5)
        else:
            raise ConnectionError(f"Could not connect to {sock_path}")

        await write_message(self.writer, make_hello(self.player_id))
        log.info(f"[{self.player_id}] connected and sent HELLO")

    async def send_action(self, tick: int, data: dict) -> None:
        """
        Send an action to the engine.
        Includes a courtesy client-side guard against accidental double-send.
        """
        if tick <= self._last_action_tick:
            log.warning(f"[{self.player_id}] BLOCKED double-send for tick {tick} (client guard)")
            return

        self._last_action_tick = tick
        try:
            await write_message(self.writer, make_action(tick, self.player_id, data))
        except (ConnectionResetError, BrokenPipeError):
            log.info(f"[{self.player_id}] connection lost while sending action")
            raise

    def decide(self, observation: dict) -> dict:
        """
        Override this to implement your agent's decision logic.
        Returns an action data dict (game-specific).
        Must return quickly to meet the deadline.
        """
        raise NotImplementedError

    async def run(self) -> None:
        """Main agent loop: receive messages, decide, send actions."""
        await self.connect()

        try:
            while True:
                try:
                    msg = await read_message(self.reader)
                except asyncio.IncompleteReadError:
                    log.info(f"[{self.player_id}] server disconnected")
                    break
                except Exception as e:
                    log.error(f"[{self.player_id}] read error: {e}")
                    break

                msg_type = msg.get("type")

                if msg_type == MsgType.MATCH_START:
                    log.info(f"[{self.player_id}] match started: {msg.get('config')}")
                    self.on_match_start(msg.get("config", {}))

                elif msg_type == MsgType.OBSERVATION:
                    tick = msg["tick"]
                    state = msg["state"]
                    action = self.decide(state)
                    try:
                        await self.send_action(tick, action)
                    except (ConnectionResetError, BrokenPipeError):
                        log.info(f"[{self.player_id}] connection lost")
                        break

                elif msg_type == MsgType.MATCH_END:
                    log.info(f"[{self.player_id}] match ended: {msg.get('result')}")
                    self.on_match_end(msg.get("result", {}))
                    break

                elif msg_type == MsgType.FORFEIT:
                    log.warning(f"[{self.player_id}] FORFEITED: {msg.get('reason')}")
                    break

                elif msg_type == MsgType.ERROR:
                    log.error(f"[{self.player_id}] error from server: {msg.get('message')}")

        except asyncio.CancelledError:
            pass
        finally:
            if self.writer:
                self.writer.close()

    def on_match_start(self, config: dict) -> None:
        """Override to handle match start."""
        pass

    def on_match_end(self, result: dict) -> None:
        """Override to handle match end."""
        pass
