"""Official WeCom (Enterprise WeChat) callback signature verification & AES-256-CBC crypto."""
import base64
import hashlib
import hmac
import os
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


def compute_wecom_signature(token: str, timestamp: str, nonce: str, encrypted: str) -> str:
    items = sorted([str(token), str(timestamp), str(nonce), str(encrypted)])
    return hashlib.sha1("".join(items).encode("utf-8")).hexdigest()


def verify_wecom_signature(
    token: str, timestamp: str, nonce: str, encrypted: str, msg_signature: str
) -> bool:
    if not all([token, timestamp, nonce, encrypted, msg_signature]):
        return False
    expected = compute_wecom_signature(token, timestamp, nonce, encrypted)
    return hmac.compare_digest(expected, msg_signature.strip())


def _decode_aes_key(encoding_aes_key: str) -> bytes:
    raw = encoding_aes_key.strip()
    if not raw.endswith("="):
        raw += "="
    key = base64.b64decode(raw)
    if len(key) != 32:
        raise ValueError("Invalid WeCom EncodingAESKey length (expected 32 bytes).")
    return key


def _pkcs7_pad(data: bytes, block_size: int = 32) -> bytes:
    pad_len = block_size - (len(data) % block_size)
    if pad_len == 0:
        pad_len = block_size
    return data + bytes([pad_len] * pad_len)


def _pkcs7_unpad(data: bytes, block_size: int = 32) -> bytes:
    if not data:
        raise ValueError("Empty decrypted payload.")
    pad_len = data[-1]
    if pad_len < 1 or pad_len > block_size:
        raise ValueError("Invalid PKCS7 padding.")
    return data[:-pad_len]


def encrypt_wecom_message(encoding_aes_key: str, corp_id: str, plaintext: str) -> str:
    """Encrypt plaintext string using WeCom AES-256-CBC format (useful for replies & tests)."""
    aes_key = _decode_aes_key(encoding_aes_key)
    msg_bytes = plaintext.encode("utf-8")
    corp_bytes = corp_id.encode("utf-8")
    packed = os.urandom(16) + struct.pack("!I", len(msg_bytes)) + msg_bytes + corp_bytes
    padded = _pkcs7_pad(packed, block_size=32)

    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(aes_key[:16]))
    encryptor = cipher.encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(ciphertext).decode("utf-8")


def decrypt_wecom_message(encoding_aes_key: str, corp_id: str, encrypted_b64: str) -> str:
    """Decrypt WeCom AES-256-CBC message and validate trailing corp_id."""
    aes_key = _decode_aes_key(encoding_aes_key)
    ciphertext = base64.b64decode(encrypted_b64)
    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(aes_key[:16]))
    decryptor = cipher.decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    content = _pkcs7_unpad(padded, block_size=32)

    if len(content) < 20:
        raise ValueError("Decrypted payload too short.")
    msg_len = struct.unpack("!I", content[16:20])[0]
    msg_bytes = content[20 : 20 + msg_len]
    received_corp_id = content[20 + msg_len :].decode("utf-8")
    if corp_id and received_corp_id != corp_id:
        raise ValueError("WeCom CorpID mismatch.")
    return msg_bytes.decode("utf-8")
