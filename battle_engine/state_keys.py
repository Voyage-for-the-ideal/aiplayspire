"""Wire contract for exact native battle state keys."""

STATE_KEY_ENCODING = "state_key_encoding"
PACKED_STATE_KEYS = "msgpack-v1"


def has_state_key(message, field, *, nullable=False):
    if field not in message:
        return False
    encoding = message.get(STATE_KEY_ENCODING)
    if STATE_KEY_ENCODING in message and encoding != PACKED_STATE_KEYS:
        return False
    value = message[field]
    if value is None:
        return nullable
    # The native encoder emits canonical Base64. Compare it as an opaque token
    # instead of unpacking keys or rebuilding their structure in the client.
    return isinstance(value, str if encoding == PACKED_STATE_KEYS else list) and bool(value)


def matching_state_keys(expected, field, actual, observed_field, *, nullable=False):
    return (expected.get(STATE_KEY_ENCODING) == actual.get(STATE_KEY_ENCODING)
            and has_state_key(expected, field, nullable=nullable)
            and has_state_key(actual, observed_field, nullable=nullable)
            and expected[field] == actual[observed_field])
