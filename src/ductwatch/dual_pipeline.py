from .ventilation_factors import service as feature_service
from .dual_readings import intake as dual_intake_service
from .dual_readings import service as dual_service
from .dual_readings import audit as dual_audit
from .pipeline import DISPLAY, MODULES, stage_at


def _voucher_row(voucher, feature_state):
    first = voucher.basis[0]
    second = voucher.basis[1]
    vector = feature_service.transform(_to_record(voucher, first), feature_state)
    return {
        'key': voucher.key, 'zone': voucher.cohort, 'state': voucher.state,
        'reason': voucher.reason, 'evidence': voucher.summary, 'cost': voucher.cost,
        'estimate': first.estimate,
        'interval': ('–' if first.lower is None else f'{first.lower:.2f}–{first.upper:.2f}'),
        'hits': sorted(set(first.rule_hits) | (set(second.rule_hits) if second else set())),
        'measurements': first.measurements, 'unmeasured': list(first.unmeasured),
        'missing': len(first.unmeasured), 'drivers': '双抄表并行场景',
        'dual': True, 'basis_count': 2 if second else 1,
        'basis': [_basis_card(index, verdict) for index, verdict in enumerate(voucher.basis)
                  if verdict is not None],
        'balance_after': voucher.balance_after,
        'operations': feature_service.business_factors(vector),
        'alternatives': [], 'joint_experiments': [],
    }


def _to_record(voucher, verdict):
    from .duct_checklists.contracts import DuctwatchRecord
    values = verdict.measurements
    return DuctwatchRecord(
        key=voucher.key, cohort=voucher.cohort, day=verdict.day,
        received=verdict.received, revision=verdict.revision, result_day=None,
        outcome=None, observed=True,
        pressure_pa=values['pressure_pa'], fan_pct=values['fan_pct'],
        flow_cmh=values['flow_cmh'], pm_index=values['pm_index'],
        open_pct=values['open_pct'], since_days=values['since_days'])


def _basis_card(index, verdict):
    return {'依据': f'抄表{index + 1}', '版次': verdict.revision, '工日': verdict.day,
            '到站日': verdict.received,
            '处置': verdict.state, '原因码': verdict.reason, '说明': verdict.summary,
            '估计': verdict.estimate, '工位需求': verdict.cost,
            '命中规则': list(verdict.rule_hits), '外推判读': verdict.domain_review,
            '量测': verdict.measurements, '缺测': list(verdict.unmeasured)}


def execute_dual(documents, capacity=12, mode='balanced', *, as_of=96):
    if type(as_of) is not int or not 91 <= as_of <= 3650:
        raise ValueError('截止日须为第 91 日至第 3650 日之间的整数')
    if not isinstance(documents, (list, tuple)) or not 1 <= len(documents) <= 2500:
        raise ValueError('单据批次须包含 1 到 2500 条记录')
    intake, historical_conflicts = dual_intake_service.load_dual_samples(documents, as_of)
    if not intake.scenarios:
        raise ValueError('当班窗口没有可用的双抄表单据')
    plan, frozen = dual_service.run_dual_shift(intake, capacity, mode, as_of)
    feature_state, kernel, verification, drift = frozen
    receipt = dual_audit.close_dual_batch(
        documents, intake, plan, feature_state.fingerprint, kernel.name, mode, historical_conflicts)

    rows = [_voucher_row(item, feature_state) for item in plan.vouchers]
    profile = dual_intake_service.dual_intake_profile(intake)
    state_counts = dict(receipt.states)
    overview = [
        {'label': '当班单号（双抄表）', 'value': receipt.live_orders},
        {'label': '双实测单号', 'value': receipt.dual_orders},
        {'label': '已分派', 'value': state_counts.get('已分派', 0)},
        {'label': '候补', 'value': state_counts.get('候补', 0)},
        {'label': '暂停及人工判读', 'value': state_counts.get('暂停', 0) + state_counts.get('人工判读', 0)},
        {'label': '工位结余', 'value': plan.balance},
    ]
    intake_stage = stage_at(
        0, f'接收 {intake.source_rows} 条，历史参训 {len(intake.histories)} 条，当班 {len(intake.scenarios)} 单',
        [{'单号': group[0][1].key, '工日': group[0][1].day, '抄表份数': len(group),
          '版次': '、'.join(str(r.revision) for _, r in group),
          '到站日': '、'.join(str(r.received) for _, r in group)} for group in intake.scenarios],
        [issue.evidence() for issue in intake.issues])
    if intake.dual_traces:
        intake_stage['records'].append({'双抄表留痕': len(intake.dual_traces),
                                        '说明': '第二份实测全部保留为并行场景，未隔离'})
    voucher_stage = stage_at(
        7, f'本班复标凭证 {receipt.stamp} · 两份依据可查 · 工位守恒',
        dual_audit.dual_ledger_evidence(receipt) + dual_audit.voucher_evidence(receipt), [])
    sections = [intake_stage] + [
        stage_at(i, MODULES[i][1], [], []) for i in range(1, 7)] + [voucher_stage]
    return {
        'capacity': capacity, 'mode': mode, 'as_of': as_of, 'dual_readings': True,
        'sample_hash': receipt.batch_hash, 'policy_hash': receipt.policy_hash,
        'feature_stamp': feature_state.fingerprint, 'model': kernel.name,
        'run_id': receipt.stamp, 'object_name': DISPLAY['object_name'],
        'unit': DISPLAY['unit'], 'sections': sections,
        'flow_counts': list(receipt.states), 'metrics': overview,
        'intake_profile': profile, 'rows': rows,
        'series': [{'label': row['key'], 'value': row['estimate'], 'state': row['state'],
                    'zone': row['zone'], 'upper': row['interval'], 'cost': row['cost']}
                   for row in sorted(rows, key=lambda r: r['key'])],
        'dual_vouchers': dual_audit.voucher_evidence(receipt),
        'measures': {'pressure_pa': ('滤网压差', 'Pa'), 'fan_pct': ('风机档位', '%'),
                     'flow_cmh': ('供风量', 'm³/h'), 'pm_index': ('外部颗粒计数', '个/L'),
                     'open_pct': ('回风阀开度', '%'), 'since_days': ('换网后使用', '天')},
    }
