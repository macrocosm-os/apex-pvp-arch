# PvP Game Runtime — Architecture POC

Single-machine, multi-container runtime for adversarial agent competition (Bittensor/Apex-style).

## Architecture

```
┌─────────────┐     Unix Socket     ┌─────────────┐
│  Player A   │◄───────────────────►│             │
│  Container  │   (full-duplex)     │   Engine    │
└─────────────┘                     │  Container  │
                                    │             │
┌─────────────┐     Unix Socket     │ (authoritv) │
│  Player B   │◄───────────────────►│             │
│  Container  │   (full-duplex)     └─────────────┘
└─────────────┘
        ▲                                  ▲
        │ CPU/mem limits                   │ Reserved CPU
        │ (can't starve engine)            │ (always responsive)
```

**Key properties:**
- Engine tick loop runs on monotonic clock, never blocks on agents
- First valid action per tick wins (strict competitive policy)
- Server-side enforcement of rate limits, schema validation, duplicate detection
- Automatic forfeit on excessive protocol violations
- Separate containers with resource limits prevent resource hoarding

## Quick Start

### Local (no Docker)

```bash
# Run normal vs normal
python supervisor/launcher.py --agent-a normal --agent-b normal

# Run normal vs slow (demonstrates deadline misses + fallback actions)
python supervisor/launcher.py --agent-a normal --agent-b slow

# Run normal vs spam (demonstrates violation tracking + forfeit)
python supervisor/launcher.py --agent-a normal --agent-b spam

# Custom tick rate
python supervisor/launcher.py --agent-a normal --agent-b slow --tick-rate 4
```

### Docker Compose

```bash
# Build and run (normal vs normal by default)
docker compose up --build

# To run different agent types, edit docker-compose.yml command for player_b:
#   command: ["python", "agent/slow.py"]    # slow agent
#   command: ["python", "agent/spam.py"]    # spammy agent
```

## Project Structure

```
├── shared/
│   ├── protocol.py        # Message framing, types, validation
│   └── game_adapter.py    # GameAdapter ABC + StubGame implementation
├── engine/
│   ├── server.py          # Authoritative engine with tick loop
│   └── Dockerfile
├── agent/
│   ├── base.py            # BaseAgent client with connection handling
│   ├── normal.py          # Well-behaved agent (random moves)
│   ├── slow.py            # Slow agent (simulates heavy inference)
│   ├── spam.py            # Malicious agent (floods duplicates)
│   └── Dockerfile
├── supervisor/
│   └── launcher.py        # Match orchestrator / demo runner
├── docker-compose.yml     # Multi-container setup with resource limits
└── README.md
```

## Design Choices

### Protocol
- **Transport:** Unix domain sockets (low latency, same-machine)
- **Framing:** 4-byte big-endian length prefix + JSON payload
- **64KB message size cap** enforced server-side
- Full-duplex: server pushes observations, client sends actions asynchronously

### Tick Loop
- Monotonic clock drives the loop — agent latency is irrelevant
- Each tick: send observations → wait until deadline → sample actions → advance game
- Deadline = 80% of tick period (configurable)
- Missed deadline → fallback action (default: repeat last action)

### Duplicate Handling
- **First valid action per tick wins** — strict competitive interpretation
- Later submissions for the same tick are protocol violations
- Client has a courtesy double-send guard, but server is the trust boundary

### Abuse Protection
- Rate limit: max 5 messages per player per tick period
- Schema validation on every incoming message
- Violation counter with configurable threshold (default: 10)
- Automatic forfeit when threshold exceeded
- All enforcement is server-side — agents are untrusted

### Resource Isolation
- Separate containers for engine and each agent
- CPU/memory limits in docker-compose
- Engine has reserved CPU so it's never starved
- Engine has zero ML dependencies
- Agent inference is never called from engine process

## How to Replace the Stub Game with a Real TRON Engine

1. Implement the `GameAdapter` interface in `shared/game_adapter.py`:
   ```python
   class TronGame(GameAdapter):
       def reset(self) -> dict: ...
       def build_observation(self, player_id: str) -> dict: ...
       def apply_actions(self, actions: dict[str, dict]) -> None: ...
       def is_terminal(self) -> bool: ...
       def result(self) -> dict: ...
       def get_fallback_action(self, player_id: str) -> dict: ...
       def get_player_ids(self) -> list[str]: ...
   ```

2. In `engine/server.py`, replace `StubGame()` with `TronGame()`:
   ```python
   game = TronGame(grid_size=20)
   ```

3. Update agent `decide()` methods to return TRON-compatible actions (e.g., `{"direction": "up"}`).

4. That's it. The engine, protocol, tick loop, and all safety mechanisms stay the same.

## What Would Change for Kubernetes Deployment

1. **Sockets → gRPC or TCP:** Replace Unix domain sockets with TCP (change `start_unix_server` → `start_server`). The protocol framing stays identical.

2. **Containers → Pods:** Each player becomes a Pod with resource requests/limits. Engine gets a dedicated node or guaranteed QoS class.

3. **Orchestration:** A K8s Job or Operator replaces the supervisor. It creates engine + agent pods, monitors health, and collects results.

4. **Networking:** Use a NetworkPolicy to ensure agents can only talk to the engine (not each other, not the internet).

5. **Secrets:** Player credentials / signing keys distributed via K8s Secrets.

6. **Multi-match:** A scheduler creates multiple engine pods for concurrent matches. Results aggregate to a tournament controller.

The core engine code, protocol, and game adapter interface require **zero changes** — only the transport layer and orchestration wrapper change.
