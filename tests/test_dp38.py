"""Tests for IIC-800 DP38 schedule reports and writes."""

import unittest
from unittest.mock import Mock, patch

from custom_components.inkbird_irrigation.api import InkbirdAPI, InkbirdDevice
from custom_components.inkbird_irrigation.models import (
    DeviceModel,
    IIC_800_PROFILE,
    decode_dp38,
    update_dp38_record,
)

ZONE_1 = bytes.fromhex("010109FFFFFFFFFF00FFFFFFFFFF010000000011")
ZONE_2 = bytes.fromhex("020109FFFFFFFFFF14FFFFFFFFFF01001A0C0D11")
ZONE_2_0900 = bytes.fromhex("020109FFFFFFFFFF00FFFFFFFFFF01001A0C0D11")


class DP38Tests(unittest.TestCase):
    def test_decodes_captured_record(self):
        schedule = decode_dp38(ZONE_2)[0]
        self.assertEqual(schedule.station, 2)
        self.assertEqual(schedule.duration_minutes, 1)
        self.assertEqual(schedule.start_times, [(9, 20)])
        self.assertEqual(schedule.cycle_mode, 1)

    def test_edit_matches_device_validated_write(self):
        self.assertEqual(update_dp38_record(ZONE_2, None, [(9, 0)]), ZONE_2_0900)

    def test_replaces_all_start_slots_and_preserves_flags(self):
        times = [(0, 0), (6, 15), (9, 20), (12, 0), (18, 30), (23, 59)]
        updated = update_dp38_record(ZONE_2, 5, times)
        self.assertEqual(updated[2:8], bytes([0, 6, 9, 12, 18, 23]))
        self.assertEqual(updated[8:14], bytes([0, 15, 20, 0, 30, 59]))
        self.assertEqual(updated[14:], ZONE_2[14:])
        self.assertEqual(decode_dp38(updated)[0].start_times, times)
        self.assertEqual(update_dp38_record(updated, 0, [])[1:14], b"\0" + b"\xff" * 12)
        self.assertEqual(update_dp38_record(updated, 6, None)[2:], updated[2:])

    def test_second_start_matches_panel_report(self):
        # Captured after adding 19:40 on the panel with 09:00 already set.
        updated = update_dp38_record(ZONE_2_0900, None, [(9, 0), (19, 40)])
        captured = bytes.fromhex("02010913FFFFFFFF0028FFFFFFFF01001A0C0D11")
        self.assertEqual(updated, captured)
        self.assertEqual(update_dp38_record(captured, None, [(9, 0)]), ZONE_2_0900)
        self.assertEqual(decode_dp38(updated)[0].start_times, [(9, 0), (19, 40)])

    def test_sunday_only_panel_report(self):
        record = bytes.fromhex("02010913FFFFFFFF0028FFFFFFFF00011A0C0D11")
        schedule = decode_dp38(record)[0]
        self.assertEqual(schedule.cycle_mode, 0)
        self.assertEqual(schedule.weekday_bitmask, 0x01)
        self.assertEqual(schedule.start_times, [(9, 0), (19, 40)])
        self.assertEqual(update_dp38_record(record, 3, [(8, 0)])[14:], record[14:])

    def test_monday_wednesday_panel_report(self):
        record = bytes.fromhex("02010913FFFFFFFF0028FFFFFFFF000A1A0C0D11")
        schedule = decode_dp38(record)[0]
        self.assertEqual(schedule.cycle_mode, 0)
        self.assertEqual(schedule.weekday_bitmask, 0x0A)
        self.assertEqual(schedule.start_times, [(9, 0), (19, 40)])
        self.assertEqual(update_dp38_record(record, 3, [(8, 0)])[14:], record[14:])

    def test_duration_only_matches_both_panel_reports(self):
        minute = bytes.fromhex("02010913FFFFFFFF0028FFFFFFFF00021A0C0D11")
        seventeen = bytes.fromhex("02110913FFFFFFFF0028FFFFFFFF00021A0C0D11")
        self.assertEqual(update_dp38_record(minute, 17, None), seventeen)
        self.assertEqual(update_dp38_record(seventeen, 1, None), minute)
        self.assertEqual(decode_dp38(seventeen)[0].duration_minutes, 17)

    def test_rejects_malformed_edits(self):
        for record, duration, times in [
            (ZONE_2[:-1], 1, None),
            (ZONE_2, 181, None),
            (ZONE_2, 1, [(24, 0)]),
            (ZONE_2, 1, [(9, 0)] * 7),
        ]:
            with self.subTest(record=record, duration=duration, times=times):
                with self.assertRaises(ValueError):
                    update_dp38_record(record, duration, times)

    def test_accumulates_reports_per_zone(self):
        device = InkbirdDevice(IIC_800_PROFILE)
        for record in (ZONE_1, ZONE_2, ZONE_2_0900):
            device.update_from_dps({"38": record.hex()})
        self.assertEqual(device.schedule_records, {1: ZONE_1, 2: ZONE_2_0900})


