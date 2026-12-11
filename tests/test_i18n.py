"""Unit tests for bilingual EN/ZH translation dictionary completeness and switching."""

import unittest

from eeg_host.ui.i18n import LanguageManager, _TRANSLATIONS


class TestI18n(unittest.TestCase):
    def test_all_keys_present_in_both_languages(self) -> None:
        en_keys = set(_TRANSLATIONS["en"].keys())
        zh_keys = set(_TRANSLATIONS["zh"].keys())
        self.assertEqual(en_keys, zh_keys, f"Mismatched keys: {en_keys ^ zh_keys}")

    def test_language_switching_and_formatting(self) -> None:
        mgr = LanguageManager("en")
        seen: list[str] = []
        mgr.subscribe(seen.append)

        self.assertEqual(mgr.tr("toolbar.start_stream"), "Start Stream")
        mgr.set_language("zh")
        self.assertEqual(seen, ["zh"])
        self.assertEqual(mgr.tr("toolbar.start_stream"), "开始采集")
        self.assertIn("250", mgr.tr("wave.footer", win=5.0, scale=100.0, rate=250, ch=1))
        self.assertIn("250", mgr.tr("spec.title", ch=1, n=250, gap=""))


if __name__ == "__main__":
    unittest.main()
