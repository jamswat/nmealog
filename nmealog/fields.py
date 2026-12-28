"""Names for NMEA fields beyond the core pynmea2 message classes.

Use the receiver definitions only. Keep the actual wire strings, including
leading zeros, and never trust a repeat count to allocate memory.
"""

from pynmeagps import NMEA_PAYLOADS_GET, NMEA_PAYLOADS_GET_PROP

# Common legacy sentences and field names used in diagnostics.
EXTRA = {
    "THS": ("heading", "mode_indicator"),
    "ALR": ("timestamp", "alarm_id", "condition", "acknowledged", "description"),
    "HBT": ("interval", "status", "sequence"),
    "DBK": ("depth_feet", "unit_feet", "depth_meters", "unit_meters", "depth_fathoms", "unit_fathoms"),
    "MTA": ("temperature", "units"),
    "MMB": ("pressure_inhg", "inches", "pressure_bar", "bars"),
    "DBS": ("depth_feet", "unit_feet", "depth_meters", "unit_meters", "depth_fathoms", "unit_fathoms"),
    "VDM": ("fragments", "fragment", "sequence", "channel", "payload", "fill_bits"),
    "VDO": ("fragments", "fragment", "sequence", "channel", "payload", "fill_bits"),
}


def _expand(layout, values):
    """Expand a flat message with optional groups into positional field names."""
    names = []
    for key, definition in layout.items():
        if len(names) >= len(values):
            break
        if not isinstance(definition, tuple):
            names.append(key)
            continue
        count, group = definition
        # The number of groups cannot exceed the remaining fields.
        bound = len(values) - len(names)
        if count == "None":
            count = bound
        elif isinstance(count, str):
            if count not in names:
                break
            raw = values[names.index(count)]
            if not raw.isascii() or not raw.isdecimal() or len(raw) > 6:
                break
            count = int(raw)
        for index in range(1, min(bound, count) + 1):
            if len(names) >= len(values):
                break
            names.extend(f"{field}_{index}" for field in group)
    return names


def field_names(talker, sentence, values):
    if talker == "P":
        # Some receivers put the message ID after the first comma, e.g. PUBX,00.
        subtype = sentence + values[0] if values else sentence
        layout = NMEA_PAYLOADS_GET_PROP.get(subtype) or NMEA_PAYLOADS_GET_PROP.get(sentence)
    else:
        if sentence in EXTRA:
            return EXTRA[sentence]
        # FOO is a test definition in the library.
        layout = NMEA_PAYLOADS_GET.get(sentence) if sentence != "FOO" else None
    return _expand(layout, values) if layout else ()


def typed_names(msg):
    """Keep established field names and label repeating/extended fields."""
    sentence = msg.sentence_type
    if sentence == "DBS":
        return EXTRA[sentence]
    names = [f[1] for f in type(msg).fields]
    size = len(msg.data)
    if sentence == "XDR":
        return [f"{names[i % 4]}_{i // 4 + 1}" for i in range(size)]
    if sentence in ("RTE", "R00"):
        names.extend(f"waypoint_{i + 1}" for i in range(size - len(names)))
    elif sentence == "GSV" and size >= 4 and (size - 3) % 4 == 1:
        names = names[: size - 1] + ["signal_id"]
    elif sentence == "GSA":
        names.append("system_id")
    elif sentence == "GNS":
        names.append("nav_status")
    elif sentence == "VLW":
        names.extend(("ground_distance", "ground_units", "ground_trip", "ground_trip_units"))
    elif size > len(names):
        extra = field_names(msg.talker, sentence, msg.data)
        names.extend(extra[len(names) :])
    return names
