"""Sensor capture failures must not be advertised as valid output."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.sensors.base import CollectionConfig, CollectionMode
from server.sensors.sensor_imu import IMUSensor
from server.sensors.sensor_radar import RadarSensor
from server.sensors.sensor_csi import CSISensor
from server.sensors.sensor_camera import CameraSensor


class CaptureIntegrityTests(unittest.TestCase):
    def test_empty_capture_is_failure(self):
        with tempfile.TemporaryDirectory() as d:
            for sensor in (IMUSensor(), CSISensor(), RadarSensor()):
                with self.subTest(sensor=sensor.sensor_name):
                    result = asyncio.run(sensor.capture(CollectionConfig(
                        output_directory=d, duration_seconds=0, output_format="json")))
                    self.assertFalse(result.success)
                    self.assertEqual(result.total_samples, 0)
                    self.assertTrue(result.errors)

    def test_invalid_imu_lines_are_not_zero_filled(self):
        sensor = IMUSensor()
        for line in ('{"acc_x": 1}', '0,0,0,0,0,0', '0,,1,0,0,0', '0,0,nan,0,0,0'):
            self.assertIsNone(sensor._parse_imu_line(line))
        self.assertEqual(sensor._parse_imu_line("0,0,1,0,0,0")["acc_z"], 1)

    def test_malformed_csi_and_variable_width_csv(self):
        sensor = CSISensor()
        self.assertIsNone(sensor._parse_csi_line('{"rssi": -48}'))
        self.assertIsNone(sensor._parse_csi_line("CSI_DATA,-48,"))
        samples = [sensor._parse_csi_line("CSI_DATA,-60,1,2"),
                   sensor._parse_csi_line("CSI_DATA,-60,1,2,3")]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "csi.csv"
            sensor._save_csv(str(path), samples)
            rows = path.read_text().splitlines()
            self.assertTrue(rows[1].endswith(",1,2,"))
            self.assertTrue(rows[2].endswith(",1,2,3"))

    def test_image_write_failure_not_counted(self):
        sensor = CameraSensor()
        sensor._camera = SimpleNamespace(read=lambda: (True, object()))
        with tempfile.TemporaryDirectory() as d, patch.dict(
                "sys.modules", {"cv2": SimpleNamespace(imwrite=lambda *_: False)}):
            files, errors = asyncio.run(sensor._capture_images(CollectionConfig(
                output_directory=d, output_format="jpg", total_captures=1)))
        self.assertEqual(files, [])
        self.assertTrue(errors)

    def test_unopened_video_writer_not_counted(self):
        sensor = CameraSensor()
        sensor._camera = SimpleNamespace(get=lambda _: 640)
        writer = SimpleNamespace(isOpened=lambda: False, release=lambda: None)
        cv2 = SimpleNamespace(VideoWriter_fourcc=lambda *_: 1,
                              CAP_PROP_FRAME_WIDTH=1, CAP_PROP_FRAME_HEIGHT=2,
                              VideoWriter=lambda *_: writer)
        with tempfile.TemporaryDirectory() as d, patch.dict("sys.modules", {"cv2": cv2}):
            files, errors = asyncio.run(sensor._capture_video(CollectionConfig(
                output_directory=d, mode=CollectionMode.CONTINUOUS,
                output_format="mp4", duration_seconds=1)))
        self.assertEqual(files, [])
        self.assertTrue(errors)
