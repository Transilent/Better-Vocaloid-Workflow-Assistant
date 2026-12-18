"""Unit tests for VPR/VPRX export sanitizer (pitch spikes, PBS transitions, ramps, singingSkill, tail padding)."""
from __future__ import annotations

import bisect
import unittest

from vwa.formats import vprx_adapter


class VprPitchSanitizeTests(unittest.TestCase):
    def test_sanitize_dedupes_removes_spike_aligns_pbs_ramps_and_pads_tail(self):
        part = {
            'pos': 0,
            'duration': 2000,
            'notes': [
                {'pos': 500, 'duration': 400, 'number': 60, 'lyric': 'a', 'phoneme': 'a',
                 'singingSkill': {'duration': 158, 'weight': {'pre': 64, 'post': 64}}},
                {'pos': 1500, 'duration': 500, 'number': 62, 'lyric': 'i', 'phoneme': 'i',
                 'singingSkill': {'duration': 158, 'weight': {'pre': 64, 'post': 64}}},
            ],
            'controllers': [
                {
                    'name': 'pitchBendSens',
                    'events': [
                        {'pos': 0, 'value': 2},
                        {'pos': 0, 'value': 2},
                        {'pos': 500, 'value': 6},   # same-tick PBS switch with PIT != 0
                        {'pos': 2200, 'value': 2},  # past part.duration
                    ],
                },
                {
                    'name': 'pitchBend',
                    'events': [
                        {'pos': 0, 'value': 0},
                        {'pos': 100, 'value': 0},   # redundant flat 0
                        {'pos': 500, 'value': 4096},  # +300c abrupt attack at note onset
                        {'pos': 600, 'value': 200},
                        {'pos': 605, 'value': 6000},  # isolated spike (+440c in 5 ticks)
                        {'pos': 610, 'value': 210},
                        {'pos': 900, 'value': -5461},  # -400c
                        {'pos': 905, 'value': 0},      # abrupt release to 0
                        {'pos': 2005, 'value': 0},     # past part.duration
                    ],
                },
            ],
        }
        vprx_adapter._sanitize_vpr_part(part)

        # Notes geometry untouched; singingSkill disabled because active pitchBend exists
        self.assertEqual([(n['pos'], n['duration'], n['number']) for n in part['notes']], [(500, 400, 60), (1500, 500, 62)])
        self.assertTrue(all(n['singingSkill']['duration'] == 0 for n in part['notes']))

        # Part duration padded by >= 1920 ticks beyond last note and > all controller events
        self.assertGreaterEqual(part['duration'], 2000 + 1920)
        ctrls = {c['name']: c['events'] for c in part['controllers']}
        for evs in ctrls.values():
            self.assertTrue(all(e['pos'] < part['duration'] for e in evs))
            self.assertEqual(len(evs), len({e['pos'] for e in evs}), 'Duplicate tick positions found')

        # Isolated spike at tick 605 was smoothed out
        pit_map = {e['pos']: e['value'] for e in ctrls['pitchBend']}
        self.assertLess(abs(pit_map.get(605, 205)), 500)

        # PBS never changes while PIT is non-zero
        pit_pos = [e['pos'] for e in ctrls['pitchBend']]
        pit_val = [e['value'] for e in ctrls['pitchBend']]

        def pit_at(t):
            idx = bisect.bisect_right(pit_pos, t) - 1
            return pit_val[idx] if idx >= 0 else 0

        for ev in ctrls['pitchBendSens']:
            self.assertEqual(pit_at(ev['pos']), 0, f'PBS changed while PIT!=0 at {ev}')

        # Attack ramp added strictly before 500, release ramp added after 905 and reaches 0 before next note 1500
        self.assertTrue(any(475 <= t < 500 and v > 0 for t, v in pit_map.items()))
        self.assertTrue(any(905 <= t <= 930 and v < 0 for t, v in pit_map.items()))
        self.assertEqual(pit_at(1499), 0)

    def test_clean_part_without_pitch_keeps_singing_skill(self):
        part = {
            'pos': 0,
            'duration': 480,
            'notes': [
                {'pos': 0, 'duration': 480, 'number': 60, 'lyric': 'a', 'phoneme': 'a',
                 'singingSkill': {'duration': 158, 'weight': {'pre': 64, 'post': 64}}},
            ],
            'controllers': [],
        }
        vprx_adapter._sanitize_vpr_part(part)
        self.assertEqual(part['notes'][0]['singingSkill']['duration'], 158)
        self.assertGreaterEqual(part['duration'], 480 + 1920)


if __name__ == '__main__':
    unittest.main()
