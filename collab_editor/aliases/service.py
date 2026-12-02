"""化名服务编排层：整场裁定、并发订号、复算与展票发放。

签印是一整场原子裁定：先在 dry-run 里把所有实收认领过一遍凭据与上限，任一条
不过就整场拒签、不写册；全部通过才在锁内落册并签批次。真名与内柜编号只在
服务与内柜内部流转，展票只收范围本地代号与公开位置。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .cabinet import InnerCabinet
from .ledger import AllocationLedger, LedgerError
from .models import (
    ClaimRejected,
    ExhibitionScope,
    Receipt,
    ReceiptClaim,
    ScopeError,
)
from .ticket import PublicTicket, TicketAuthority, UnlinkabilityAuditor

SeatKey = Tuple[str, str]


class SigningError(PermissionError):
    """整场字幕不能签印，并给出逐条原因。"""

    def __init__(self, reason: str, rejections: Optional[List[Dict[str, str]]] = None):
        super().__init__(reason)
        self.reason = reason
        self.rejections = rejections or []


@dataclass
class SigningResult:
    batch_id: str
    scope_id: str
    show_id: str
    version: str
    accepted: bool
    tickets: List[PublicTicket] = field(default_factory=list)
    # 人 -> 代号；仅服务/柜内可见，不随展票出柜。
    alias_by_person: Dict[str, str] = field(default_factory=dict)
    usage_by_person: Dict[str, int] = field(default_factory=dict)
    rejections: List[Dict[str, str]] = field(default_factory=list)

    def ticket_dicts(self) -> List[Dict[str, Any]]:
        return [ticket.to_dict() for ticket in self.tickets]


class AliasService:
    def __init__(self, cabinet: InnerCabinet) -> None:
        self.cabinet = cabinet
        self._scopes: Dict[str, ExhibitionScope] = {}
        self._ledgers: Dict[str, AllocationLedger] = {}
        self._authorities: Dict[str, TicketAuthority] = {}
        self._lock = threading.RLock()
        # 已签批次留底，供事后复算与现场同批申请去重。
        self._results: Dict[Tuple[str, str], SigningResult] = {}

    # -- 范围登记：每个展览一套互不相通的册子、密钥 -----------------------

    def register_scope(
        self, scope: ExhibitionScope, scope_secret: str, volume_id: str = "V1"
    ) -> None:
        if scope.scope_id in self._scopes:
            raise ScopeError(f"范围已登记：{scope.scope_id}")
        if scope.scope_id not in self.cabinet.named_scopes:
            self.cabinet.name_scope(scope.scope_id, scope.label)
        self._scopes[scope.scope_id] = scope
        self._ledgers[scope.scope_id] = AllocationLedger(
            scope.scope_id, volume_id=volume_id
        )
        self._authorities[scope.scope_id] = TicketAuthority(
            scope.scope_id, scope_secret
        )

    def ledger(self, scope_id: str) -> AllocationLedger:
        return self._ledgers[scope_id]

    def authority(self, scope_id: str) -> TicketAuthority:
        return self._authorities[scope_id]

    # -- 代号池：本范围序列内生成，跨范围重名也互不相通 -------------------

    @staticmethod
    def candidate_alias(scope_id: str, seq: int) -> str:
        return f"{scope_id}-A{seq:03d}"

    def _next_free_alias(
        self,
        scope_id: str,
        inner_person: str,
        taken: Optional[set] = None,
    ) -> str:
        """取一个本范围内既未被册子占用、也未在本批计划里分给他人的号。"""
        taken = taken or set()
        ledger = self._ledgers[scope_id]
        seq = len(ledger.active_aliases()) + 1
        while True:
            candidate = self.candidate_alias(scope_id, seq)
            owner = ledger.owner_of_alias(candidate)
            if (owner is None or owner == inner_person) and candidate not in taken:
                return candidate
            seq += 1

    # -- 整场签印 ---------------------------------------------------------

    def request_signing(
        self,
        *,
        scope_id: str,
        receipt: Receipt,
        version: str,
        batch_id: str,
        show_id: Optional[str] = None,
    ) -> SigningResult:
        """同一批同时申请：并发调用以同一 batch_id 串行化，不重复占号。"""
        if scope_id not in self._scopes:
            raise ScopeError(f"未登记范围：{scope_id}")
        scope = self._scopes[scope_id]
        ledger = self._ledgers[scope_id]
        show_id = show_id or receipt.show_id
        claims = receipt.for_version(version)
        if not claims:
            raise ClaimRejected(f"实收凭据中没有版本 {version} 的认领位置")

        with self._lock:
            # 同批重复申请：直接返回已封存结果，不再占用新代号。
            cached = self._results.get((scope_id, batch_id))
            if cached is not None:
                return cached
            if ledger.is_signed(batch_id) or ledger.is_withdrawn(batch_id):
                raise LedgerError(f"批次已有终局状态，不能重开：{batch_id}")

            plan, rejections = self._dry_run(
                scope=scope, claims=claims, batch_id=batch_id
            )
            if rejections:
                return SigningResult(
                    batch_id=batch_id,
                    scope_id=scope_id,
                    show_id=show_id,
                    version=version,
                    accepted=False,
                    rejections=rejections,
                )

            # 全部通过：锁内落册（结构性占用冲突在此最后一道拦截）。
            tickets: List[PublicTicket] = []
            alias_by_person: Dict[str, str] = {}
            try:
                for inner_person, spec in plan.items():
                    fixed = spec["alias"] in scope.fixed_aliases.values()
                    ledger.allocate(
                        batch_id=batch_id,
                        show_id=show_id,
                        version=version,
                        inner_person=inner_person,
                        alias=spec["alias"],
                        seat_keys=spec["seat_keys"],
                        locations=spec["locations"],
                        fixed=fixed,
                    )
                    alias_by_person[inner_person] = spec["alias"]
                    tickets.append(
                        self._authorities[scope_id].issue(
                            exhibition_label=scope.label,
                            alias=spec["alias"],
                            locations=spec["locations"],
                        )
                    )
                ledger.sign_batch(batch_id)
            except LedgerError as exc:
                # 锁内冲突（理论上 dry-run 已排除）：整场不签。
                return SigningResult(
                    batch_id=batch_id,
                    scope_id=scope_id,
                    show_id=show_id,
                    version=version,
                    accepted=False,
                    rejections=[{"rule": "ledger-conflict", "detail": str(exc)}],
                )

            result = SigningResult(
                batch_id=batch_id,
                scope_id=scope_id,
                show_id=show_id,
                version=version,
                accepted=True,
                tickets=tickets,
                alias_by_person=alias_by_person,
                usage_by_person={
                    person: len(ledger.batch_aliases(batch_id).get(person, []))
                    for person in plan
                },
            )
            self._results[(scope_id, batch_id)] = result
            return result

    def _dry_run(
        self, *, scope: ExhibitionScope, claims: List[ReceiptClaim], batch_id: str
    ) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, str]]]:
        """把整场认领过一遍凭据、对照许可、固定化名与上限，不落册。"""
        ledger = self._ledgers[scope.scope_id]
        rejections: List[Dict[str, str]] = []
        # 人 -> 其在本版凭据里的全部席号与位置。
        grouped: Dict[str, Dict[str, Any]] = {}

        for claim in claims:
            seat_key = (claim.station, claim.seat_ref)
            try:
                inner_person = self.cabinet.owner_of(claim.station, claim.seat_ref)
            except ClaimRejected as exc:
                rejections.append(
                    {
                        "rule": "no-inner-owner",
                        "seat": f"{claim.station}/{claim.seat_ref}",
                        "detail": str(exc),
                    }
                )
                continue
            bucket = grouped.setdefault(
                inner_person, {"seat_keys": [], "locations": []}
            )
            if seat_key not in bucket["seat_keys"]:
                bucket["seat_keys"].append(seat_key)
            bucket["locations"].append(claim.location)

        # 跨席并号：两边凭据都须许可本范围对照，且确属同一人。
        for inner_person, bucket in grouped.items():
            if len(bucket["seat_keys"]) > 1:
                shared_owner = self.cabinet.can_share_alias(
                    bucket["seat_keys"], scope.scope_id
                )
                if shared_owner != inner_person:
                    rejections.append(
                        {
                            "rule": "crosscheck-not-permitted",
                            "person": inner_person,
                            "seats": ", ".join(
                                f"{station}/{seat}"
                                for station, seat in bucket["seat_keys"]
                            ),
                            "detail": "并非两边说者凭据都许可本范围对照，"
                            "不能在本范围给同一化名",
                        }
                    )

        # 选代号：先固定/既有占用，再从本范围池补新号；同时裁定上限。
        plan: Dict[str, Dict[str, Any]] = {}
        proposed_aliases: Dict[str, str] = {}
        for inner_person, bucket in grouped.items():
            fixed = scope.fixed_alias_for(inner_person)
            existing = self._alias_already_held(ledger, inner_person)
            if fixed is not None:
                owner = ledger.owner_of_alias(fixed)
                if owner is not None and owner != inner_person:
                    rejections.append(
                        {
                            "rule": "fixed-alias-taken-by-other",
                            "person": inner_person,
                            "alias": fixed,
                            "detail": "保留化名已被另一独立说者的封存许可占用，"
                            "只追加的分配册不得改派",
                        }
                    )
                    continue
                alias = fixed
            elif existing is not None:
                alias = existing
            else:
                alias = self._next_free_alias(
                    scope.scope_id,
                    inner_person,
                    taken=set(proposed_aliases.values()),
                )
            proposed_aliases[inner_person] = alias
            plan[inner_person] = {
                "alias": alias,
                "seat_keys": bucket["seat_keys"],
                "locations": bucket["locations"],
            }

        # 每位说者本范围代号占用上限（含历史有效占用 + 本批新占用）。
        for inner_person, spec in plan.items():
            held = set(ledger.batch_aliases(batch_id).get(inner_person, []))
            active_held = {
                alias
                for alias, owner in ledger.active_aliases().items()
                if owner == inner_person
            }
            total = len(active_held | held | {spec["alias"]})
            if total > scope.reserved_per_speaker:
                rejections.append(
                    {
                        "rule": "per-speaker-cap",
                        "person": inner_person,
                        "alias": spec["alias"],
                        "detail": (
                            f"本范围每人限 {scope.reserved_per_speaker} 个代号，"
                            f"该说者将占 {total} 个"
                        ),
                    }
                )

        # 整场代号总数上限（借展方本批占用上限）：只数本批将占用的不同代号，
        # 不同说者须各占一号，不能因代号被占用而并成一位。
        if scope.batch_cap is not None and plan:
            distinct_in_batch = {spec["alias"] for spec in plan.values()}
            if len(distinct_in_batch) > scope.batch_cap:
                rejections.append(
                    {
                        "rule": "batch-cap",
                        "detail": (
                            f"本批需 {len(distinct_in_batch)} 个不同代号，"
                            f"超过本批占用上限 {scope.batch_cap}，整场字幕不能印"
                        ),
                    }
                )

        # 不同说者绝不能并成同一代号。
        seen: Dict[str, str] = {}
        for inner_person, spec in plan.items():
            alias = spec["alias"]
            if alias in seen and seen[alias] != inner_person:
                rejections.append(
                    {
                        "rule": "distinct-speakers-merged",
                        "alias": alias,
                        "detail": "不能因同一代号被实际占用而把两位说者并成一位",
                    }
                )
            seen[alias] = inner_person

        return plan, rejections

    @staticmethod
    def _alias_already_held(
        ledger: AllocationLedger, inner_person: str
    ) -> Optional[str]:
        """该说者在本范围已有效持有的代号；有则沿用，不新占号。"""
        for alias, owner in ledger.active_aliases().items():
            if owner == inner_person:
                return alias
        return None

    # -- 预留与撤回 -------------------------------------------------------

    def reserve_opening(
        self, scope_id: str, batch_id: str, inner_person: str, reservation_id: str
    ) -> str:
        """临近开幕预留用量：先取号再以预留条占用，仍受改派禁令保护。"""
        with self._lock:
            ledger = self._ledgers[scope_id]
            alias = self._next_free_alias(scope_id, inner_person)
            ledger.reserve(batch_id, inner_person, alias, reservation_id)
            return alias

    def withdraw(self, scope_id: str, batch_id: str) -> None:
        with self._lock:
            self._ledgers[scope_id].withdraw_pending(batch_id)
            self._results.pop((scope_id, batch_id), None)

    # -- 复算与封存 -------------------------------------------------------

    def recompute(
        self, scope_id: str, receipt: Receipt, version: str, batch_id: str
    ) -> SigningResult:
        """对已签旧版或待签版做事后复算，不改动任何已封存记录。"""
        scope = self._scopes[scope_id]
        ledger = self._ledgers[scope_id]
        cached = self._results.get((scope_id, batch_id))
        if cached is not None:
            return cached
        claims = receipt.for_version(version)
        plan, rejections = self._dry_run(
            scope=scope, claims=claims, batch_id=batch_id
        )
        return SigningResult(
            batch_id=batch_id,
            scope_id=scope_id,
            show_id=receipt.show_id,
            version=version,
            accepted=not rejections and ledger.is_signed(batch_id),
            alias_by_person={person: spec["alias"] for person, spec in plan.items()},
            rejections=rejections,
        )

    def rotate_volume(self, scope_id: str, reason: str) -> str:
        """换届封存当前卷并开新卷；老卷哈希链保留，老签仍可追查验证。"""
        with self._lock:
            return self._ledgers[scope_id].seal_volume(reason)

    def verify_history(self, scope_id: str) -> List[Dict[str, Any]]:
        return self._ledgers[scope_id].verify_chain()

    def audit_unlinkability(
        self, tickets_by_scope: Dict[str, List[PublicTicket]]
    ) -> List[Dict[str, str]]:
        return UnlinkabilityAuditor().audit(tickets_by_scope)
