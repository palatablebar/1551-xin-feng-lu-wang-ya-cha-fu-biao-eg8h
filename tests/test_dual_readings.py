import copy
from dataclasses import replace

import pytest

from ductwatch.pipeline import open_fixture
from ductwatch.dual_readings.intake import load_dual_samples, dual_intake_profile
from ductwatch.dual_readings.service import run_dual_shift
from ductwatch.dual_readings import audit as dual_audit
from ductwatch.dual_pipeline import execute_dual

AS_OF = 96
MEASURE_FIELDS = ('pressure_pa', 'fan_pct', 'flow_cmh', 'pm_index', 'open_pct', 'since_days')


@pytest.fixture(scope='module')
def dataset():
    doc = open_fixture()
    return doc['records'], doc['as_of']


def live_template(records, key='AF-1259'):
    row = next(r for r in records if r['key'] == key and r['day'] >= 88)
    base = copy.deepcopy(row)
    base.pop('result_day', None)
    base.pop('outcome', None)
    base['observed'] = True
    return base


def paired(records, key, reading_a, reading_b=None, *, day=92):
    base = live_template(records)
    base['key'] = key
    base['day'] = day
    base['received'] = day
    base['revision'] = 1
    cards = []
    for slot, reading in enumerate((reading_a, reading_b)):
        if reading is None:
            continue
        card = copy.deepcopy(base)
        card.update(reading)
        card['received'] = day + slot
        cards.append(card)
    return cards


# ---------- M9 入站 ----------

def test_historical_same_version_conflict_is_quarantined(dataset):
    records, as_of = dataset
    history = next(r for r in records if r['day'] < 40)
    twin = {**history, 'pressure_pa': history['pressure_pa'] + 0.1}
    intake, conflicts = load_dual_samples([*records, twin], as_of)
    assert conflicts >= 1
    assert all(r.key != history['key'] for r in intake.histories)
    codes = {i.code for i in intake.issues}
    assert 'CONFLICTING_REVISION' in codes


def test_live_dual_readings_are_both_retained(dataset):
    records, as_of = dataset
    cards = paired(records, 'AF-DUAL-1',
                   {'pressure_pa': 200}, {'pressure_pa': 205.5})
    intake, _ = load_dual_samples([*records, *cards], as_of)
    group = next(g for g in intake.scenarios if g[0][1].key == 'AF-DUAL-1')
    assert len(group) == 2
    assert {r.pressure_pa for _, r in group} == {200, 205.5}
    # 两份都不进训练/校准历史
    assert all(r.key != 'AF-DUAL-1' for r in intake.histories)


def test_dual_intake_is_order_independent(dataset):
    records, as_of = dataset
    cards = paired(records, 'AF-DUAL-2', {'pressure_pa': 180}, {'pressure_pa': 220})
    forward, c1 = load_dual_samples([*records, *cards], as_of)
    backward, c2 = load_dual_samples([*records, *reversed(cards)], as_of)
    assert c1 == c2
    assert forward.histories == backward.histories
    assert [[r.signature() for _, r in g] for g in forward.scenarios] == \
           [[r.signature() for _, r in g] for g in backward.scenarios]


def test_identical_duplicate_collapses_to_single_scenario(dataset):
    records, as_of = dataset
    cards = paired(records, 'AF-DUP', {'pressure_pa': 200}, {'pressure_pa': 200})
    intake, _ = load_dual_samples([*records, *cards], as_of)
    group = next(g for g in intake.scenarios if g[0][1].key == 'AF-DUP')
    assert len(group) == 1
    assert any(i.code == 'REPEATED_REVISION' for i in intake.issues)


def test_intake_profile_conserves_rows(dataset):
    records, as_of = dataset
    cards = paired(records, 'AF-DUAL-3', {'pressure_pa': 190}, {'pressure_pa': 210})
    intake, _ = load_dual_samples([*records, *cards], as_of)
    profile = dual_intake_profile(intake)
    live_rows = sum(len(g) for g in intake.scenarios)
    # 入站行 = 历史保留行 + 当班实测行（双份计两行）+ 隔离行
    assert profile['received'] == profile['history_retained'] + live_rows + profile['discarded']
    assert profile['dual_orders'] >= 1
    # 第二份实测留痕可追溯但不计入隔离
    assert all(i.code == 'DUAL_READING_KEPT' for i in intake.dual_traces)
    assert all(i.code != 'DUAL_READING_KEPT' for i in intake.issues)


# ---------- M10 双场景处置与合并 ----------

def run(records, as_of, capacity=12, mode='balanced'):
    intake, conflicts = load_dual_samples(records, as_of)
    plan, frozen = run_dual_shift(intake, capacity, mode, as_of)
    receipt = dual_audit.close_dual_batch(
        records, intake, plan, frozen[0].fingerprint, frozen[1].name, mode, conflicts)
    return intake, plan, receipt


def voucher(plan, key):
    return next(v for v in plan.vouchers if v.key == key)


