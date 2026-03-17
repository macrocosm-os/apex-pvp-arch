"""
Slow agent that simulates heavy inference and frequently misses deadlines.
Demonstrates that the engine clock is independent of agent latency.
"""

import asyncio
import logging
import os
import random
import time
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agent.base import BaseAgent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
log = logging.getLogger("slow_agent")


class SlowAgent(BaseAgent):
    def decide(self, observation: dict) -> dict:
        # Simulate heavy ML inference: sleep 200-800ms
        # With a 2Hz tick (500ms period) and 80% deadline, this will miss often
        delay = random.uniform(0.2, 0.8)
        log.info(f"[{self.player_id}] 'thinking' for {delay*1000:.0f}ms...")
        time.sleep(delay)  # Blocking sleep simulates CPU-bound inference
        return {"move": random.choice(["left", "right"])}


async def main():
    player_id = os.environ.get("PLAYER_ID", "player_b")
    socket_dir = os.environ.get("SOCKET_DIR", "/tmp/pvp_sockets")
    agent = SlowAgent(player_id, socket_dir)
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
