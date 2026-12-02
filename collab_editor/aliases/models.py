"""化名服务的领域模型与异常。

这里刻意只放可在边界两侧描述的数据结构。席号（如 ``甲站/X``）是字幕台对外
凭据上的公开标识；说者真实身份与合成编号不放进这些结构，而由内柜另持。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


class ScopeError(ValueError):
    """展览范围或席号登记不合法。"""


class ClaimRejected(PermissionError):
    """一条实收认领因凭据或许可不足被拒，整场字幕不得签印。"""


# --- 字幕台侧：对外送稿与场馆实收凭据 ------------------------------------

@dataclass(frozen=True)
class ReceiptClaim:
    """场馆真实收下的一条字幕认领。

    只记录“哪个席的发言位置被哪个场馆收下”，不记录说者是谁。
    ``location`` 是合稿以后仍能定位的稳定公开位置（如合稿锚点 + 段号）。
    """

    station: str            # 字幕席，例如 "甲站"
    seat_ref: str           # 该席编号，例如 "X"
    location: str           # 合稿后可查的稳定位置，例如 "A1#p2"
    version: str            # 实收版本，例如 "v1"


@dataclass
class Receipt:
    """一场字幕对外送稿后、场馆方实收凭据的集合。

    同一场可先后有多个实收版本；新版本替换后段发言时，旧版仍留档供复算。
    只有出现在实收凭据里的认领位置才有资格进入化名服务。
    """

    show_id: str
    claims: List[ReceiptClaim] = field(default_factory=list)

    def add(self, claim: ReceiptClaim) -> None:
        self.claims.append(claim)

    def for_version(self, version: str) -> List[ReceiptClaim]:
        return [claim for claim in self.claims if claim.version == version]

    def seat_key(self, claim: ReceiptClaim) -> Tuple[str, str]:
        return claim.station, claim.seat_ref


# --- 展览范围 -------------------------------------------------------------

@dataclass
class ExhibitionScope:
    """一个展览范围（如“春展”“秋展”），各范围互不相通。

    ``reserved_per_speaker`` 是借展方为本批设定的“每位说者本范围最多占用
    代号数”，题面里馆甲对该人即保留化名 M 且只许占一个代号。
    """

    scope_id: str
    label: str
    reserved_per_speaker: int = 1
    # 本范围不可变动的在用化名：inner_person -> 固定代号。
    fixed_aliases: Dict[str, str] = field(default_factory=dict)
    # 本批代号占用上限（整场可签发的不同代号总数）。None 表示不限。
    batch_cap: Optional[int] = None

    def fixed_alias_for(self, inner_person: str) -> Optional[str]:
        return self.fixed_aliases.get(inner_person)
