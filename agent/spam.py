"""
Spammy/malicious agent that:
1. Sends multiple actions per tick (duplicate submissions)
2. Sends malformed messages
3. Floods the server with rapid-fire messages

Demonstrates that the engine defends itself and eventually forfeits this player.
"""

import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agent.base import BaseAgent
from shared.protocol import write_message, make_action

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
log = logging.getLogger("spam_agent")


class SpamAgent(BaseAgent):
    """
    Intentionally misbehaving agent.
    Bypasses the base class courtesy guards to demonstrate server enforcement.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._tick_count = 0

    def decide(self, observation: dict) -> dict:
        return {"move": "right"}

    async def run(self) -> None:
        """Override run to inject malicious behavior."""
        from shared.protocol import MsgType, read_message, make_hello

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
                    log.info(f"[{self.player_id}] match started, time to cause trouble...")

                elif msg_type == MsgType.OBSERVATION:
                    tick = msg["tick"]
                    self._tick_count += 1

                    # Strategy 1: Send a valid action first
                    await write_message(self.writer,
                        make_action(tick, self.player_id, {"move": "right"}))

                    # Strategy 2: Immediately send DUPLICATE actions for same tick
                    # (bypassing client-side guard on purpose)
                    for i in range(3):
                        await write_message(self.writer,
                            make_action(tick, self.player_id, {"move": "left"}))
                        log.info(f"[{self.player_id}] sent SPAM action #{i+2} for tick {tick}")

                    # Strategy 3: Every few ticks, send a malformed message
                    if self._tick_count % 3 == 0:
                        await write_message(self.writer,
                            {"type": "action", "garbage": True})
                        log.info(f"[{self.player_id}] sent MALFORMED message")

                elif msg_type == MsgType.FORFEIT:
                    log.warning(f"[{self.player_id}] GOT FORFEITED: {msg.get('reason')}")
                    break

                elif msg_type == MsgType.MATCH_END:
                    log.info(f"[{self.player_id}] match ended: {msg.get('result')}")
                    break

        except asyncio.CancelledError:
            pass
        finally:
            if self.writer:
                self.writer.close()


async def main():
    player_id = os.environ.get("PLAYER_ID", "player_b")
    socket_dir = os.environ.get("SOCKET_DIR", "/tmp/pvp_sockets")
    agent = SpamAgent(player_id, socket_dir)
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
