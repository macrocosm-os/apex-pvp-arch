"""Tests for protocol framing, validation, and message builders."""

import asyncio
import struct
import pytest
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared.protocol import (
    encode_message, read_message, write_message, validate_message,
    MsgType, MAX_MESSAGE_SIZE, HEADER_SIZE,
    make_observation, make_action, make_hello, make_match_start,
    make_match_end, make_forfeit, make_error,
)


# --- Framing ---

class TestFraming:
    def test_encode_roundtrip(self):
        msg = {"type": "hello", "player_id": "p1"}
        data = encode_message(msg)
        # 4-byte header + JSON payload
        length = struct.unpack("!I", data[:4])[0]
        assert len(data) == HEADER_SIZE + length

    @pytest.mark.asyncio
    async def test_read_write_roundtrip(self):
        msg = {"type": "action", "tick": 5, "player_id": "p1", "data": {"move": "left"}}
        reader = asyncio.StreamReader()
        reader.feed_data(encode_message(msg))
        result = await read_message(reader)
        assert result == msg

    @pytest.mark.asyncio
    async def test_read_oversized_message_rejected(self):
        # Craft a header claiming a payload larger than MAX_MESSAGE_SIZE
        fake_header = struct.pack("!I", MAX_MESSAGE_SIZE + 1)
        reader = asyncio.StreamReader()
        reader.feed_data(fake_header + b"\x00" * 100)
        with pytest.raises(ValueError, match="exceeds limit"):
            await read_message(reader)

    @pytest.mark.asyncio
    async def test_read_eof_raises(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b"\x00\x00")  # Incomplete header
        reader.feed_eof()
        with pytest.raises(asyncio.IncompleteReadError):
            await read_message(reader)

    @pytest.mark.asyncio
    async def test_multiple_messages_sequential(self):
        msgs = [
            {"type": "hello", "player_id": "p1"},
            {"type": "action", "tick": 0, "player_id": "p1", "data": {}},
            {"type": "action", "tick": 1, "player_id": "p1", "data": {"move": "right"}},
        ]
        reader = asyncio.StreamReader()
        for m in msgs:
            reader.feed_data(encode_message(m))

        for expected in msgs:
            result = await read_message(reader)
            assert result == expected


# --- Validation ---

class TestValidation:
    def test_valid_hello(self):
        ok, err = validate_message({"type": "hello", "player_id": "p1"})
        assert ok
        assert err == ""

    def test_valid_action(self):
        ok, err = validate_message({"type": "action", "tick": 3, "player_id": "p1", "data": {}})
        assert ok

    def test_missing_type(self):
        ok, err = validate_message({"player_id": "p1"})
        assert not ok
        assert "type" in err

    def test_unknown_type(self):
        ok, err = validate_message({"type": "banana"})
        assert not ok
        assert "unknown" in err

    def test_missing_required_field(self):
        ok, err = validate_message({"type": "action", "tick": 0, "player_id": "p1"})
        assert not ok
        assert "data" in err

    def test_action_negative_tick(self):
        ok, err = validate_message({"type": "action", "tick": -1, "player_id": "p1", "data": {}})
        assert not ok
        assert "tick" in err

    def test_action_non_dict_data(self):
        ok, err = validate_message({"type": "action", "tick": 0, "player_id": "p1", "data": "nope"})
        assert not ok
        assert "data" in err

    def test_not_a_dict(self):
        ok, err = validate_message("garbage")
        assert not ok

    def test_expected_type_mismatch(self):
        ok, err = validate_message({"type": "hello", "player_id": "p1"}, expected_type=MsgType.ACTION)
        assert not ok
        assert "expected" in err


# --- Message builders ---

class TestBuilders:
    def test_make_observation(self):
        msg = make_observation(5, 1234.5, {"pos": 2}, "p1")
        assert msg["type"] == MsgType.OBSERVATION
        assert msg["tick"] == 5
        assert msg["state"] == {"pos": 2}
        ok, _ = validate_message(msg)
        assert ok

    def test_make_action(self):
        msg = make_action(3, "p1", {"move": "left"})
        ok, _ = validate_message(msg)
        assert ok
        assert msg["data"] == {"move": "left"}

    def test_make_hello(self):
        msg = make_hello("player_a")
        ok, _ = validate_message(msg)
        assert ok

    def test_make_match_start(self):
        msg = make_match_start("p1", {"grid": 5})
        ok, _ = validate_message(msg)
        assert ok

    def test_make_match_end(self):
        msg = make_match_end({"winner": "p1"})
        ok, _ = validate_message(msg)
        assert ok

    def test_make_forfeit(self):
        msg = make_forfeit("too many violations")
        ok, _ = validate_message(msg)
        assert ok

    def test_make_error(self):
        msg = make_error("something broke")
        ok, _ = validate_message(msg)
        assert ok