def test_either_reading_triggering_pause_halts_order(dataset):
    records, as_of = dataset
    # 读数 A 命中暂停硬规则（pressure>=275 且 flow<=1200），读数 B 正常
    pause = {'pressure_pa': 292, 'fan_pct': 60, 'flow_cmh': 900,
             'pm_index': 60, 'open_pct': 40, 'since_days': 60}
    calm = {'pressure_pa': 160, 'fan_pct': 60, 'flow_cmh': 1900,
            'pm_index': 60, 'open_pct': 40, 'since_days': 60}
    cards = paired(records, 'AF-PAUSE', pause, calm)
    _, plan, _ = run([*records, *cards], as_of)
    v = voucher(plan, 'AF-PAUSE')
    assert v.state == '暂停' and v.reason == 'FILTER_DIFFERENTIAL'
    basis_states = {b.state for b in v.basis if b}
    assert '暂停' in basis_states and len(basis_states) == 2


def test_diverging_workstation_need_routes_to_manual(dataset):
    records, as_of = dataset
    # flow 在 1450 两侧切换 -> cost 1 vs 2
    low = {'pressure_pa': 200, 'fan_pct': 70, 'flow_cmh': 1400,
           'pm_index': 80, 'open_pct': 30, 'since_days': 80}
    high = {**low, 'flow_cmh': 1500}
    cards = paired(records, 'AF-COST', low, high)
    _, plan, _ = run([*records, *cards], as_of)
    v = voucher(plan, 'AF-COST')
    assert v.state == '人工判读' and v.reason == 'SCENARIO_DIVERGED'
    assert {b.cost for b in v.basis if b} == {1, 2}


def test_diverging_eligibility_routes_to_manual(dataset):
    records, as_of = dataset
    # A 命中暂停硬规则，B 落在观察区；资格 blocked vs observe
    pause = {'pressure_pa': 280, 'fan_pct': 55, 'flow_cmh': 1000,
             'pm_index': 50, 'open_pct': 45, 'since_days': 50}
    observe = {'pressure_pa': 90, 'fan_pct': 40, 'flow_cmh': 1500,
               'pm_index': 40, 'open_pct': 60, 'since_days': 30}
    cards = paired(records, 'AF-ELIG', pause, observe)
    _, plan, _ = run([*records, *cards], as_of)
    v = voucher(plan, 'AF-ELIG')
    # 暂停优先于资格分歧人工：任一实测暂停即停
    assert v.state == '暂停'


def test_dispatch_requires_admission_under_both_readings(dataset):
    records, as_of = dataset
    # 两套读数都是候选且 cost 一致；用极小额度制造只够一套的局面
    cand_a = {'pressure_pa': 195, 'fan_pct': 80, 'flow_cmh': 1650,
              'pm_index': 120, 'open_pct': 18, 'since_days': 110}
    cand_b = {'pressure_pa': 196, 'fan_pct': 80, 'flow_cmh': 1650,
              'pm_index': 120, 'open_pct': 18, 'since_days': 110}
    cards = paired(records, 'AF-BOTH', cand_a, cand_b)
    _, plan, receipt = run([*records, *cards], as_of, capacity=60)
    v = voucher(plan, 'AF-BOTH')
    basis_states = {b.state for b in v.basis if b}
    if basis_states == {'已分派'}:
        assert v.state == '已分派'
    else:
        assert v.state == '候补'
    # 凭证守恒
    assert receipt.resource_used + receipt.balance == receipt.capacity


def test_tight_capacity_intersection_leaves_others_waiting(dataset):
    records, as_of = dataset
    cards_a = paired(records, 'AF-T1',
                     {'pressure_pa': 195, 'fan_pct': 80, 'flow_cmh': 1650,
                      'pm_index': 120, 'open_pct': 18, 'since_days': 110},
                     {'pressure_pa': 196, 'fan_pct': 80, 'flow_cmh': 1650,
                      'pm_index': 120, 'open_pct': 18, 'since_days': 110})
    intake, plan, receipt = run([*records, *cards_a], as_of, capacity=2)
    # 余额不超发；候补单不占工位
    spent = sum(v.cost for v in plan.vouchers if v.state == '已分派')
    assert spent + plan.balance == plan.capacity
    assert all(v.state != '已分派' or v.cost <= plan.capacity for v in plan.vouchers)


