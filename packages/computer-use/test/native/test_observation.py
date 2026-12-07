"""Screenshot coordinates of a bound window (``observation.py``)."""

from __future__ import annotations

import unittest

from driver_fixtures import driver_for, native

observation = native.observation
DriverError = native.common.DriverError


class PointTests(unittest.TestCase):
    def setUp(self):
        self.driver, self.bound = driver_for({})
        self.driver._geometry = lambda _window: (100, 50, 800, 600)

    def point(self, value, transform=(0.0, 0.0, 1.0, 1.0)):
        self.bound.transform = transform
        return observation.ObservationMixin._point(
            self.driver, self.bound, {"coordinates": value}
        )

    def test_screenshot_coordinates_map_to_the_screen_through_the_transform(self):
        self.assertEqual(self.point([10, 20]), (110, 70))
        self.assertEqual(self.point([10, 20], (5.0, 4.0, 2.0, 2.0)), (125, 94))
        self.assertEqual(self.point([0.4, 0.6]), (100, 51))

    def test_coordinates_must_be_two_finite_numbers(self):
        for value in ([1], "1,2", [1, float("nan")], [True, 2], [1, "2"]):
            with self.subTest(value=value):
                with self.assertRaises(DriverError) as raised:
                    self.point(value)
                self.assertEqual(raised.exception.code, "INVALID_ARGUMENT")

    def test_coordinates_outside_the_observed_screenshot_are_refused(self):
        for value in ([800, 10], [-1, 10], [10, 600]):
            with self.subTest(value=value), self.assertRaises(DriverError) as raised:
                self.point(value)
            self.assertIn("outside", str(raised.exception))
        self.assertEqual(self.point([799, 599]), (899, 649))


class RectTests(unittest.TestCase):
    def setUp(self):
        self.driver, self.bound = driver_for({})
        self.driver._geometry = lambda _window: (100, 50, 800, 600)

    def test_screen_rectangles_map_back_to_screenshot_and_window_coordinates(self):
        self.bound.transform = (10.0, 0.0, 2.0, 2.0)
        rect = (130, 70, 40, 20)
        self.assertEqual(
            observation.ObservationMixin._to_screenshot(self.driver, self.bound, rect),
            {"x": 10.0, "y": 10.0, "width": 20.0, "height": 10.0},
        )
        self.assertEqual(
            observation.ObservationMixin._to_window(self.driver, self.bound, rect),
            {"x": 30, "y": 20, "width": 40, "height": 20},
        )


if __name__ == "__main__":
    unittest.main()
