import json
from pathlib import Path

import pytest

from ductwatch.entry import app
from ductwatch.pipeline import open_fixture

ROUTE = '/api/ductwatch'
DUAL_FIXTURE = Path(__file__).resolve().parents[1] / 'sample_data' / 'duct_checklists_dual.json'


def test_dual_run_returns_voucher_with_two_bases():
    payload = {**open_fixture(), 'dual_readings': True, 'capacity': 12}
    result = app.test_client().post(ROUTE + '/run', json=payload)
    assert result.status_code == 200
    body = result.get_json()
    assert body['dual_readings'] is True
    dual_rows = [row for row in body['rows'] if row['basis_count'] == 2]
    assert dual_rows
    for row in dual_rows:
        assert len(row['basis']) == 2
        assert all('量测' in basis and '处置' in basis for basis in row['basis'])
    # 凭证证据区每份实测一行
    evidence = [e for e in body['dual_vouchers'] if e['单号'] == dual_rows[0]['key']]
    assert len(evidence) == 2


def test_dual_mode_is_order_independent_end_to_end():
    fixture = open_fixture()
    payload = {**fixture, 'dual_readings': True}
    forward = app.test_client().post(ROUTE + '/run', json=payload).get_json()
    backward_payload = {**payload, 'records': list(reversed(fixture['records']))}
    backward = app.test_client().post(ROUTE + '/run', json=backward_payload).get_json()
    assert forward['run_id'] == backward['run_id']
    assert forward['rows'] == backward['rows']


def test_dual_and_standard_runs_are_distinct_pipelines():
    fixture = open_fixture()
    standard = app.test_client().post(ROUTE + '/run', json=fixture).get_json()
    dual = app.test_client().post(ROUTE + '/run', json={**fixture, 'dual_readings': True}).get_json()
    assert 'dual_readings' not in standard
    assert dual['dual_readings'] is True
    # 同特征口径
    assert standard['feature_stamp'] == dual['feature_stamp']


def test_dual_capacity_balance_conserves():
    fixture = open_fixture()
    body = app.test_client().post(
        ROUTE + '/run', json={**fixture, 'dual_readings': True, 'capacity': 8}).get_json()
    used = sum(row['cost'] for row in body['rows'] if row['state'] == '已分派')
    balance = next(m['value'] for m in body['metrics'] if m['label'] == '工位结余')
    assert used + balance == 8


def test_dual_overview_endpoint():
    body = app.test_client().post(ROUTE + '/run', json={'dual_readings': True}).get_json()
    assert body['dual_readings'] is True and body['rows']


def test_invalid_dual_flag_rejected():
    response = app.test_client().post(ROUTE + '/run', json={'dual_readings': 'yes'})
    assert response.status_code == 422
    assert response.get_json()['code'] == 'INVALID_BATCH'


def test_dual_sample_file_runs():
    doc = json.loads(DUAL_FIXTURE.read_text(encoding='utf-8'))
    response = app.test_client().post(
        ROUTE + '/run', json={'records': doc['records'], 'as_of': doc['as_of'],
                              'dual_readings': True, 'capacity': 12})
    assert response.status_code == 200
    body = response.get_json()
    outcomes = {row['key']: row['state'] for row in body['rows']}
    assert outcomes['AF-DUAL-PAUSE'] == '暂停'
    assert outcomes['AF-DUAL-COST'] == '人工判读'
    assert 'AF-HIST-CONFLICT' not in outcomes
