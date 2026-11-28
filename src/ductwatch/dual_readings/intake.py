from collections import Counter

from ..duct_checklists.contracts import Issue, MeasureIssue
from ..duct_checklists.service import read_assay
from .contracts import DualIntake


def _validated(batch, as_of):
    """解析并按截止日过滤，返回 (按单号归集的记录, 行级问题)，顺序与入站一致。"""
    if type(as_of) is not int or as_of not in range(3651):
        raise ValueError('班表有效日应为 0–3650 之间的整数')
    grouped: dict[str, dict[int, object]] = {}
    issues = {}
    count = 0
    for count, row in enumerate(batch, 1):
        try:
            item = read_assay(row)
        except MeasureIssue as problem:
            name = row.get('key', '') if isinstance(row, dict) else ''
            issues[count] = Issue(count, str(name)[:64], problem.field, problem.code)
            continue
        if item.received <= as_of:
            grouped.setdefault(item.key, {})[count] = item
        else:
            issues[count] = Issue(count, item.key, 'received', 'AFTER_CUTOFF')
    return grouped, issues, count


def _latest_revision(pending):
    high = max(row.revision for row in pending.values())
    return {number: row for number, row in pending.items() if row.revision == high}


def load_dual_samples(batch, as_of):
    """双抄表入站。

    历史单（day < 88，当班窗口起点）若同版出现不同实测，整单所有版次隔离，
    不进入拟合与校准；当班单（day >= 88）同版两份实测全部保留为并行场景。
    单号内更旧的版次一律隔离，重复抄读保留先到的一份。
    """
    grouped, issues, count = _validated(batch, as_of)
    histories = []
    scenarios = []
    traces = []
    historical_conflicts = 0
    for ticket in sorted(grouped):
        pending = grouped[ticket]
        current = _latest_revision(pending)
        signatures = {row.signature() for row in current.values()}
        # 单号归属按最新版次所在窗口判定，避免旧版历史读数把当班单拖入训练
        is_live = min(row.day for row in current.values()) >= 88
        if is_live:
            keep = None if len(signatures) != 1 else min(current, key=lambda p: (current[p].received, p))
            if keep is not None:
                scenarios.append(((keep, current[keep]),))
            else:
                ordered = sorted(current, key=lambda p: (current[p].received, current[p].signature()))
                scenarios.append(tuple((source, current[source]) for source in ordered))
                for source in ordered:
                    traces.append(Issue(source, ticket, 'revision', 'DUAL_READING_KEPT'))
            for source in pending:
                if keep is not None and source == keep:
                    continue
                if source not in current:
                    issues[source] = Issue(source, ticket, 'revision', 'OLDER_REVISION')
                elif keep is None:
                    continue  # 第二份实测已记入 dual_traces
                else:
                    issues[source] = Issue(source, ticket, 'revision', 'REPEATED_REVISION')
            continue
        # 历史窗口：维持 TRAP-14，同版冲突的整单不参与训练和校准
        keep = None if len(signatures) != 1 else min(current, key=lambda p: (current[p].received, p))
        if keep is not None:
            histories.append(current[keep])
        else:
            historical_conflicts += 1
        for source in pending:
            if source == keep:
                continue
            reason = 'CONFLICTING_REVISION' if keep is None else 'REPEATED_REVISION' if source in current else 'OLDER_REVISION'
            issues[source] = Issue(source, ticket, 'revision', reason)
    histories.sort(key=lambda item: (item.day, item.key))
    scenarios.sort(key=lambda group: (group[0][1].day, group[0][1].key))
    return DualIntake(tuple(histories), tuple(scenarios),
                      tuple(issues[i] for i in sorted(issues)), count,
                      tuple(sorted(traces, key=lambda item: item.source_row))), historical_conflicts


def dual_intake_profile(intake):
    codes = Counter(issue.code for issue in intake.issues)
    return {'received': intake.source_rows,
            'history_retained': len(intake.histories),
            'live_orders': len(intake.scenarios),
            'dual_orders': sum(1 for group in intake.scenarios if len(group) == 2),
            'discarded': len(intake.issues), 'by_issue': dict(codes)}
