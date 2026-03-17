"""
Normal well-behaved agent.
Picks a random valid move each tick, responds promptly.
"""

import asyncio
import logging
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agent.base import BaseAgent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)


class NormalAgent(BaseAgent):
    def decide(self, observation: dict) -> dict:
        move = random.choice(["left", "right", "stay"])
        return {"move": move}


async def main():
    player_id = os.environ.get("PLAYER_ID", "player_a")
    socket_dir = os.environ.get("SOCKET_DIR", "/tmp/pvp_sockets")
    agent = NormalAgent(player_id, socket_dir)
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
