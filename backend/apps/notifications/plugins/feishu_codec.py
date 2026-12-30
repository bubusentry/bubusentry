"""
Feishu / Lark Long-Connection Protobuf `pbbp2.Frame` Wire Codec (Zero Extra Deps).

Extracted from `feishu_ws.py` so the binary wire framing stays cleanly separated from
WebSocket lifecycle management and business event handling.

Matches official `lark-oapi` `pbbp2.proto`:
  Header: 1=key(string), 2=value(string)
  Frame:  1=SeqID(uint64), 2=LogID(uint64), 3=service(int32), 4=method(int32: 0=CONTROL, 1=DATA),
          5=headers(repeated Header), 6=payload_encoding(string), 7=payload_type(string),
          8=payload(bytes), 9=LogIDNew(string)
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any

PBBP2_METHOD_CONTROL = 0
PBBP2_METHOD_DATA = 1


@dataclass
class Pbbp2Frame:
    seq_id: int = 0
    log_id: int = 0
    service: int = 0
    method: int = 0
    headers: list[tuple[str, str]] = field(default_factory=list)
    payload_encoding: str = ""
    payload_type: str = ""
    payload: bytes = b""
    log_id_new: str = ""

    def get_header(self, key: str, default: str = "") -> str:
        for k, v in self.headers:
            if k == key:
                return v
        return default


def _pb_encode_varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        to_write = value & 0x7F
        value >>= 7
        if value:
            out.append(to_write | 0x80)
        else:
            out.append(to_write)
            break
    return bytes(out)


def _pb_decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 64:
            raise ValueError("Invalid protobuf varint")
    raise ValueError("Truncated protobuf varint")


def _pb_encode_bytes(field_num: int, data: bytes) -> bytes:
    tag = _pb_encode_varint((field_num << 3) | 2)
    return tag + _pb_encode_varint(len(data)) + data


def _pb_encode_uint(field_num: int, value: int) -> bytes:
    tag = _pb_encode_varint((field_num << 3) | 0)
    return tag + _pb_encode_varint(value)


def _pb_decode_header(buf: bytes) -> tuple[str, str]:
    pos = 0
    n = len(buf)
    k = ""
    v = ""
    while pos < n:
        tag, pos = _pb_decode_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 2:
            length, pos = _pb_decode_varint(buf, pos)
            raw = buf[pos : pos + length]
            pos += length
            if field_num == 1:
                k = raw.decode("utf-8", errors="replace")
            elif field_num == 2:
                v = raw.decode("utf-8", errors="replace")
        elif wire_type == 0:
            _, pos = _pb_decode_varint(buf, pos)
        elif wire_type == 1:
            pos += 8
        elif wire_type == 5:
            pos += 4
        else:
            break
    return k, v


def decode_pbbp2_frame(buf: bytes) -> Pbbp2Frame:
    frame = Pbbp2Frame()
    pos = 0
    n = len(buf)
    while pos < n:
        tag, pos = _pb_decode_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = _pb_decode_varint(buf, pos)
            if field_num == 1:
                frame.seq_id = val
            elif field_num == 2:
                frame.log_id = val
            elif field_num == 3:
                frame.service = val if val < (1 << 31) else val - (1 << 64)
            elif field_num == 4:
                frame.method = val if val < (1 << 31) else val - (1 << 64)
        elif wire_type == 2:
            length, pos = _pb_decode_varint(buf, pos)
            raw = buf[pos : pos + length]
            pos += length
            if field_num == 5:
                frame.headers.append(_pb_decode_header(raw))
            elif field_num == 6:
                frame.payload_encoding = raw.decode("utf-8", errors="replace")
            elif field_num == 7:
                frame.payload_type = raw.decode("utf-8", errors="replace")
            elif field_num == 8:
                frame.payload = raw
            elif field_num == 9:
                frame.log_id_new = raw.decode("utf-8", errors="replace")
        elif wire_type == 1:
            pos += 8
        elif wire_type == 5:
            pos += 4
        else:
            break
    return frame


def encode_pbbp2_frame(frame: Pbbp2Frame) -> bytes:
    parts: list[bytes] = []
    if frame.seq_id:
        parts.append(_pb_encode_uint(1, frame.seq_id))
    if frame.log_id:
        parts.append(_pb_encode_uint(2, frame.log_id))
    if frame.service:
        parts.append(_pb_encode_uint(3, frame.service))
    if frame.method:
        parts.append(_pb_encode_uint(4, frame.method))
    for k, v in frame.headers:
        hb = b""
        if k:
            hb += _pb_encode_bytes(1, k.encode("utf-8"))
        if v:
            hb += _pb_encode_bytes(2, v.encode("utf-8"))
        parts.append(_pb_encode_bytes(5, hb))
    if frame.payload_encoding:
        parts.append(_pb_encode_bytes(6, frame.payload_encoding.encode("utf-8")))
    if frame.payload_type:
        parts.append(_pb_encode_bytes(7, frame.payload_type.encode("utf-8")))
    if frame.payload:
        parts.append(_pb_encode_bytes(8, frame.payload))
    if frame.log_id_new:
        parts.append(_pb_encode_bytes(9, frame.log_id_new.encode("utf-8")))
    return b"".join(parts)


def build_feishu_ws_ack_frame(
    req_frame: Pbbp2Frame,
    *,
    status_code: int = 200,
    data_payload: dict[str, Any] | None = None,
    biz_rt_ms: int = 0,
) -> bytes:
    """Build official Feishu WS DATA ACK frame carrying JSON `Response` envelope."""
    resp_obj: dict[str, Any] = {"code": status_code}
    if data_payload is not None:
        raw_json = json.dumps(data_payload, ensure_ascii=False).encode("utf-8")
        resp_obj["data"] = base64.b64encode(raw_json).decode("ascii")
    headers = list(req_frame.headers)
    headers.append(("biz_rt", str(max(0, int(biz_rt_ms)))))
    ack = Pbbp2Frame(
        seq_id=req_frame.seq_id,
        log_id=req_frame.log_id,
        service=req_frame.service,
        method=req_frame.method,
        headers=headers,
        payload_encoding=req_frame.payload_encoding,
        payload_type=req_frame.payload_type,
        payload=json.dumps(resp_obj, ensure_ascii=False).encode("utf-8"),
        log_id_new=req_frame.log_id_new,
    )
    return encode_pbbp2_frame(ack)
