"""Compound NMEA readings. Only combine fields from one observation."""

import math

from .nmea import as_float

KNOT = 1852 / 3600
WIND_PATHS = {"R": ("angleApparent", "speedApparent"), "T": ("angleTrueWater", "speedTrue")}
WIND_UNITS = {"N": KNOT, "M": 1.0, "K": 1 / 3.6, "S": 0.44704}


def channel(sentence, f):
    """Bound the number of channels stored per sentence, regardless of input."""
    if sentence == "MWV":
        ref = f.get("reference", "").upper()
        if ref in WIND_PATHS:
            return ref + ":"
    if sentence == "RPM" and f.get("source") == "E":
        number = f.get("engine_no", "")
        if number.isascii() and number.isdecimal() and len(number) <= 2:
            return str(int(number)) + ":"
    return ""


def _bearing(value):
    return math.radians(value) if value is not None and 0 <= value <= 360 else None


def _wind(f, sentence):
    if sentence == "MWV":
        paths = WIND_PATHS.get(f.get("reference", "").upper())
        if not paths:
            return
        angle = as_float(f.get("wind_angle"))
        if _bearing(angle) is not None:
            yield paths[0], math.radians((angle + 180) % 360 - 180)
        speed = as_float(f.get("wind_speed"))
        factor = WIND_UNITS.get(f.get("wind_speed_units", "").upper())
        if speed is not None and speed >= 0 and factor:
            yield paths[1], speed * factor
        return
    if sentence == "MWD":
        for tag, path, marker in (("true", "directionTrue", "T"), ("magnetic", "directionMagnetic", "M")):
            if f.get(tag) == marker:
                yield path, _bearing(as_float(f.get("direction_" + tag)))
        speed_path = "speedTrue"
    else:
        apparent = sentence == "VWR"
        angle_path, speed_path = WIND_PATHS["R" if apparent else "T"]
        angle = as_float(f.get("deg_r" if apparent else "wind_angle_vessel"))
        side = f.get("l_r" if apparent else "direction")
        if side in ("L", "R") and angle is not None and 0 <= angle <= 180:
            yield angle_path, math.radians(-angle if side == "L" else angle)
    for quantity, unit, marker in (("meters", "meters", "M"), ("knots", "knots", "N"), ("km", "km", "K")):
        if sentence == "VWR":
            quantity = {"meters": "ms", "knots": "kn", "km": "km"}[quantity]
            unit = "unit_" + ("ms" if unit == "meters" else unit)
        value = as_float(f.get("wind_speed_" + quantity))
        if value is not None and value >= 0 and f.get(unit) == marker:
            yield speed_path, value * WIND_UNITS[marker]
            break


def _transducers(f):
    for key, kind in f.items():
        if not key.startswith("type_"):
            continue
        suffix = key[4:]
        value = as_float(f.get("value" + suffix))
        if value is None:
            continue
        unit = f.get("units" + suffix)
        name = f.get("id" + suffix, "").upper().replace(" ", "").replace("_", "")
        # A temperature or pressure without an identified sensor could be an engine reading.
        if (kind, unit) == ("C", "C") and value >= -273.15:
            if name in ("AIR", "AIRTEMP", "OUTSIDE", "OUTSIDETEMP"):
                yield "environment.outside.temperature", value + 273.15, "K", "Outside Temperature"
            if name in ("WATER", "WATERTEMP", "SEA", "SEATEMP"):
                yield "environment.water.temperature", value + 273.15, "K", "Water Temperature"
        if (
            kind == "P"
            and unit in ("B", "P")
            and name in ("BARO", "BAROMETER", "BAROMETRIC", "AIRPRESSURE")
            and value > 0
        ):
            yield (
                "environment.outside.pressure",
                value * (100000 if unit == "B" else 1),
                "Pa",
                "Outside Pressure",
            )
        if (
            (kind, unit) == ("H", "P")
            and name in ("HUMIDITY", "RELHUMIDITY", "OUTSIDE")
            and 0 <= value <= 100
        ):
            yield "environment.outside.relativeHumidity", value / 100, "ratio", "Outside Relative Humidity"


