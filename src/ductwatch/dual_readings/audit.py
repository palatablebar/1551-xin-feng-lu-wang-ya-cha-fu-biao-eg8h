from collections import Counter
from hashlib import blake2s, sha256

from ..hvac_reconciliation.service import data_fingerprint, emit_bytes, policy_fingerprint
from .contracts import DualReceipt

DUAL_POLICY_VERSION = 'ductwatch.dual.20261128.v1'


def _basis_fingerprint(voucher):
    # 不含原始行号：换序重算时行号会变，但读数与处置不变
    payload = []
    for verdict in voucher.basis:
        if verdict is None:
            payload.append(None)
            continue
        payload.append((verdict.revision, verdict.received, verdict.estimate, verdict.cost,
                        verdict.state, verdict.reason, verdict.rule_hits,
                        verdict.measurements, verdict.unmeasured, verdict.domain_review))
    return sha256(emit_bytes(payload)).hexdigest()[:16]


def close_dual_batch(documents, intake, plan, feature_id, model_kind, mode, historical_conflicts):
    """签发本班复标凭证，凭证内含两份实测依据，换序重算指纹不变。"""
    origin = data_fingerprint(documents)
    policy = policy_fingerprint(plan.capacity, mode, feature_id, model_kind)
    states = tuple(sorted(Counter(v.state for v in plan.vouchers).items()))
    decision_rows = tuple((v.key, v.state, v.cost, v.reason, _basis_fingerprint(v))
                          for v in plan.vouchers)
    stamp = blake2s(emit_bytes((DUAL_POLICY_VERSION, origin, policy, decision_rows,
                                plan.balance, historical_conflicts)), digest_size=8).hexdigest()
    spent = sum(v.cost for v in plan.vouchers if v.state == '已分派')
    if spent + plan.balance != plan.capacity:
        raise ArithmeticError('双抄表工位余额不守恒')
    actual_groups = Counter()
    for v in plan.vouchers:
        if v.state == '已分派':
            actual_groups[v.cohort] += v.cost
    if tuple(sorted(actual_groups.items())) != plan.used_by_group:
        raise ArithmeticError('双抄表分区工位余额不一致')
    return DualReceipt(
        stamp=stamp, batch_hash=origin, policy_hash=policy, raw=intake.source_rows,
        isolated=len(intake.issues), historical_conflicts=historical_conflicts,
        live_orders=len(intake.scenarios),
        dual_orders=sum(1 for group in intake.scenarios if len(group) == 2),
        capacity=plan.capacity, resource_used=spent, balance=plan.balance,
        states=states, vouchers=plan.vouchers)


def voucher_evidence(receipt):
    """凭证可查两份依据：每个单号列出两套读数的处置与关键实测。"""
    rows = []
    for voucher in receipt.vouchers:
        for index, verdict in enumerate(voucher.basis):
            if verdict is None:
                continue
            rows.append({
                '单号': voucher.key, '作业区': voucher.cohort, '依据': f'抄表{index + 1}',
                '原始行号': verdict.source_row,
                '版次': verdict.revision, '工日': verdict.day, '到站日': verdict.received,
                '处置': verdict.state, '原因码': verdict.reason,
                '估计': verdict.estimate, '工位需求': verdict.cost,
                '命中规则': '、'.join(verdict.rule_hits) or '—',
                '外推判读': '是' if verdict.domain_review else '—',
                '滤网压差': verdict.measurements['pressure_pa'],
                '供风量': verdict.measurements['flow_cmh'],
                '风机档位': verdict.measurements['fan_pct'],
                '缺测': '、'.join(verdict.unmeasured) or '—',
                '凭证处置': voucher.state, '凭证原因': voucher.reason,
            })
    return rows


def dual_ledger_evidence(receipt):
    return [
        {'核对项': '原始记录', '数量': receipt.raw},
        {'核对项': '入站隔离', '数量': receipt.isolated},
        {'核对项': '历史冲突单（不参训）', '数量': receipt.historical_conflicts},
        {'核对项': '当班单号', '数量': receipt.live_orders},
        {'核对项': '双抄表单号', '数量': receipt.dual_orders},
        {'核对项': '已用工位', '数量': receipt.resource_used},
        {'核对项': '工位结余', '数量': receipt.balance},
    ]


def compare_dual(before, after):
    old = {v.key: (v.state, v.reason, v.cost) for v in before.vouchers}
    current = {v.key: (v.state, v.reason, v.cost) for v in after.vouchers}
    return {'新增': tuple(sorted(current.keys() - old.keys())),
            '移出': tuple(sorted(old.keys() - current.keys())),
            '变更': tuple(sorted(k for k in old.keys() & current.keys() if old[k] != current[k])),
            '策略变化': before.policy_hash != after.policy_hash,
            '样本变化': before.batch_hash != after.batch_hash}
