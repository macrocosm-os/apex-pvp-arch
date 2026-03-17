"""
PvP Protocol: message framing, types, and validation.

Transport: Unix domain sockets with length-prefixed JSON frames.
Framing: 4-byte big-endian uint32 length prefix + UTF-8 JSON payload.

All trust is server-side. Client safeguards are courtesy only.
"""

import json
import struct
import asyncio
from enum import Enum
from typing import Any, Optional

# --- Constants ---

MAX_MESSAGE_SIZE = 64 * 1024  # 64 KB hard cap per message
HEADER_SIZE = 4               # uint32 big-endian length prefix


class MsgType(str, Enum):
    """All message types in the protocol."""
    # Server -> Client
    MATCH_START = "match_start"
    OBSERVATION = "observation"
    MATCH_END = "match_end"
    FORFEIT = "forfeit"
    ERROR = "error"
    # Client -> Server
    HELLO = "hello"
    ACTION = "action"


# --- Required fields per message type (for validation) ---

REQUIRED_FIELDS: dict[str, list[str]] = {
    MsgType.HELLO: ["type", "player_id"],
    MsgType.ACTION: ["type", "tick", "player_id", "data"],
    MsgType.OBSERVATION: ["type", "tick", "deadline_ts", "state", "player_id"],
    MsgType.MATCH_START: ["type", "player_id", "config"],
    MsgType.MATCH_END: ["type", "result"],
    MsgType.FORFEIT: ["type", "reason"],
    MsgType.ERROR: ["type", "message"],
}


# --- Framing ---

def encode_message(msg: dict) -> bytes:
    """Encode a message dict into a length-prefixed JSON frame."""
    payload = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    return struct.pack("!I", len(payload)) + payload


async def read_message(reader: asyncio.StreamReader) -> Optional[dict]:
    """
    Read one length-prefixed JSON message from an asyncio StreamReader.
    Returns None on EOF. Raises ValueError on oversized or malformed messages.
    """
    header = await reader.readexactly(HEADER_SIZE)
    (length,) = struct.unpack("!I", header)

    if length > MAX_MESSAGE_SIZE:
        raise ValueError(f"Message size {length} exceeds limit {MAX_MESSAGE_SIZE}")

    payload = await reader.readexactly(length)
    return json.loads(payload.decode("utf-8"))


async def write_message(writer: asyncio.StreamWriter, msg: dict) -> None:
    """Write one length-prefixed JSON message to an asyncio StreamWriter."""
    writer.write(encode_message(msg))
    await writer.drain()


# --- Validation ---

def validate_message(msg: Any, expected_type: Optional[MsgType] = None) -> tuple[bool, str]:
    """
    Validate a decoded message dict.
    Returns (is_valid, error_reason).
    """
    if not isinstance(msg, dict):
        return False, "message is not a dict"

    msg_type = msg.get("type")
    if msg_type is None:
        return False, "missing 'type' field"

    if expected_type and msg_type != expected_type.value:
        return False, f"expected type '{expected_type.value}', got '{msg_type}'"

    required = REQUIRED_FIELDS.get(msg_type)
    if required is None:
        return False, f"unknown message type '{msg_type}'"

    for field in required:
        if field not in msg:
            return False, f"missing required field '{field}'"

    # Type-specific checks
    if msg_type == MsgType.ACTION:
        if not isinstance(msg["tick"], int) or msg["tick"] < 0:
            return False, "tick must be a non-negative integer"
        if not isinstance(msg["data"], dict):
            return False, "action data must be a dict"

    return True, ""


# --- Message builders (convenience) ---

def make_observation(tick: int, deadline_ts: float, state: dict, player_id: str) -> dict:
    return {
        "type": MsgType.OBSERVATION,
        "tick": tick,
        "deadline_ts": deadline_ts,
        "state": state,
        "player_id": player_id,
    }


def make_match_start(player_id: str, config: dict) -> dict:
    return {"type": MsgType.MATCH_START, "player_id": player_id, "config": config}


def make_match_end(result: dict) -> dict:
    return {"type": MsgType.MATCH_END, "result": result}


def make_forfeit(reason: str) -> dict:
    return {"type": MsgType.FORFEIT, "reason": reason}


def make_error(message: str) -> dict:
    return {"type": MsgType.ERROR, "message": message}


def make_hello(player_id: str) -> dict:
    return {"type": MsgType.HELLO, "player_id": player_id}


def make_action(tick: int, player_id: str, data: dict) -> dict:
    return {"type": MsgType.ACTION, "tick": tick, "player_id": player_id, "data": data}