class DP38WriteTests(unittest.TestCase):
    def setUp(self):
        self.api = InkbirdAPI("device", "key", "127.0.0.1", device_model=DeviceModel.IIC_800)
        self.api._tuya = self.socket = Mock()
        self.api._connected = True
        self.api.device.online = True
        self.api.device.update_from_dps({"38": ZONE_2.hex()})
        self.socket.set_value.return_value = None

    def test_writes_once_and_confirms_report_for_target_zone(self):
        self.socket.receive.side_effect = [
            {"dps": {"38": ZONE_1.hex()}},
            {"dps": {"38": ZONE_2_0900.hex()}},
        ]
        self.api.set_zone_schedule(2, None, [(9, 0)])
        self.socket.set_value.assert_called_once_with(38, ZONE_2_0900.hex().upper(), nowait=True)
        self.assertEqual(self.api.device.schedule_records, {1: ZONE_1, 2: ZONE_2_0900})

    def test_weekday_edits_match_panel_reports(self):
        monday = "02010913FFFFFFFF0028FFFFFFFF00021A0C0D11"
        both = "02010913FFFFFFFF0028FFFFFFFF000A1A0C0D11"
        sunday = "02010913FFFFFFFF0028FFFFFFFF00011A0C0D11"
        self.api.device.update_from_dps({"38": both})
        self.socket.receive.return_value = {"dps": {"38": monday}}
        self.api.set_zone_schedule(2, None, None, ["mon"])
        self.socket.set_value.assert_called_once_with(38, monday, nowait=True)
        for days, expected in [(["sun"], sunday), (["mon", "wed"], both)]:
            self.assertEqual(update_dp38_record(bytes.fromhex(monday), None, None, days),
                             bytes.fromhex(expected))

    def test_switch_to_weekly_preserves_date_and_flags(self):
        result = update_dp38_record(ZONE_2, None, None, ["mon", "mon"])
        self.assertEqual(result, ZONE_2[:14] + bytes([0, 2]) + ZONE_2[16:])
        for days in ([], ["bad"]):
            with self.assertRaises(ValueError):
                self.api.set_zone_schedule(2, None, None, days)
        self.socket.set_value.assert_not_called()

    def test_mismatch_keeps_actual_report(self):
        self.socket.receive.return_value = {"dps": {"38": ZONE_2.hex()}}
        with self.assertRaisesRegex(RuntimeError, "No matching controller report"):
            self.api.set_zone_schedule(2, None, [(9, 0)])
        self.socket.set_value.assert_called_once()
        self.assertEqual(self.api.device.schedule_records[2], ZONE_2)

    def test_timeout_does_not_confirm_or_repeat_write(self):
        self.socket.receive.return_value = None
        with patch(
            "custom_components.inkbird_irrigation.api.time.monotonic",
            side_effect=[0, 1, 9],
        ), self.assertRaisesRegex(RuntimeError, "No matching controller report"):
            self.api.set_zone_schedule(2, None, [(9, 0)])
        self.socket.set_value.assert_called_once()
        self.assertNotIn(2, self.api.device.schedule_records)

    def test_requires_existing_local_report(self):
        with self.assertRaisesRegex(ValueError, "No schedule report"):
            self.api.set_zone_schedule(1, None, [(9, 0)])
        self.api._using_cloud = True
        with self.assertRaisesRegex(ValueError, "online local"):
            self.api.set_zone_schedule(2, None, [(9, 0)])
        self.socket.set_value.assert_not_called()

    def load_reports(self):
        records = {1: ZONE_1, 2: ZONE_2}
        for z in range(3, 9):
            records[z] = bytes.fromhex(f"{z:02X}00FFFFFFFFFFFFFFFFFFFFFFFF007F1A0C0D11")
        self.api.device.schedule_records.update(records)
        return records

    def test_command_masks_and_ordinal_reports(self):
        for z, selector in enumerate([1, 2, 4, 8, 16, 32, 64, 128], 1):
            with self.subTest(zone=z):
                self.socket.reset_mock()
                records = self.load_reports()
                records[z] = update_dp38_record(records[z], 10, [(10, 0), (20, 0)])
                self.socket.receive.side_effect = [
                    {"dps": {"38": r.hex()}} for r in records.values()
                ]
                self.api.set_zone_schedule(z, 10, [(10, 0), (20, 0)], experimental_addressing=True)
                payload = bytes([selector]) + records[z][1:]
                self.socket.set_value.assert_called_once_with(38, payload.hex().upper(), nowait=True)
                self.assertEqual(self.api.device.schedule_records, records)

    def test_weekly_overwrite_with_only_zone_eight_live(self):
        records = self.load_reports()
        self.api.device.schedule_records = {8: records[8]}
        prior = records[3]
        records[3] = update_dp38_record(prior, 6, [(7,9),(19,9)], ["mon"])
        self.socket.receive.side_effect = [{"dps":{"38":r.hex()}} for r in records.values()]
        self.api.set_zone_schedule(3, 6, [(7,9),(19,9)], ["mon"], previous_record=prior.hex())
        self.socket.set_value.assert_called_once_with(38, "04"+records[3][1:].hex().upper(), nowait=True)
        self.assertEqual(self.api.device.schedule_records, records)
        self.assertEqual(set(self.api.device.schedule_read_at),set(records))

    def test_rejects_mismatched_fallback_and_partial_edits(self):
        with self.assertRaises(ValueError):
            self.api.set_zone_schedule(3, 5, [(7,0)], ["mon"], previous_record=ZONE_2.hex())
        with self.assertRaises(ValueError):
            self.api.set_zone_schedule(1, None, [(7,0)], None, previous_record=ZONE_1.hex())
        self.socket.set_value.assert_not_called()

    def test_unexpected_changes_retained_and_reported(self):
        records = self.load_reports()
        for z in (1, 2):
            records[z] = bytes.fromhex(f"{z:02X}0A0A14FFFFFFFF0000FFFFFFFF007F1A0C0D11")
        self.socket.receive.side_effect = [
            {"dps": {"38": r.hex()}} for r in records.values()
        ]
        with self.assertRaisesRegex(RuntimeError, r"zones \[1, 2\]"):
            self.api.set_zone_schedule(3, 10, [(10, 0), (20, 0)], experimental_addressing=True)
        self.socket.set_value.assert_called_once()
        self.assertEqual(self.api.device.schedule_records, records)

    def test_sync_once_per_connect(self):
        records = self.load_reports()
        self.api.device.schedule_records.clear()
        self.socket.updatedps.return_value = None
        self.socket.receive.side_effect = [{"dps":{"38":r.hex()}} for r in records.values()]
        with patch.object(self.api, "_try_connect_with_version", return_value={"38": records[8].hex()}):
            self.assertTrue(self.api.connect())
        self.socket.updatedps.assert_called_once_with([38], nowait=True)
        self.socket.set_value.assert_not_called()
        self.assertEqual(self.api.device.sync_zones, list(range(1,9)))
        self.assertEqual(self.api.device.schedule_records, records)

    def test_partial_refresh_does_not_count_cached_zones(self):
        records = self.load_reports()
        self.socket.updatedps.return_value = None
        self.socket.receive.side_effect = [{"dps":{"38":records[8].hex()}},None]
        self.api.sync_schedules()
        self.assertEqual(self.api.device.sync_zones,[8])
        self.assertEqual(self.api.device.schedule_records,records)
        self.api._using_cloud = True
        with self.assertRaises(RuntimeError):
            self.api.sync_schedules()
        self.socket.updatedps.assert_called_once()
        self.socket.set_value.assert_not_called()
