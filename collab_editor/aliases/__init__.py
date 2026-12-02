"""教案化名服务：三馆同台的逐展封存化名分配册。

信任边界：

- 字幕台（``receipts``）只持有对外送稿与场馆实收凭据，凭据里只有席号与
  合稿后仍可查的公开位置，不含真名。
- 内柜（``InnerCabinet``）单独持有真实说者、合成编号、席号归属与各展览的
  对照许可；其数据只能留在柜内，绝不出现在展票上。
- 每个展览范围（``ExhibitionScope``）各持一本只追加、带哈希链、可分卷封存
  的化名分配册；不同范围的册子互不相通。
- 对外只发放 :class:`~collab_editor.aliases.ticket.PublicTicket`，展票上没有
  真名、内柜合成编号或任何跨展稳定字段。
"""

from .models import (
    Receipt,
    ReceiptClaim,
    ExhibitionScope,
    ClaimRejected,
    ScopeError,
)
from .cabinet import InnerCabinet
from .ledger import AllocationLedger, LedgerError
from .service import AliasService, SigningResult, SigningError
from .ticket import PublicTicket, verify_ticket, UnlinkabilityAuditor
from .demo import build_scenario, run_demo

__all__ = [
    "Receipt",
    "ReceiptClaim",
    "ExhibitionScope",
    "ClaimRejected",
    "ScopeError",
    "InnerCabinet",
    "AllocationLedger",
    "LedgerError",
    "AliasService",
    "SigningResult",
    "SigningError",
    "PublicTicket",
    "verify_ticket",
    "UnlinkabilityAuditor",
    "build_scenario",
    "run_demo",
]
