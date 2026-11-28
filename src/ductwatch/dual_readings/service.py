from dataclasses import replace

from ..pressure_epochs import service as window_service
from ..pressure_epochs.contracts import WindowRule
from ..ventilation_factors import service as feature_service
from ..ventilation_factors.contracts import RAW_KEYS
from ..flow_subspace import service as model_service
from ..fan_replay import service as calibration_service
from ..building_cohorts import service as monitor_service
from ..filter_inspection import service as dispatch_service
from ..filter_inspection.constraints import WorkOrder, apply_filter_inspection
from ..filter_inspection.contracts import Policy
from .contracts import DualPlan, DualVoucher, ScenarioVerdict

STATE_RANK = {'暂停': 0, '人工判读': 1, '候补': 2, '候选': 3, '已分派': 4, '观察': 5}
MERGE_REVIEW = 'SCENARIO_DIVERGED'
MANUAL_SUMMARY = '两份读数的复标资格或工位需求不一致，转人工判读'


def build_history_windows(histories, as_of):
    rule = replace(WindowRule.standard(allow_censor=False), as_of=as_of)
    windows = window_service.build_windows(histories, rule)
    # 双链路的当班单由场景容器单独承载，历史窗口只要求三段成熟数据
    if len(windows.train) < 16:
        raise ValueError('至少需要 16 条在拟合期内成熟的记录')
    if not windows.calibration:
        raise ValueError('校准期没有可用结果')
    if not windows.replay:
        raise ValueError('回放期没有可用结果')
    return windows, rule


def _scenario_vectors(scenarios, feature_state):
    """同一特征口径下分别转换每套实测；键加场景后缀避免单号冲突。"""
    vectors = []
    membership = []
    for group in scenarios:
        pair = []
        for slot, (source_row, record) in enumerate(group):
            vector = feature_service.transform(record, feature_state)
            tagged = replace(vector, key=f'{record.key}#A{slot}')
            vectors.append(tagged)
            pair.append((source_row, record, tagged, slot))
        membership.append(pair)
    return tuple(vectors), membership


def _verdict(source_row, record, assessment, domain_review, job):
    raw = assessment.raw
    measurements = dict(zip(RAW_KEYS, raw.input_values, strict=True))
    return ScenarioVerdict(
        source_row=source_row, revision=record.revision, day=record.day,
        received=record.received,
        estimate=job.estimate, lower=job.lower, upper=job.upper, cost=job.cost,
        state=job.state, reason=job.reason, summary=job.summary, rule_hits=job.rule_hits,
        measurements=measurements, unmeasured=raw.missing, domain_review=domain_review)


def _allocate_scenario(orders, attention, policy):
    """对一套读数下的全部单据执行既有 recommend 与派单约束，返回终态 Job 表。"""
    desk = dispatch_service.ShiftAllocation(policy)
    triaged = {}
    route = []
    for assessment in orders:
        job = dispatch_service.recommend(assessment, attention, policy)
        if job.key in triaged:
            raise ValueError('出现重复作业单据')
        triaged[job.key] = job
        if job.state == '候选':
            route.append(WorkOrder(job, assessment))

    def priority(order):
        risk = dispatch_service.dispatch_pressure(order.assessment.raw.input_values, order.job.estimate)
        band = dispatch_service.ventilation_rate(order.assessment.raw.input_values)
        return not order.job.rule_hits, -risk, band, order.job.cost, order.job.key

    apply_filter_inspection(sorted(route, key=priority), desk.approve, desk.wait)
    if len(desk.entries) != len(route):
        raise ArithmeticError('仍有未处理的候选')
    triaged.update(desk.entries)
    return triaged


