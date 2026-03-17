"""
Match supervisor / launcher.

Starts the engine and both agents, streams logs, and prints match results.
Can be run directly for local development or used inside docker-compose.
"""

import argparse
import asyncio
import logging
import os
import signal
import subprocess
import sys
import time

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [supervisor] %(levelname)s: %(message)s",
)
log = logging.getLogger("supervisor")

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOCKET_DIR = "/tmp/pvp_sockets"

AGENT_TYPES = {
    "normal": "agent/normal.py",
    "slow": "agent/slow.py",
    "spam": "agent/spam.py",
}


def launch_process(script: str, env_overrides: dict) -> subprocess.Popen:
    """Launch a Python subprocess with inherited environment + overrides."""
    env = os.environ.copy()
    env.update(env_overrides)
    return subprocess.Popen(
        [sys.executable, os.path.join(REPO_ROOT, script)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


async def stream_output(proc: subprocess.Popen, label: str) -> None:
    """Stream a process's stdout to our log, line by line."""
    loop = asyncio.get_event_loop()
    while True:
        line = await loop.run_in_executor(None, proc.stdout.readline)
        if not line:
            break
        text = line.decode("utf-8", errors="replace").rstrip()
        print(f"[{label}] {text}")


async def run_match(agent_a_type: str, agent_b_type: str, tick_rate: float) -> None:
    """Run a complete match: start engine, start both agents, wait for completion."""
    # Clean up old sockets
    os.makedirs(SOCKET_DIR, exist_ok=True)
    for f in os.listdir(SOCKET_DIR):
        if f.endswith(".sock"):
            os.unlink(os.path.join(SOCKET_DIR, f))

    log.info(f"Starting match: {agent_a_type} vs {agent_b_type} @ {tick_rate}Hz")
    log.info("=" * 60)

    env_base = {"SOCKET_DIR": SOCKET_DIR, "TICK_RATE": str(tick_rate)}

    # Start engine
    engine_proc = launch_process("engine/server.py", env_base)

    # Small delay to let engine start listening
    await asyncio.sleep(0.5)

    # Start agents
    agent_a_script = AGENT_TYPES[agent_a_type]
    agent_b_script = AGENT_TYPES[agent_b_type]

    agent_a_proc = launch_process(agent_a_script, {**env_base, "PLAYER_ID": "player_a"})
    agent_b_proc = launch_process(agent_b_script, {**env_base, "PLAYER_ID": "player_b"})

    procs = {
        "engine": engine_proc,
        "agent_a": agent_a_proc,
        "agent_b": agent_b_proc,
    }

    # Stream all outputs concurrently
    tasks = [
        asyncio.create_task(stream_output(proc, label))
        for label, proc in procs.items()
    ]

    # Wait for engine to finish (it drives the match)
    loop = asyncio.get_event_loop()
    engine_exit = await loop.run_in_executor(None, engine_proc.wait)
    log.info(f"Engine exited with code {engine_exit}")

    # Give agents a moment to finish
    await asyncio.sleep(1)

    # Terminate any lingering agents
    for label, proc in procs.items():
        if proc.poll() is None:
            proc.terminate()
            log.info(f"Terminated {label}")

    for task in tasks:
        task.cancel()

    log.info("Match complete.")


def main():
    parser = argparse.ArgumentParser(description="PvP Match Launcher")
    parser.add_argument("--agent-a", choices=AGENT_TYPES.keys(), default="normal",
                        help="Agent type for player A")
    parser.add_argument("--agent-b", choices=AGENT_TYPES.keys(), default="normal",
                        help="Agent type for player B")
    parser.add_argument("--tick-rate", type=float, default=2.0,
                        help="Engine tick rate in Hz")
    args = parser.parse_args()

    print()
    print("╔══════════════════════════════════════════════╗")
    print("║          PvP MATCH LAUNCHER                  ║")
    print(f"║  Player A: {args.agent_a:<12s}                    ║")
    print(f"║  Player B: {args.agent_b:<12s}                    ║")
    print(f"║  Tick rate: {args.tick_rate}Hz{' ' * (24 - len(str(args.tick_rate)))}     ║")
    print("╚══════════════════════════════════════════════╝")
    print()

    asyncio.run(run_match(args.agent_a, args.agent_b, args.tick_rate))


if __name__ == "__main__":
    main()
