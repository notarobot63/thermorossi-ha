"""Unit tests for parsing.py.

Loaded by file path (not by package import) so these run with plain
stdlib unittest, without requiring Home Assistant to be installed.
"""
from __future__ import annotations

import importlib.util
import pathlib
import unittest

_MODULE_PATH = (
    pathlib.Path(__file__).resolve().parent.parent
    / "custom_components"
    / "thermorossi"
    / "parsing.py"
)
_spec = importlib.util.spec_from_file_location("thermorossi_parsing", _MODULE_PATH)
parsing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(parsing)


class ParseRegistersTests(unittest.TestCase):
    def test_parses_valid_payload(self) -> None:
        payload = {"registers": [[0, 10], [1, 20]]}
        self.assertEqual(parsing.parse_registers(payload), {0: 10, 1: 20})

    def test_rejects_non_dict_payload(self) -> None:
        with self.assertRaises(ValueError):
            parsing.parse_registers(["not", "a", "dict"])

    def test_rejects_missing_registers_key(self) -> None:
        with self.assertRaises(ValueError):
            parsing.parse_registers({"other": []})

    def test_rejects_non_list_registers(self) -> None:
        with self.assertRaises(ValueError):
            parsing.parse_registers({"registers": "not-a-list"})

    def test_rejects_malformed_entry(self) -> None:
        with self.assertRaises(ValueError):
            parsing.parse_registers({"registers": [[0]]})  # missing value

    def test_rejects_dict_shaped_entry(self) -> None:
        with self.assertRaises(ValueError):
            parsing.parse_registers({"registers": [{"id": 0, "value": 10}]})

    def test_rejects_non_numeric_value(self) -> None:
        with self.assertRaises(ValueError):
            parsing.parse_registers({"registers": [[0, "not-a-number"]]})

    def test_rejects_boolean_value(self) -> None:
        with self.assertRaises(ValueError):
            parsing.parse_registers({"registers": [[0, True]]})

    def test_rejects_non_numeric_register_id(self) -> None:
        with self.assertRaises(ValueError):
            parsing.parse_registers({"registers": [["0", 10]]})

    def test_rejects_boolean_register_id(self) -> None:
        with self.assertRaises(ValueError):
            parsing.parse_registers({"registers": [[True, 10]]})


class CheckRegisterLayoutTests(unittest.TestCase):
    def test_accepts_known_layout(self) -> None:
        parsing.check_register_layout({6: 3, 15: 160, 16: 152, 21: 120}, (6, 15, 16))

    def test_rejects_missing_required_register(self) -> None:
        # Shape of a firmware 0.79 reply once parsed: none of the known registers
        with self.assertRaisesRegex(ValueError, r"\[6, 15, 16\]"):
            parsing.check_register_layout({0: 39, 50: 21, 61: 86}, (6, 15, 16))


class ComputeAlarmCodeTests(unittest.TestCase):
    def test_combines_msb_and_lsb(self) -> None:
        self.assertEqual(parsing.compute_alarm_code(msb=0x0001, lsb=0x0002), 0x00010002)

    def test_zero_when_no_alarms(self) -> None:
        self.assertEqual(parsing.compute_alarm_code(0, 0), 0)


class RedactBodyTests(unittest.TestCase):
    def test_hides_names_and_keeps_the_rest(self) -> None:
        body = '{"ssid": "Ma \\"Box\\"", "network":"x","params":[[0,1]],"name":""}'
        self.assertEqual(
            parsing.redact_body(body),
            '{"ssid": "**REDACTED**", "network":"**REDACTED**",'
            '"params":[[0,1]],"name":"**REDACTED**"}',
        )


