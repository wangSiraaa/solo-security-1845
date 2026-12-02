"""内柜：真实说者、合成编号与对照许可的唯一持有处。

内柜数据是最高密级，只在化名签印过程中于柜内参与判断，绝不序列化进展票或
对外凭据。判断“同一人”“两方均准对照”都在这里完成，外部模块只拿到布尔结论。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Tuple

from .models import ClaimRejected

SeatKey = Tuple[str, str]


@dataclass
class PersonRecord:
    inner_person: str
    real_name: str
    composite_id: str                 # 内柜合成编号，例如 "IC-0007"
    seats: List[SeatKey] = field(default_factory=list)


class InnerCabinet:
    """只追加登记的内柜。同一人可拥有多个字幕席编号。"""

    def __init__(self) -> None:
        self._persons: Dict[str, PersonRecord] = {}
        self._seat_owner: Dict[SeatKey, str] = {}
        # 每张席号凭据各自许可在哪些展览范围做对照。
        self._credential_scopes: Dict[SeatKey, FrozenSet[str]] = {}
        # 可对照的具名展览范围：scope_id -> 展示名。
        self.named_scopes: Dict[str, str] = {}

    # -- 登记 -------------------------------------------------------------

    def register_person(
        self, inner_person: str, real_name: str, composite_id: str
    ) -> None:
        if inner_person in self._persons:
            raise ClaimRejected(f"说者已登记：{inner_person}")
        if any(p.composite_id == composite_id for p in self._persons.values()):
            raise ClaimRejected(f"合成编号重复：{composite_id}")
        self._persons[inner_person] = PersonRecord(
            inner_person=inner_person,
            real_name=real_name,
            composite_id=composite_id,
        )

    def register_seat(
        self, station: str, seat_ref: str, inner_person: str
    ) -> None:
        """把某字幕席编号归到一位真实说者名下（可多席归同一人）。"""
        if inner_person not in self._persons:
            raise ClaimRejected(f"未知说者：{inner_person}")
        key = (station, seat_ref)
        if key in self._seat_owner:
            raise ClaimRejected(f"席号已归属他人：{key}")
        self._seat_owner[key] = inner_person
        self._persons[inner_person].seats.append(key)

    def name_scope(self, scope_id: str, label: str) -> None:
        self.named_scopes[scope_id] = label

    def grant_credential(self, station: str, seat_ref: str, scope_id: str) -> None:
        """记录某席凭据许可在某展览范围做对照。"""
        key = (station, seat_ref)
        if key not in self._seat_owner:
            raise ClaimRejected(f"未登记席号，无法授权：{key}")
        current = set(self._credential_scopes.get(key, frozenset()))
        current.add(scope_id)
        self._credential_scopes[key] = frozenset(current)

    # -- 柜内查询（返回敏感数据的接口仅限柜内受信调用） -------------------

    def owner_of(self, station: str, seat_ref: str) -> str:
        key = (station, seat_ref)
        if key not in self._seat_owner:
            raise ClaimRejected(f"席号无内柜归属，不认领发言位置：{key}")
        return self._seat_owner[key]

    def real_name(self, inner_person: str) -> str:
        return self._persons[inner_person].real_name

    def composite_id(self, inner_person: str) -> str:
        return self._persons[inner_person].composite_id

    def seats_of(self, inner_person: str) -> List[SeatKey]:
        return list(self._persons[inner_person].seats)

    def permits_crosscheck(self, station: str, seat_ref: str, scope_id: str) -> bool:
        return scope_id in self._credential_scopes.get((station, seat_ref), frozenset())

    def can_share_alias(
        self, seat_keys: List[SeatKey], scope_id: str
    ) -> Optional[str]:
        """判断一组席号能否在该范围合并为同一人的同一化名。

        规则（题面）：来自不同字幕席的两组编号，只有两边的说者凭据都许可
        该展览的对照，才可在该范围给同一人的同一化名。返回该人内柜标识；
        不满足则返回 ``None``。
        """
        owners = {self.owner_of(station, seat) for station, seat in seat_keys}
        if len(owners) != 1:
            return None
        if any(
            not self.permits_crosscheck(station, seat, scope_id)
            for station, seat in seat_keys
        ):
            return None
        return next(iter(owners))

    def distinct_persons(self, seat_keys: List[SeatKey]) -> List[str]:
        return sorted({self.owner_of(station, seat) for station, seat in seat_keys})
