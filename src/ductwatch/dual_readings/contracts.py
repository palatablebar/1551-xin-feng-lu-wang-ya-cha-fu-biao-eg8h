from dataclasses import dataclass

from ..duct_checklists.contracts import DuctwatchRecord, Issue


@dataclass(frozen=True, slots=True)
class DualIntake:
    """双抄表入站结果。

    histories 只含可进入训练/校准窗口的唯一单据（同版冲突的历史单被整体剔除）；
    scenarios 按单号保留当班单的一到两份实测，单实测场景只有一份依据；
    dual_traces 记录被保留的第二份实测行（可追溯，不算隔离）。
    """

    histories: tuple[DuctwatchRecord, ...]
    scenarios: tuple[tuple[DuctwatchRecord, ...], ...]
    issues: tuple[Issue, ...]
    source_rows: int
    dual_traces: tuple[Issue, ...] = ()

    def live_records(self):
        return tuple(reading for group in self.scenarios for reading in group)


@dataclass(frozen=True, slots=True)
class ScenarioVerdict:
    """单套读数下的预测与处置结论。"""

    source_row: int
    revision: int
    day: int
    received: int
    estimate: float
    lower: float | None
    upper: float | None
    cost: int
    state: str
    reason: str
    summary: str
    rule_hits: tuple[str, ...]
    measurements: dict
    unmeasured: tuple[str, ...]
    domain_review: bool


@dataclass(frozen=True, slots=True)
class DualVoucher:
    """本班复标凭证：单号最终处置及两份依据（单实测时第二份为 None）。"""

    key: str
    cohort: str
    state: str
    reason: str
    summary: str
    cost: int
    balance_after: int
    basis: tuple[ScenarioVerdict, ScenarioVerdict | None]


@dataclass(frozen=True, slots=True)
class DualPlan:
    vouchers: tuple[DualVoucher, ...]
    capacity: int
    balance: int
    used_by_group: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class DualReceipt:
    stamp: str
    batch_hash: str
    policy_hash: str
    raw: int
    isolated: int
    historical_conflicts: int
    live_orders: int
    dual_orders: int
    capacity: int
    resource_used: int
    balance: int
    states: tuple[tuple[str, int], ...]
    vouchers: tuple[DualVoucher, ...]

    def __post_init__(self):
        if self.capacity != self.resource_used + self.balance:
            raise ArithmeticError('双抄表凭证额度不平')
        if self.live_orders != sum(count for _, count in self.states):
            raise ArithmeticError('双抄表凭证单据数量不平')