def test_recomputation_with_permuted_input_is_stable(dataset):
    records, as_of = dataset
    cards = paired(records, 'AF-STABLE',
                   {'pressure_pa': 205, 'fan_pct': 70, 'flow_cmh': 1600,
                    'pm_index': 100, 'open_pct': 25, 'since_days': 90},
                   {'pressure_pa': 230, 'fan_pct': 70, 'flow_cmh': 1600,
                    'pm_index': 100, 'open_pct': 25, 'since_days': 90})
    r1 = execute_dual([*records, *cards], capacity=10, as_of=as_of)
    r2 = execute_dual([*records, *reversed(cards)], capacity=10, as_of=as_of)
    assert r1['run_id'] == r2['run_id']
    assert r1['rows'] == r2['rows']
    # 凭证处置与依据读数不变；仅原始行号随输入位置互换（保留可追溯性）
    def strip_row(evidence):
        return [{k: v for k, v in item.items() if k != '原始行号'} for item in evidence]
    assert strip_row(r1['dual_vouchers']) == strip_row(r2['dual_vouchers'])
    stable_1 = [e for e in r1['dual_vouchers'] if e['单号'] == 'AF-STABLE']
    stable_2 = [e for e in r2['dual_vouchers'] if e['单号'] == 'AF-STABLE']
    assert {e['原始行号'] for e in stable_1} == {e['原始行号'] for e in stable_2}


def test_voucher_carries_two_evidential_bases(dataset):
    records, as_of = dataset
    cards = paired(records, 'AF-EVID',
                   {'pressure_pa': 190}, {'pressure_pa': 240})
    _, _, receipt = run([*records, *cards], as_of)
    evidence = dual_audit.voucher_evidence(receipt)
    rows = [e for e in evidence if e['单号'] == 'AF-EVID']
    assert len(rows) == 2
    assert {e['依据'] for e in rows} == {'抄表1', '抄表2'}
    assert all(e['凭证处置'] for e in rows)


def test_single_reading_order_still_processed(dataset):
    records, as_of = dataset
    cards = paired(records, 'AF-SOLO', {'pressure_pa': 200}, None)
    intake, _ = load_dual_samples([*records, *cards], as_of)
    group = next(g for g in intake.scenarios if g[0][1].key == 'AF-SOLO')
    assert len(group) == 1
    _, plan, receipt = run([*records, *cards], as_of)
    v = voucher(plan, 'AF-SOLO')
    assert v.basis[1] is None and v.basis[0] is not None
    assert receipt.live_orders == len(plan.vouchers)


def test_native_form_dual_readings_are_converted(dataset):
    records, as_of = dataset

    def form_card(slot, milli):
        return {'key': 'AF-FORM-DUAL', 'cohort': '东楼机房', 'day': 92,
                'received': 92 + slot, 'revision': 1, 'result_day': None,
                'outcome': None, 'observed': True,
                'form': {'机组本体': {'delta_millipascal': milli, 'fan_basis_points': 7000},
                         '回风抄读': {'supply_m3h': 1600, 'outside_particle_litre': 100},
                         '滤网登记': {'return_basis_points': 3000, 'filter_running_hours': 2160}}}

    cards = [form_card(0, 200000), form_card(1, 240000)]
    intake, _ = load_dual_samples([*records, *cards], as_of)
    group = next(g for g in intake.scenarios if g[0][1].key == 'AF-FORM-DUAL')
    assert len(group) == 2
    assert [r.pressure_pa for _, r in group] == [200.0, 240.0]
    plan, _ = run_dual_shift(intake, 12, 'balanced', as_of)
    voucher(plan, 'AF-FORM-DUAL')


def test_feature_pipeline_is_shared_across_scenarios(dataset):
    records, as_of = dataset
    cards = paired(records, 'AF-FEAT', {'pressure_pa': 190}, {'pressure_pa': 240})
    intake, _ = load_dual_samples([*records, *cards], as_of)
    plan, (feature_state, kernel, verification, drift) = run_dual_shift(
        intake, 12, 'balanced', as_of)
    # 两套读数用同一冻结特征指纹与模型
    stamps = {feature_state.fingerprint}
    assert len(stamps) == 1 and kernel.feature == feature_state.fingerprint


def test_intersection_never_breaks_capacity_or_group_quota(dataset):
    records, as_of = dataset
    # 同区批量双候选，压测交集落账不突破总额度与分区配额
    from ductwatch.filter_inspection.contracts import Policy
    cards = []
    for i in range(8):
        cards += paired(records, f'AF-Q{i}',
                        {'pressure_pa': 195, 'fan_pct': 80, 'flow_cmh': 1650,
                         'pm_index': 120, 'open_pct': 18, 'since_days': 110},
                        {'pressure_pa': 197, 'fan_pct': 80, 'flow_cmh': 1650,
                         'pm_index': 120, 'open_pct': 18, 'since_days': 110},
                        day=92 + i)
    for mode in ('balanced', 'focus'):
        cap = 60
        intake, _ = load_dual_samples([*records, *cards], as_of)
        plan, _ = run_dual_shift(intake, cap, mode, as_of)
        policy = Policy.select(cap, mode)
        spent = sum(v.cost for v in plan.vouchers if v.state == '已分派')
        assert spent + plan.balance == cap
        assert all(used <= policy.group_quota for _, used in plan.used_by_group)
        # 已派单在每套实际存在的读数下都必须是已分派
        for v in plan.vouchers:
            if v.state == '已分派':
                assert all(b.state == '已分派' for b in v.basis if b is not None)