def readings(sentence, f):
    """Yield path, SI value, unit, description. The caller drops missing or non-finite results."""

    def num(key):
        return as_float(f.get(key))

    if sentence in ("RMC", "ZDA"):
        yield "datetime", f.get("utc_datetime"), "", "GNSS Time (UTC)"
    if sentence in ("GGA", "GNS"):
        for key, path, unit, label in [
            ("age_gps_data", "differentialAge", "s", "Differential age"),
            (
                "ref_station_id" if sentence == "GGA" else "diferential",
                "differentialReference",
                "",
                "Differential station",
            ),
        ]:
            value = num(key)
            if value is not None and value >= 0:
                yield "gnss." + path, value, unit, label
    if sentence == "RMA":
        yield "courseOverGroundTrue", _bearing(num("crse_over_grnd")), "rad", "Course Over Ground (True)"
        speed = num("spd_over_grnd")
        if speed is not None and speed >= 0:
            yield "speedOverGround", speed * KNOT, "m/s", "Speed Over Ground"
        if f.get("var_dir") in ("E", "W") and num("variation") is not None:
            yield "magneticVariation", math.radians(num("variation")), "rad", "Magnetic Variation"
    if sentence == "VTG":
        if f.get("mag_track_sym") == "M":
            yield (
                "courseOverGroundMagnetic",
                _bearing(num("mag_track")),
                "rad",
                "Course Over Ground (Magnetic)",
            )
        if (
            num("spd_over_grnd_kts") is None
            and f.get("spd_over_grnd_kmph_sym") == "K"
            and num("spd_over_grnd_kmph") is not None
            and num("spd_over_grnd_kmph") >= 0
        ):
            yield "speedOverGround", num("spd_over_grnd_kmph") / 3.6, "m/s", "Speed Over Ground"
    if sentence == "VHW":
        if f.get("true") == "T":
            yield "headingTrue", _bearing(num("heading_true")), "rad", "Heading (True)"
        if f.get("magnetic") == "M":
            yield "headingMagnetic", _bearing(num("heading_magnetic")), "rad", "Heading (Magnetic)"
        for field, unit, marker, factor in [
            ("water_speed_knots", "knots", "N", KNOT),
            ("water_speed_km", "kilometers", "K", 1 / 3.6),
        ]:
            if f.get(unit) == marker and num(field) is not None:
                yield "speedThroughWater", num(field) * factor, "m/s", "Speed Through Water"
                break
    if sentence == "VBW" and f.get("data_validity_water_spd") == "A":
        for field, direction in [("lon_water_spd", "Longitudinal"), ("trans_water_spd", "Transverse")]:
            if num(field) is not None:
                yield "speedThroughWater" + direction, num(field) * KNOT, "m/s", direction + " Water Speed"
    if sentence == "VLW":
        for field, path, label in [
            ("trip_distance", "log", "Total Log"),
            ("trip_distance_reset", "trip.log", "Trip Log"),
        ]:
            value = num(field)
            if f.get(field + "_miles") == "N" and value is not None and value >= 0:
                yield path, value * 1852, "m", label
    if sentence in ("DBT", "DBS", "DBK"):
        ref = {"DBT": "Transducer", "DBS": "Surface", "DBK": "Keel"}[sentence]
        for field, unit, marker, factor in [
            ("depth_meters", "unit_meters", "M", 1),
            ("depth_feet", "unit_feet", "f", 0.3048),
            ("depth_fathoms", "unit_fathoms", "F", 1.8288),
        ]:
            value = num(field)
            if value is not None and value >= 0 and f.get(unit) == marker:
                yield "environment.depth.below" + ref, value * factor, "m", "Depth Below " + ref
                break
    if sentence == "DPT" and num("depth") is not None and num("offset") is not None:
        offset = num("offset")
        if offset and num("depth") >= 0 and num("depth") + offset >= 0:
            ref = "Surface" if offset > 0 else "Keel"
            yield "environment.depth.below" + ref, num("depth") + offset, "m", "Depth Below " + ref
    if sentence in ("MWV", "MWD", "VWR", "VWT"):
        for path, value in _wind(f, sentence):
            label = {
                "angleApparent": "Apparent Wind Angle",
                "angleTrueWater": "True Wind Angle",
                "speedApparent": "Apparent Wind Speed",
                "speedTrue": "True Wind Speed",
                "directionTrue": "Wind Direction (True)",
                "directionMagnetic": "Wind Direction (Magnetic)",
            }[path]
            yield "environment.wind." + path, value, "m/s" if path.startswith("speed") else "rad", label
    if sentence in ("MTA", "MTW") and f.get("units") == "C":
        value = num("temperature")
        if value is not None and value >= -273.15:
            water = sentence == "MTW"
            yield (
                "environment.water.temperature" if water else "environment.outside.temperature",
                value + 273.15,
                "K",
                "Water Temperature" if water else "Outside Temperature",
            )
    if sentence == "MMB":
        for field, unit, marker, factor in [
            ("pressure_bar", "bars", "B", 100000),
            ("pressure_inhg", "inches", "I", 3386.389),
        ]:
            value = num(field)
            if value is not None and value > 0 and f.get(unit) == marker:
                yield "environment.outside.pressure", value * factor, "Pa", "Outside Pressure"
                break
    if sentence == "RPM" and f.get("status") == "A":
        index = channel(sentence, f).rstrip(":")
        if index and num("speed") is not None:
            yield f"propulsion.engine{index}.revolutions", num("speed") / 60, "Hz", f"Engine {index} speed"
    if sentence == "RSA":
        for side in ("starboard", "port"):
            angle = num("rsa_" + side)
            if f.get("rsa_" + side + "_status") == "A" and angle is not None and abs(angle) <= 180:
                yield "steering.rudderAngle", math.radians(angle), "rad", "Rudder Angle"
                break
    if sentence == "XDR":
        yield from _transducers(f)