class HostTests(unittest.TestCase):
    def test_normalize_host(self) -> None:
        self.assertEqual(parsing.normalize_host("  Stove.LAN "), "stove.lan")
        self.assertEqual(parsing.normalize_host("[FD00::1]"), "fd00::1")

    def test_is_valid_host(self) -> None:
        for host in ("192.168.1.100", "fd00::1", "stove", "stove.lan"):
            self.assertTrue(parsing.is_valid_host(host), host)
        for host in ("", "not a host", "http://stove", "stove:80", "-stove"):
            self.assertFalse(parsing.is_valid_host(host), host)

    def test_build_base_url(self) -> None:
        self.assertEqual(parsing.build_base_url("192.168.1.100"), "http://192.168.1.100")
        self.assertEqual(parsing.build_base_url("stove.lan"), "http://stove.lan")
        self.assertEqual(parsing.build_base_url("fd00::1"), "http://[fd00::1]")
        self.assertEqual(parsing.build_base_url("fe80::1%eth0"), "http://[fe80::1%25eth0]")


class DecodeTests(unittest.TestCase):
    def test_active_alarm_bits(self) -> None:
        self.assertEqual(parsing.active_alarm_bits(0), [])
        self.assertEqual(parsing.active_alarm_bits(0b1010 | (1 << 16)), [1, 3, 16])

    def test_decode_rtc(self) -> None:
        self.assertEqual(parsing.decode_rtc((7 << 11) | (23 << 6) | 59), (7, 23, 59))

    def test_format_chrono_time(self) -> None:
        self.assertEqual(parsing.format_chrono_time(0x081E), "08:30")
        self.assertEqual(parsing.format_chrono_time(0x0000), "00:00")
        self.assertEqual(parsing.format_chrono_time(0x183C), "??:??")

    def test_decode_chrono_real_capture(self) -> None:
        # category=2 payload captured from a stove: slot 1 only, 06:00 to
        # 08:30 on weekdays, 09:00 on Saturday, 08:00 on Sunday.
        regs = {reg: 0 for reg in range(24, 66)}
        for day in range(7):
            regs[24 + 6 * day] = 0x0600
            regs[25 + 6 * day] = 0x081E
        regs[55], regs[61] = 0x0900, 0x0800
        week = parsing.decode_chrono(regs, 24, 7, 3)
        self.assertEqual(week[:5], [["06:00-08:30"]] * 5)
        self.assertEqual(week[5], ["06:00-09:00"])
        self.assertEqual(week[6], ["06:00-08:00"])

    def test_decode_chrono_slot_layout(self) -> None:
        # Slot 3 of Tuesday lives at 24 + 6 + 4 (start) and 24 + 6 + 5 (stop)
        regs = {reg: 0 for reg in range(24, 66)}
        regs[34], regs[35] = 0x1200, 0x1530
        week = parsing.decode_chrono(regs, 24, 7, 3)
        self.assertEqual(week[1], ["18:00-21:48"])
        self.assertEqual(sum(map(len, week)), 1)

    def test_decode_chrono_missing_register(self) -> None:
        regs = {reg: 0 for reg in range(24, 65)}  # 65 missing
        self.assertIsNone(parsing.decode_chrono(regs, 24, 7, 3))


class ParamsDialectTests(unittest.TestCase):
    def test_detect_dialect(self) -> None:
        self.assertEqual(parsing.detect_dialect({"registers": []}), "registers")
        self.assertEqual(parsing.detect_dialect({"params": [[2, 0]]}), "params")
        for payload in ({"other": 1}, {"params": "x"}, [1]):
            with self.assertRaises(ValueError):
                parsing.detect_dialect(payload)

    def test_parse_params(self) -> None:
        payload = {"params": [[0, 46], [50, 23]]}
        self.assertEqual(parsing.parse_registers(payload, "params"), {0: 46, 50: 23})
        with self.assertRaises(ValueError):
            parsing.parse_registers(payload)  # no "registers" list

    def test_decode_bcd(self) -> None:
        self.assertEqual(parsing.decode_bcd(0x16), 16)
        self.assertEqual(parsing.decode_bcd(0x02), 2)
        self.assertEqual(parsing.decode_bcd(0x59), 59)

    def test_positive_number(self) -> None:
        self.assertEqual(parsing.positive_number({"d": 0.5}, "d", 1), 0.5)
        for bad in (0, -1, "0.5", True, None):
            self.assertEqual(parsing.positive_number({"d": bad}, "d", 1), 1)
        self.assertEqual(parsing.positive_number({}, "d", 5), 5)


if __name__ == "__main__":
    unittest.main()
