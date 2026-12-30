"""The colors and rendered edges of Capy's own Windows panels."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import glasswin


class GlassMaterial(unittest.TestCase):
    def test_glass_contrast_and_material_caps(self):
        from PIL import ImageColor
        def luminance(rgb):
            def linear(c):
                value=c/255
                return value/12.92 if value<=.04045 else ((value+.055)/1.055)**2.4
            return sum(k*linear(c) for k,c in zip((.2126,.7152,.0722),rgb))
        for theme in ("light","dark"):
            p=glasswin.panel_palette(theme,False,False)
            for fg,bg in ((p.text,p.well),(p.muted,p.body),(p.on_accent,p.accent)):
                for under in (0,255):
                    opacity=218/255 if theme=="dark" else 228/255
                    def lum(color):
                        return luminance([opacity*c+(1-opacity)*under for c in ImageColor.getrgb(color)])
                    a,b=sorted((lum(fg),lum(bg)))
                    self.assertGreater((b+.05)/(a+.05),4.5)
            for scale in (1,1.5,2):
                sheen,cap=glasswin.glass_image("shell",p,scale,True)
                solid,_=glasswin.glass_image("shell",p,scale,False)
                self.assertEqual(sheen.getpixel((0,0))[3],0)
                self.assertLess(cap*2,sheen.width)
                self.assertNotEqual(sheen.tobytes(),solid.tobytes())
                self.assertEqual(solid.getpixel((solid.width//2,solid.height//2))[:3], ImageColor.getrgb(p.body))
                normal,_=glasswin.glass_image("field",p,scale,True)
                focus,_=glasswin.glass_image("field",p,scale,True,"focus")
                self.assertNotEqual(normal.tobytes(),focus.tobytes())

    def test_theme_preferences_and_windows_contrast(self):
        dark = glasswin.panel_palette("dark",False,True)
        light = glasswin.panel_palette("light",False,False)
        self.assertEqual(glasswin.panel_palette("auto",False,True),light)
        self.assertEqual(glasswin.panel_palette("auto",False,False),dark)
        self.assertIsNone(glasswin.panel_palette("dark",True,False))
        self.assertNotEqual(light,dark)


if __name__ == "__main__":
    unittest.main()
