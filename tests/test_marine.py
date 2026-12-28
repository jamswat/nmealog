import math

import pytest

from nmealog import signalk
from nmealog.nmea import parse_line
from nmealog.simulator import sentence


def rows(body, stamp=100):
    parsed = parse_line(sentence(body))
    return [
        {"device_id": 1, "sentence": parsed.sentence, "field": k, "value": v, "received_at": stamp}
        for k, v in parsed.fields.items()
    ]


def readings(latest):
    return {
        path: node["value"]
        for path, node in signalk.leaves(signalk.build_vessel(1, "dev", latest, None, now=100))
    }


@pytest.mark.parametrize(
    ("body", "path", "expected"),
    [
        ("IIVHW,123,T,120,M,6,N,11.1,K", "speedThroughWater", 6 * 1852 / 3600),
        ("IIVWR,45,L,9,N,4.6,M,16.7,K", "environment.wind.angleApparent", -math.pi / 4),
        ("IIVWR,45,L,9,N,4.6,M,16.7,K", "environment.wind.speedApparent", 4.6),
        ("IIVWT,45,R,9,N,4.6,M,16.7,K", "environment.wind.speedTrue", 4.6),
        ("WIMWD,123,T,120,M,9,N,4.6,M", "environment.wind.directionTrue", math.radians(123)),
        ("IIDBS,32.8,f,10,M,5.5,F", "environment.depth.belowSurface", 10),
        ("IIDBK,32.8,f,10,M,5.5,F", "environment.depth.belowKeel", 10),
        ("IIDPT,12.0,-2.0,50", "environment.depth.belowKeel", 10),
        ("IIVBW,1,2,A,3,4,V", "speedThroughWaterTransverse", 2 * 1852 / 3600),
        ("IIVLW,12.4,N,3.8,N", "trip.log", 3.8 * 1852),
        ("IIRSA,10,A,,V", "steering.rudderAngle", math.radians(10)),
        ("IIMTA,21,C", "environment.outside.temperature", 294.15),
        ("IIMTW,15,C", "environment.water.temperature", 288.15),
        ("IIMMB,29.9,I,1.013,B", "environment.outside.pressure", 101300),
        ("IIXDR,C,15,C,WATER,P,1.015,B,BARO", "environment.outside.pressure", 101500),
        ("GPRMA,A,3722.5581,N,12202.2199,W,,,3.4,40,2,W", "magneticVariation", math.radians(-2)),
        ("GPVTG,78,T,75,M,,N,36,K,A", "speedOverGround", 10),
    ],
)
def test_reading(body, path, expected):
    assert readings(rows(body))[path] == pytest.approx(expected)


def test_time_and_position():
    assert readings(rows("GPZDA,123456.00,10,02,2026,00,00"))["datetime"] == "2026-02-10T12:34:56.000Z"
    assert parse_line(sentence("GPRMA,A,3722.5581,N,12202.2199,W,,,3.4,40,2,W")).position.longitude < 0


def test_invalid_or_unrelated_fields():
    for body in (
        "IIRSA,10,V,,V",
        "IIXDR,C,85,C,ENGINE",
        "IIMTA,90,F",
        "IIMWV,30,R,10,N,V",
        "IIVBW,1,2,V,3,4,V",
    ):
        assert not readings(rows(body))
    assert not readings(rows("IIMTA,,C", 99) + rows("IIMTA,30,"))


@pytest.mark.parametrize(
    ("body", "field", "value"),
    [
        ("GPALR,123456,001,A,V,Foo", "alarm_id", "001"),
        ("GPHBT,10,A,1", "sequence", "1"),
        ("GPRTE,1,1,c,R,A,B", "waypoint_2", "B"),
        ("PUBX,00,123456", "time", "123456"),
        ("AIVDM,1,1,,B,abc,2", "payload", "abc"),
        ("GPGSV,1,1,1,10,30,123,45,7", "signal_id", "7"),
    ],
)
def test_fields(body, field, value):
    assert parse_line(sentence(body)).fields[field] == value


def test_alternating_wind_and_engines(tmp_path):
    from nmealog import settings
    from nmealog.collector import DeviceSpec, DeviceWorker, Shared

    worker = DeviceWorker(
        DeviceSpec(1, "instruments", "localhost", 4001), tmp_path / "test.db", Shared(settings.defaults())
    )
    for body in ("IIMWV,30,R,10,M,A", "IIMWV,60,T,12,M,A", "IIRPM,E,1,1800,,A", "IIRPM,E,2,2400,,A"):
        worker._handle_line(sentence(body).encode())
    latest = [
        {
            "device_id": 1,
            "sentence": code,
            "field": field,
            "value": value,
            "received_at": 80 if field.startswith("R:") else 100,
        }
        for (code, field), (value, _) in worker.pending_latest.items()
    ]
    live = readings(latest)
    assert live["environment.wind.speedApparent"] == 10
    assert live["environment.wind.speedTrue"] == 12
    assert live["propulsion.engine1.revolutions"] == 30
    assert live["propulsion.engine2.revolutions"] == 40
    later = dict(signalk.leaves(signalk.build_vessel(1, "dev", latest, None, now=115)))
    assert "environment.wind.speedApparent" not in later
    assert "environment.wind.speedTrue" in later


def test_sentence_catalogue_preserves_every_populated_column():
    import pynmea2
    from pynmeagps import NMEA_PAYLOADS_GET

    from nmealog.fields import EXTRA

    codes = set(pynmea2.TalkerSentence.sentence_types) | set(EXTRA) | set(NMEA_PAYLOADS_GET)
    codes.discard("FOO")
    for code in codes:
        # Exercise name assignment and repeated fields, not semantic validity.
        parsed = parse_line(sentence("GP" + code + ",1" * 30))
        assert parsed.sentence == code
        assert len(parsed.fields) == 30, code
        assert any(not key.startswith("field_") for key in parsed.fields), code
