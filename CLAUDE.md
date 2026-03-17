Build a minimal but production-shaped POC for a single-machine, multi-container PvP game runtime suitable for adversarial agent competition.

Context:
- This is for a Bittensor/Apex-style competition setting.
- I already have the game engine logic separately. Do NOT implement the actual game.
- I want all glue/infrastructure needed to run:
  1) one authoritative game engine container
  2) two player/agent containers
  3) optional lightweight supervisor/orchestrator logic
- All three run on the same physical machine.
- The design must be generic so I can drop in any tick-based simultaneous-action game later, especially TRON-like games.
- The POC should demonstrate the correct architecture, not just toy scripts.

Core architectural requirements:
1. The game engine is authoritative and must never block on agent inference.
2. The game clock must be independent of agent latency.
3. Both player agents are adversarial/untrusted workloads.
4. The engine, player A, and player B must be isolated as separate containers/processes.
5. The communication model must support same-machine low-latency operation.
6. The design must be robust to:
   - slow inference
   - duplicate submissions in one tick
   - flooding / DDOS-like behavior from a player
   - malformed messages
   - missed deadlines
7. Resource hoarding must be impossible at the architecture level as much as possible.
8. The game-specific logic must be pluggable behind a clean interface.

What I want you to produce:
- A complete POC repo layout
- Runnable code
- Dockerfiles / docker-compose or an equivalent local multi-container runner
- Clear interfaces for:
  - game adapter / engine bridge
  - agent runner
  - IPC transport
  - protocol definitions
  - supervisor / launcher
- Minimal demo agent implementations
- A fake/simple stub game adapter to prove the architecture works without implementing the real game
- Logging and metrics sufficient to demo timing, deadline handling, duplicate handling, and forfeit logic

Preferred tech choices:
- Use Python unless there is a very strong reason not to.
- Keep the implementation elegant, small, and readable.
- Avoid overengineering, but do not leave out critical architectural pieces.
- Use local-only communication: prefer Unix domain sockets; localhost TCP is acceptable if much simpler.
- Do NOT use HTTP polling.
- Do NOT use SSE.
- Do NOT use blocking request/response in the hot tick loop.

System design to implement:
A. Authoritative engine runtime
- Fixed tick loop driven by monotonic clock.
- Each tick:
  1) produce observations for both players
  2) send observations asynchronously
  3) accept actions until a per-tick deadline
  4) at deadline, sample the latest valid action state for each player
  5) advance the simulation
- If no valid action is received in time, apply fallback action.
- Engine should continue regardless of whether one or both players respond.

B. Agent protocol
- Persistent full-duplex connection per agent.
- Server pushes observations/events.
- Client sends actions asynchronously.
- Actions must include player ID and tick ID or equivalent sequencing metadata.
- Keep the protocol generic enough for any simultaneous-action tick-based game.

C. Duplicate submission handling
Implement and clearly document one deterministic server-side policy.
Choose one of these and justify it in code comments:
- first valid action for tick wins, later submissions ignored
OR
- latest valid action before deadline wins
For this POC, I prefer the stricter competitive interpretation:
- first valid action per tick wins
- additional actions for the same tick are protocol violations and should be counted
Client should also contain a courtesy safeguard to avoid accidental double-send, but the server is the true enforcement boundary.

D. DDOS / spam / abuse handling
Implement server-side protections:
- bounded message size
- schema validation
- bounded receive queue or no unbounded queue at all
- simple rate limiting per player
- violation counter
- automatic forfeit when protocol abuse crosses threshold
Examples of abuse:
- too many messages in short time
- repeated extra actions for same tick
- malformed messages
- oversized messages
On abuse:
- drop/ignore bad messages cheaply
- count violations
- forfeit if threshold exceeded
The POC should visibly demonstrate this.

E. Resource-hoarding resistance
I know true isolation is partly a deployment concern, but include the correct structure:
- separate containers for engine, player A, player B
- CPU/memory limits in compose or equivalent
- document how the engine could be pinned/reserved independently
- keep the engine free of ML dependencies
- never call agent inference inline from engine
- no shared runtime between engine and agents
The code should make it obvious that a slow/large model only harms its own agent outcome, never game FPS.

F. Game adapter abstraction
I already have the real game engine. Create an elegant interface like:
- reset()
- build_observation(player_id)
- apply_actions(actions_by_player)
- is_terminal()
- result()
Or something similarly clean.
Provide a trivial demo/stub implementation just for proving the runtime.
The abstraction should make it easy to swap in a real TRON engine later.

G. Fallback behavior
Implement configurable fallback action behavior when a player misses deadline:
- default should be “repeat last action”
- make it configurable in case future games want noop or another policy

H. Supervisor / demo tooling
Provide a minimal launcher that can:
- start a match
- launch both agent containers
- print per-tick timing
- print accepted actions
- print deadline misses
- print protocol violations
- declare forfeit or match result
Include at least three demo agents:
1. normal well-behaved agent
2. slow agent that misses deadlines
3. spammy/malicious agent that floods multiple submissions and gets forfeited

I. Minimal observability
Add logs and lightweight metrics for:
- tick number
- tick duration
- deadline timestamp
- action receipt timestamp
- accepted/rejected actions
- missed deadlines
- protocol violations
- forfeit reason
- final result

J. Deliverables
Please produce:
1. directory structure
2. all source files
3. docker-compose.yml (or equivalent)
4. brief README with run instructions
5. explanation of design choices
6. note on how to wire in a real game engine later

Constraints:
- Do not implement the actual TRON game.
- Do not introduce distributed infra complexity.
- Do not use Kubernetes in the POC.
- Do not add external dependencies unless they materially help.
- Keep the protocol and interfaces elegant and generic.
- Focus on correctness of architecture over feature breadth.

Important behavior rules:
- The engine must never wait past deadline for either player.
- A player cannot lower tick rate for everyone by running a huge model.
- The server must be authoritative.
- Client-side safeguards are nice, but all trust must be server-side.
- If a client effectively DDOSes the server or spams duplicate actions, the server should cheaply defend itself and then forfeit that player.
- Multi-submission within a tick must be handled deterministically and robustly.

Implementation preference:
- Show a concrete, runnable POC with the smallest amount of code that still demonstrates all of the above.
- Favor clarity and architecture quality.
- Include comments where the competition/security logic matters.
- If there are tradeoffs, choose the option best aligned with adversarial PvP competition integrity.

At the end, also include:
- a short section titled “How to replace the stub game with a real TRON engine”
- a short section titled “What would change for Kubernetes deployment later”