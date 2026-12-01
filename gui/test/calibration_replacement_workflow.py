"""隔离库的共用馈线、专用支路、参考段和未接入部件。"""
import json
from uuid import uuid4

from playwright.sync_api import expect


def seed_replacement_graph(db):
    lab_id, chamber_id = db.execute("SELECT id,chamber_config_id FROM lab_profiles WHERE name='PC06A2入口甲'").fetchone()
    row = db.execute("SELECT * FROM switch_topologies WHERE chamber_id=?", (chamber_id,))
    graph = dict(zip([column[0] for column in row.description], row.fetchone()))
    nodes = json.loads(graph['nodes'])
    nodes.extend([
        dict(id='split', type='splitter', label='双支路分配器',position={'x':200,'y':160},params={
             'ports':['in','out1','out2'], 'port_directions':{'in':'input','out1':'output','out2':'output'},
             'internal_paths':[{'from_port':'in','to_port':out} for out in ('out1','out2')]}),
        dict(id='ref',type='receive_cable',label='参考接收线',position={'x':620,'y':40},params={
             'ports':['in','out'],'connection_scope':'calibration'})])
    edges = json.loads(graph['connections'])
    for i, edge in enumerate(edges, 1):
        edge.update(source='split',source_pin='out'+str(i))
        probe = next(n for n in nodes if n['id']==edge['target'])
        probe['params']['rf_path_selection']['connection_ids'] = ['shared',edge['id']]
    edges.extend([dict(id='shared',source='ce1',source_pin='out',target='split',target_pin='in'),
                  dict(id='ref-v',source='probe1',source_pin='in',target='ref',target_pin='in')])
    modes=json.loads(graph['operating_modes'])
    for m in modes:
        m['active_connections']=['shared','fixed-v','fixed-h'] if m['id']=='mimo_ota' else ['ref-v']
    graph.update(id=uuid4().hex,name='换件实训接线', is_default=0,
                 nodes=json.dumps(nodes),connections=json.dumps(edges),operating_modes=json.dumps(modes))
    db.execute('INSERT INTO switch_topologies ('+','.join(graph)+') VALUES ('+','.join('?' for _ in graph)+')', tuple(graph.values()))


def verify_replacement(page):
    def select(label, item):
        page.get_by_role('textbox',name=label,exact=True).click()
        page.get_by_role('option').filter(has_text=item).click()

    select('当前 LabProfile','PC06A2入口甲')
    page.get_by_role('button',name='更换部件后复校').click()
    select('本次采用的接线图','换件实训接线')
    panel=page.get_by_test_id('replacement-impact')
    for part,affected,unknown,unaffected in (
            ('fixed-v',1,0,1),('shared',2,0,0),('ref-v',1,1,0),('hidden-normal',0,2,0)):
        select('更换的部件或接线',part)
        expect(panel.get_by_role('row')).to_have_count(3)
        for prefix, count in [('需复校',affected),('范围待核对',unknown),('可沿用原记录',unaffected)]:
            expect(panel.get_by_role('cell').filter(has_text=prefix+' · ')).to_have_count(count)
    select('更换的部件或接线','fixed-v')
    panel.get_by_label('拆下部件的标识').fill('演练旧线')
    panel.get_by_label('装入部件的标识').fill('演练新线')
    panel.get_by_label('换件生效时间（本地时间）').fill('2026-11-30T09:00')
    panel.get_by_role('checkbox').check()
    panel.get_by_role('button', name='登记本次换件').click()
    expect(panel.get_by_text('已登记换件。',exact=False)).to_be_visible()
    panel.get_by_text('查看该部件的换件记录',exact=False).click()
    expect(panel.get_by_text('演练旧线 → 演练新线',exact=False)).to_be_visible()
