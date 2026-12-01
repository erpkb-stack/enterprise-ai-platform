import hashlib
import hmac
import time


def verify_signature(secret: str, timestamp: str, body: bytes, signature: str, tolerance_s: int = 300) -> bool:
    """Check X-EIAOP-Signature. Rejects stale timestamps, so a captured delivery cannot be replayed later."""
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > tolerance_s:
        return False
    want = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"v1={want}", signature)
