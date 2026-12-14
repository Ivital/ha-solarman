"""SQLite test adapter for the exact MySQL JSON containment predicate.

Only syntax/function compatibility is supplied. Do not replace, bypass, or
mock the production SQL evidence predicates.
"""
import json


def install_identity_variants(db):
    # Existing fixtures use positional inserts for the original schema.
    # Apply the same additive nullable-column migration after their seed rows.
    db.execute("ALTER TABLE rakurs_decoder_bindings ADD COLUMN identity_variants_json TEXT")

    def json_contains(raw, candidate):
        if raw is None or candidate is None:
            return None
        target, wanted = json.loads(raw), json.loads(candidate)
        # MySQL JSON_CONTAINS: each candidate object key must exist and
        # contain its candidate value; a non-array candidate is contained
        # in an array if it is contained in at least one array element.
        def contains(t, c):
            if isinstance(c, dict):
                if isinstance(t, list):
                    return any(contains(v, c) for v in t)
                return isinstance(t, dict) and all(
                    key in t and contains(t[key], value)
                    for key, value in c.items()
                )
            if isinstance(c, list):
                return isinstance(t, list) and all(
                    any(contains(v, x) for v in t) for x in c
                )
            if isinstance(t, list):
                return any(contains(v, c) for v in t)
            return type(t) is type(c) and t == c
        return int(contains(target, wanted))

    db.create_function("JSON_CONTAINS", 2, json_contains)
