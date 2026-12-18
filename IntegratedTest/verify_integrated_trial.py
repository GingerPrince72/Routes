import os,sqlite3,tempfile
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
from streamlit.testing.v1 import AppTest
import database
p=Path(os.environ['ROUTES_SNAPSHOT_PATH']).resolve()
with tempfile.TemporaryDirectory() as tmp:
 path=Path(tmp)/'trial.db'
 with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(path)) as dst:src.backup(dst)
 os.environ['ROUTES_REQUEST_JOURNAL_PATH']=str(Path(tmp)/'journal.sqlite3')
 with patch.object(database,'DB_PATH',path), patch('google_maps.search_place',side_effect=AssertionError('Paid lookup blocked')):
  at=AppTest.from_file(str(Path('app.py').resolve())).run()
  def tool(name):
   at.button(key='route_tool_'+name).click().run()
   assert not at.exception, at.exception
  assert any(x.type=='component_instance' and 'routes_address_camera' in str(x.proto) for x in at.main)
  print('camera-mounted')
  tool('import')
  assert any(x.type=='file_uploader' for x in at.main)
  at.text_area(key='pilot_pasted').set_value('Bortex Mosta')
  at.button(key='pilot_review_pasted').click().run()
  s=[x.options for x in at.selectbox if 'Match for line' in x.label]; print('import',s)
  assert len(s)==1 and len(s[0])==2 and all('Marsa' not in k for k in s[0])
  tool('chauffeur')
  at.text_area(key='chauffeur_stops').set_value('Bortex Mosta\nSalus Pharmacy')
  next(b for b in at.button if b.label=='Find stops').click().run()
  assert not at.exception
  print('chauffeur',[x.options for x in at.selectbox if 'Match for line' in x.label])
  assert len([s for s in at.selectbox if 'Match for line' in s.label])==2
  assert not database.get_setting('active_route_ids')
  tool('postcode')
  at.text_input(key='route_postcode').set_value('zrq1012')
  next(b for b in at.button if b.label=='Find saved address').click().run()
  assert not at.exception
  assert any('Salus Pharmacy' in b.label for b in at.button)
  print('postcode')
  tool('mic')
  print('mic', [c.value for c in at.caption if 'Stop' in c.value or 'microphone' in c.value.casefold()])
  assert any('Stop' in c.value or 'microphone' in c.value.casefold() for c in at.caption) or any(x.type=='iframe' for x in at.main)
 print('PASS all six inputs present, no production or paid calls')