def run_dual_shift(intake, capacity, mode, as_of, *, policy=None):
    windows, _ = build_history_windows(intake.histories, as_of)
    feature_state = feature_service.fit_features(windows.train)
    features = feature_service.transform_windows(windows, feature_state)
    kernel = model_service.fit_model(features.train, feature_state.fingerprint)
    calibration_scored = model_service.predict(kernel, features.calibration, feature_state.fingerprint)
    replay_scored = model_service.predict(kernel, features.replay, feature_state.fingerprint)
    verification = calibration_service.prepare_verification(calibration_scored)
    calibration_service.validate_predictions(replay_scored, verification)
    selected_policy = policy or Policy.select(capacity, mode)

    vectors, membership = _scenario_vectors(intake.scenarios, feature_state)
    scored = model_service.predict(kernel, vectors, feature_state.fingerprint)
    checked = {item.raw.key: item for item in
               calibration_service.validate_predictions(scored, verification)}
    baseline = monitor_service.fit_baseline(features.train, feature_state.fingerprint)
    drift = monitor_service.scan_current(baseline, vectors, feature_state.fingerprint)
    attention = frozenset(drift.domain)

    # 每套读数各自走一遍完整规则与派单，互不共享额度（最终按交集落账）
    per_slot = {}
    raw_verdicts = {}
    for slot in (0, 1):
        orders = []
        for pair in membership:
            if slot >= len(pair):
                continue
            _, record, vector, _ = pair[slot]
            orders.append(checked[vector.key])
        jobs = _allocate_scenario(orders, attention, selected_policy)
        per_slot[slot] = jobs
        for pair in membership:
            if slot >= len(pair):
                continue
            source_row, record, vector, _ = pair[slot]
            raw_verdicts[(record.key, slot)] = _verdict(
                source_row, record, checked[vector.key], vector.key in attention, jobs[vector.key])

    plan = _merge(membership, per_slot, raw_verdicts, selected_policy)
    return plan, (feature_state, kernel, verification, drift)


def _merge(membership, per_slot, raw_verdicts, policy):
    vouchers = []
    balance = policy.capacity
    used = {}
    states = {}
    for pair in membership:
        key = pair[0][1].key
        cohort = pair[0][1].cohort
        first = per_slot[0][f'{key}#A0']
        second = per_slot[1][f'{key}#A1'] if len(pair) == 2 else None
        basis = tuple(raw_verdicts[(key, slot)] for slot in range(len(pair)))
        state, reason, summary, cost = _merged_decision(first, second)
        if state == '已分派':
            balance -= cost
            used[cohort] = used.get(cohort, 0) + cost
        states[state] = states.get(state, 0) + 1
        vouchers.append(DualVoucher(key, cohort, state, reason, summary, cost, balance,
                                    (basis[0], basis[1] if len(basis) == 2 else None)))
    vouchers.sort(key=lambda v: (STATE_RANK[v.state], v.key))
    return DualPlan(tuple(vouchers), policy.capacity, balance, tuple(sorted(used.items())))


def _eligibility(job):
    if job.state in ('暂停', '人工判读'):
        return 'blocked'
    if job.state in ('候选', '候补', '已分派'):
        return 'candidate'
    return 'observe'


def _merged_decision(first, second):
    if second is None:
        return first.state, first.reason, first.summary, first.cost
    # 任一实测触发暂停即停
    if first.state == '暂停' or second.state == '暂停':
        hard = first if first.state == '暂停' else second
        return '暂停', hard.reason, hard.summary, hard.cost
    # 复标资格或工位需求不一致 -> 人工
    if first.cost != second.cost or _eligibility(first) != _eligibility(second):
        return '人工判读', MERGE_REVIEW, MANUAL_SUMMARY, first.cost
    # 两套读数下都排上才派，其余候补
    if first.state == '已分派' and second.state == '已分派':
        return '已分派', first.reason, first.summary, first.cost
    if _eligibility(first) == 'candidate':
        waiting = first if first.state in ('候选', '候补') else second
        return '候补', waiting.reason, '仅一套读数排入工位，留作候补', first.cost
    return first.state, first.reason, first.summary, first.cost
