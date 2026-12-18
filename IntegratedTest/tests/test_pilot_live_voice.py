import io
from unittest import TestCase
from unittest.mock import patch
import wave

import routes_voice
import routes_whisper
from route_voice_dialogue import dictation_chunk


class VoicePilotTests(TestCase):
    def test_hotwords_preserve_complete_diacritic_streets_and_outlets(self):
        names = ('Triq San Ġwann', 'triq san gwann', 'Stop', 'Dropped Pin 194',
                 *('Harbour Medical Services Number ' + str(i) for i in range(100)))
        result = routes_whisper.build_hotwords(names)
        words = result.split(', ')
        self.assertIn('Triq San Ġwann', words)
        self.assertNotIn('triq san gwann', words)
        self.assertIn('Gżira', words)
        self.assertIn('Żabbar', words)
        self.assertIn('Haz-Zabbar', words)
        self.assertIn('Harbour Medical Services Number 0', words)
        self.assertNotIn('Stop', words)
        self.assertNotIn('Dropped Pin 194', words)
        self.assertLessEqual(len(result), 480)
        self.assertTrue(set(words) <= set(names) | set(routes_whisper._COMMON_LOCALITIES))

    def test_transcribe_with_whisper_without_windows_tts(self):
        output = io.BytesIO()
        with wave.open(output, 'wb') as audio:
            audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            audio.writeframes(b'\x11\x00' * 16000)
        with patch.object(routes_voice, '_windows_available', return_value=False), \
                patch.object(routes_whisper, 'available', return_value=True), \
                patch.object(routes_whisper, 'recognise', return_value='Triq San Ġwann') as recognise:
            self.assertFalse(routes_voice.available())
            self.assertTrue(routes_voice.can_transcribe())
            self.assertEqual(routes_voice.transcribe(output.getvalue()), 'Triq San Ġwann')
            recognise.assert_called_once()

    def test_stop_is_a_deliberate_utterance_not_an_outlet_name(self):
        self.assertEqual(dictation_chunk('Stop.'), ('', True))
        self.assertEqual(dictation_chunk('Harbour Pharmacy. Stop, please.'), ('Harbour Pharmacy', True))
        self.assertEqual(dictation_chunk('Harbour Pharmacy. Stop please.'), ('Harbour Pharmacy', True))
        self.assertEqual(dictation_chunk('Stop Shop Pharmacy'), ('Stop Shop Pharmacy', False))
        self.assertEqual(dictation_chunk('Pharmacy near the bus stop'), ('Pharmacy near the bus stop', False))
