"""Guards for the Wave U0 Liquid Glass shader pipeline and unified UiSurface primitive."""
from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class ShaderPipelineAndSurfaceTests(unittest.TestCase):
    def test_all_frag_shaders_have_compiled_qsb_and_match_qsb_if_present(self):
        from tools import compile_shaders

        sources = sorted((ROOT / 'tools' / 'shaders').glob('*.frag'))
        names = {p.name for p in sources}
        self.assertTrue(
            {'liquid_glass_bevel.frag', 'liquid_glass_pill.frag', 'liquid_glass_surface.frag'} <= names,
            f'Missing expected Liquid Glass shaders: {names}',
        )
        for src in sources:
            qsb_out = ROOT / 'src' / 'quick_ui' / 'core' / f'{src.name}.qsb'
            self.assertTrue(qsb_out.is_file(), f'Missing compiled shader: {qsb_out}')
            self.assertGreater(qsb_out.stat().st_size, 1024, f'Compiled shader looks truncated: {qsb_out}')

        try:
            compile_shaders.find_qsb()
        except FileNotFoundError:
            # CI runners without Qt ShaderTools still validate artifact presence above.
            return
        self.assertEqual(compile_shaders.main(['--check']), 0)

    def test_glsl_smoothstep_edges_are_strictly_ascending(self):
        # GLSL 4.40 spec: smoothstep(edge0, edge1, x) is undefined when edge0 >= edge1 (PM-053).
        numeric_smoothstep = re.compile(
            r'\bsmoothstep\s*\(\s*([-+]?(?:\d+\.\d*|\.\d+|\d+))\s*,\s*([-+]?(?:\d+\.\d*|\.\d+|\d+))\s*,'
        )
        violations = []
        for src in sorted((ROOT / 'tools' / 'shaders').glob('*.frag')):
            text = src.read_text(encoding='utf-8')
            for match in numeric_smoothstep.finditer(text):
                edge0, edge1 = float(match.group(1)), float(match.group(2))
                if edge0 >= edge1:
                    line = text[:match.start()].count('\n') + 1
                    violations.append(f'{src.name}:{line}: smoothstep({edge0}, {edge1}, ...)')
        self.assertEqual(violations, [], f'Undefined reversed GLSL smoothstep edges: {violations}')

    def test_surface_primitive_consolidation_and_calm_l1_cards(self):
        ui_surface = (ROOT / 'src/quick_ui/core/UiSurface.qml').read_text(encoding='utf-8')
        ui_glass = (ROOT / 'src/quick_ui/core/UiGlassSurface.qml').read_text(encoding='utf-8')
        ui_card = (ROOT / 'src/quick_ui/UiCard.qml').read_text(encoding='utf-8')
        ui_group = (ROOT / 'src/quick_ui/core/UiGroupedSection.qml').read_text(encoding='utf-8')

        # UiSurface owns all 4 tiers and both L2 shaders.
        self.assertIn('property QtObject theme: VwaTheme', ui_surface)
        self.assertIn('liquid_glass_surface.frag.qsb', ui_surface)
        self.assertIn('liquid_glass_bevel.frag.qsb', ui_surface)
        self.assertIn('objectName: "glassSurfaceBackdropShader"', ui_surface)
        self.assertIn('objectName: "glassSurfaceFresnelBevel"', ui_surface)

        # UiGlassSurface is a thin L2 specialization (zero duplicated shader/blur code).
        self.assertIn('UiSurface', ui_glass)
        self.assertIn('tier: "glass"', ui_glass)
        self.assertNotIn('ShaderEffect', ui_glass)

        # Layer 1 content containers delegate to UiSurface without duplicating bevel shaders.
        for label, src in (('UiCard.qml', ui_card), ('UiGroupedSection.qml', ui_group)):
            self.assertIn('UiSurface', src, f'{label} must delegate to UiSurface')
            self.assertNotIn('liquid_glass_bevel.frag.qsb', src,
                             f'{label} must not duplicate Fresnel bevel shader code (L1 calm matte invariant)')
            self.assertNotIn('ShaderEffect', src, f'{label} must not embed raw ShaderEffect')


if __name__ == '__main__':
    unittest.main()
