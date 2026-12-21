import unittest

from vwa.formats.svp_curve_codec import SvpCurveCodec, transform_pitch_controls
from vwa.tuning.curve_follow import Interval, follow_native_group
from vwa.tuning.tuning_engine import _write_pitch


class ControlTests(unittest.TestCase):
    curve = dict(type='curve', id='a', pos=10, pitch=60, points=[0, 0, 10, .25, 20, 0], ext={'x': 1})
    point = dict(type='point', id='b', pos=15, pitch=61, vendor=True)

    def test_move(self):
        tail = dict(self.curve, pos=80, id='tail')
        system = dict(points=[0, 1, 40, 2])
        group = dict(pitchControls=[self.curve, self.point, tail, {'type': 'new'}],
                     parameters=dict(voicing=dict(points=[0, .2, 40, .5]), systemPitchDelta=system.copy()))
        follow_native_group(group, 'svp', [Interval(10, 31, 40, 61, 3)])
        self.assertEqual(group['pitchControls'], [dict(self.curve, pos=40, pitch=63),
                         dict(self.point, pos=45, pitch=64), tail, {'type': 'new'}])
        self.assertEqual(group['parameters']['systemPitchDelta'], system)
        self.assertIn(1., group['parameters']['voicing']['points'][1::2])
        self.assertEqual(len(SvpCurveCodec().decode_pitch_controls(group)), 3)

    def test_split_resize_delete(self):
        mapped = transform_pitch_controls([self.curve], [Interval(10, 40, 10, 70)])
        self.assertEqual(mapped[0]['points'][::2], [0, 20, 40])
        moves = [Interval(15, 25, 50, 60, 1)]
        parts = transform_pitch_controls([self.curve], moves)
        self.assertEqual(parts, transform_pitch_controls([self.curve], moves))
        self.assertEqual([p['pos'] for p in parts], [10, 50, 25])
        self.assertEqual(len({p['id'] for p in parts}), 3)
        self.assertTrue(all(p['type'] == 'curve' and p['ext'] == {'x': 1} for p in parts))
        self.assertEqual(parts[0]['id'], 'a')
        group = dict(pitchControls=[self.curve, self.point])
        receipt = _write_pitch(group, {}, True, 'replace_region', (15, 25))
        self.assertEqual(receipt['replaced_native_pitch_controls'], 2)
        self.assertEqual([p['pos'] for p in group['pitchControls']], [10, 25])


if __name__ == '__main__':
    unittest.main()
