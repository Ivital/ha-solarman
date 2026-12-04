"""Persist changes in designated raw status/bit words, not invented fault codes.

Called only after independently wire-validated archival, in the same
transaction. No unsupported word is converted to zero. An initial observation
is a baseline, not a transition. Register semantics are a separate concern.
"""
MASK_ADDRESSES = frozenset([220,221,552,553,554,555,556,557,558,10058,10059,10060,10061,10096,10097,10098,10099,10134,10135,10136,10137,10172,10173,10174,10175,10210,10211,10212,10213,10248,10249,10250,10251,10286,10287,10288,10289,10324,10325,10326,10327,10362,10363,10364,10365,10400,10401,10402,10403,10438,10439,10440,10441,10476,10477,10478,10479,10514,10515,10516,10517,10552,10553,10554,10555,10590,10591,10592,10593,10628,10629,10630,10631,10666,10667,10668,10669,10704,10705,10706,10707,10742,10743,10744,10745,10780,10781,10782,10783])
STATE_ADDRESS = 500
WATCHED_ADDRESSES = MASK_ADDRESSES | {STATE_ADDRESS}


def changed_bits(old, new):
    if not all(type(x) is int and 0 <= x <= 65535 for x in (old,new)):
        raise ValueError("Expected uint16 values")
    return ([i for i in range(16) if new & (1<<i) and not old & (1<<i)],
            [i for i in range(16) if old & (1<<i) and not new & (1<<i)])


def persist_changes(db, device_id, item, poll_id):
    """Record only changes from real good FC03 words, with UTC and poll provenance."""
    if item["quality"] != "good" or item["source"] != "rakurs_full_scan":
        return 0
    events = 0
    with db.cursor() as cur:
        for frame in item["frames"]:
            if frame["status"] != "ok" or frame["function_code"] != 3:
                continue
            for offset, value in enumerate(frame["words"]):
                address=frame["start_address"]+offset
                if address not in WATCHED_ADDRESSES:
                    continue
                stamp=frame["captured"]
                cur.execute("SELECT raw_uint16,observed_at_utc FROM rakurs_register_state "
                            "WHERE device_id=%s AND register_address=%s FOR UPDATE",
                            (device_id,address))
                previous=cur.fetchone()
                if previous and stamp <= previous["observed_at_utc"]:
                    continue
                if previous and previous["raw_uint16"] != value:
                    old=previous["raw_uint16"]
                    message=f"Регістр {address}: 0x{old:04X} → 0x{value:04X}; poll_id={poll_id}"
                    if address in MASK_ADDRESSES:
                        raised,cleared=changed_bits(old,value)
                        message+=f"; встановлені біти={raised}; скинуті біти={cleared}"
                    cur.execute("INSERT INTO rakurs_device_events "
                                "(device_id,observed_at_utc,severity,event_code,message,source) "
                                "VALUES (%s,%s,'info','REGISTER_STATE_CHANGED',%s,'rakurs_full_scan')",
                                (device_id,stamp,message))
                    events+=1
                cur.execute("INSERT INTO rakurs_register_state "
                            "(device_id,register_address,raw_uint16,observed_at_utc,poll_id) "
                            "VALUES (%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE "
                            "raw_uint16=VALUES(raw_uint16),observed_at_utc=VALUES(observed_at_utc),"
                            "poll_id=VALUES(poll_id)",(device_id,address,value,stamp,poll_id))
    return events
