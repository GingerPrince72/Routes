from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from photo_list_ocr import ink_lines
from photo_review_regions import Region, choose_regions, printed_regions, _address_merge
from photo_list_reader import stage_camera_photo, _without_unverified_numbers

HEADER = 'level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'

class PhotoReviewTests(unittest.TestCase):
    def fixture(self):
        rows = [
            (1,1,1,1,1,14,30,58,27,90,'Invoice'),
            (1,1,1,1,2,80,30,32,27,91,'8341'),
            (1,2,1,1,1,14,110,24,24,95,'24'),
            (1,2,1,1,2,53,110,34,24,96,'Triq'),
            (1,2,1,1,3,106,110,31,24,96,'il'),
            (1,2,1,1,4,154,110,52,24,95,'Kampjun'),
            (1,3,1,1,1,14,144,46,23,87,'Qormi'),
            (1,3,1,1,2,79,144,41,23,80,'QRM'),
            (1,3,1,1,3,134,144,43,23,95,'1000'),
            (1,4,1,1,1,14,210,90,25,22,'garbled'),
        ]
        return HEADER + ''.join('5\t' + '\t'.join(map(str,row)) + '\n' for row in rows)

    def test_denies_noise_selects_only_address_and_joins_postcode(self):
        printed = _address_merge(printed_regions(self.fixture(), (400,300)))
        scans, default = choose_regions(printed, [], [])
        self.assertEqual(default, [1])
        self.assertEqual([x.text for x in scans], ['Invoice 8341', '24 Triq il Kampjun, Qormi QRM 1000'])
        self.assertEqual(scans[1].display((400,300)), [0.035,0.36667,0.515,0.55667])

    def test_multiline_uncertain_envelope_excludes_recipient_postmark_and_guess_numbers(self):
        layout=[(None,(x,y,x+w,y+35)) for x,y,w in [
            (610,20,155),(50,120,400),(90,175,155),(55,225,370),
            (190,272,155),(200,319,165),(207,369,160),(20,600,700)]]
        raw=['#','To Mrs Anon','Flat 7','24, Teig Kampjun','Fixtizju','Qorim','Malta','0 000']
        rows,picked=choose_regions([],layout,raw)
        self.assertEqual(picked,[2])
        selected=rows[picked[0]]
        self.assertLess(selected.confidence,0)
        self.assertEqual(selected.text,'Flat 7, 24, Teig Kampjun Fixtizju, Qorim')
        self.assertEqual(selected.top,175)
        self.assertEqual(selected.bottom,354)
        self.assertEqual(_without_unverified_numbers(selected.text),'Teig Kampjun Fixtizju, Qorim')
        self.assertFalse(any('Anon' in rows[i].text or 'Malta' in rows[i].text for i in picked))

    def test_refuses_to_join_adjacent_streets_or_columns(self):
        a=Region('Triq il-Kbira',12,60,130,80,91)
        b=Region('Triq il-Kbira Gzira GZR 1000',12,90,195,110,92)
        c=Region('Qormi QRM 1000',350,115,480,135,93)
        self.assertEqual(_address_merge([a,b,c]), [a,b,c])

    def test_preserves_box_alignment_and_ignores_noise(self):
        img=Image.new('RGB',(800,480),'white')
        draw=ImageDraw.Draw(img)
        font=ImageFont.truetype('arial.ttf',38)
        draw.text((65,65),'Charlies',font=font,fill='black')
        draw.text((65,190),'Menelo',font=font,fill='black')
        draw.text((65,310),'Kristianne',font=font,fill='black')
        layout=ink_lines(img,with_geometry=True)
        self.assertEqual(len(layout),3)
        rows, chosen=choose_regions([],layout,['Charlies','','Kristianne'])
        self.assertEqual(chosen,[0,2])
        self.assertEqual(rows[1].text,'')
        self.assertLess(rows[0].bottom,rows[1].top)

    def test_rejects_bad_base64_and_never_opens_photo(self):
        with patch('photo_list_reader.decode_photo') as decode:
            with self.assertRaisesRegex(Exception,'Could not read the photo'):
                stage_camera_photo('not base64')
            decode.assert_not_called()

    def test_unreliable_noisy_document_not_proposed(self):
        noisy=[Region('Footer',12,i*20,60,i*20+15,91) for i in range(19)]
        self.assertEqual(choose_regions(noisy,[],[]),([],[]))

if __name__ == '__main__':
    unittest.main()

