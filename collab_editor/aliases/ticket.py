"""对外展票与跨展不可关联性。

展票是化名服务唯一可出柜的制品。它只携带：范围展示名、范围本地代号、合稿
位置、票号与本范围密钥算出的 HMAC。真名、内柜合成编号、跨展稳定字段一律不
出现；票号由各范围独立密钥生成，不同范围即使同人也得到互不相通的代号与票。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence

TICKET_SCHEMA = "alias-public-ticket/v1"


def _ticket_nonce() -> str:
    return secrets.token_hex(16)


def _scope_key(scope_secret: str, scope_id: str) -> bytes:
    """范围专用密钥：从柜内根秘密按范围隔离派生，跨范围不可互相推算。"""
    return hashlib.sha256(
        b"alias-scope-key|" + scope_id.encode("utf-8") + b"|"
        + scope_secret.encode("utf-8")
    ).digest()


def _ticket_mac(key: bytes, body: Dict[str, Any]) -> str:
    encoded = _canonical(body).encode("utf-8")
    return hmac.new(key, encoded, hashlib.sha256).hexdigest()


def _canonical(body: Dict[str, Any]) -> str:
    import json

    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class PublicTicket:
    schema: str
    scope_id: str
    exhibition_label: str
    alias: str
    locations: List[str]
    ticket_id: str
    mac: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "scope_id": self.scope_id,
            "exhibition_label": self.exhibition_label,
            "alias": self.alias,
            "locations": list(self.locations),
            "ticket_id": self.ticket_id,
            "mac": self.mac,
        }

    def authenticated_body(self) -> Dict[str, Any]:
        """去掉 HMAC 后参与验签的票体。"""
        body = self.to_dict()
        body.pop("mac", None)
        return body


class TicketAuthority:
    """持有某范围根秘密、负责签发与验票；不同范围各自实例化、密钥隔离。"""

    def __init__(self, scope_id: str, scope_secret: str) -> None:
        self.scope_id = scope_id
        self._key = _scope_key(scope_secret, scope_id)

    def issue(
        self, exhibition_label: str, alias: str, locations: Sequence[str]
    ) -> PublicTicket:
        body = {
            "schema": TICKET_SCHEMA,
            "scope_id": self.scope_id,
            "exhibition_label": exhibition_label,
            "alias": alias,
            "locations": list(locations),
            "ticket_id": _ticket_nonce(),
        }
        return PublicTicket(mac=_ticket_mac(self._key, body), **body)

    def verify(self, ticket: PublicTicket) -> bool:
        if ticket.scope_id != self.scope_id:
            return False
        expected = _ticket_mac(self._key, ticket.authenticated_body())
        return hmac.compare_digest(expected, ticket.mac)


def verify_ticket(
    ticket: PublicTicket, authorities: Sequence[TicketAuthority]
) -> bool:
    """用范围对应的权威密钥验票；密钥不跨范围通用。"""
    for authority in authorities:
        if authority.scope_id == ticket.scope_id:
            return authority.verify(ticket)
    return False


@dataclass
class UnlinkabilityAuditor:
    """检查不同展览的公开票是否留下跨展对应。

    代号（alias）是**范围本地命名空间**：两本互不相通的目录允许字面撞同一个
    代号（“别馆目录撞字”），离开范围它并不指向同一个人，因此跨展字面相等
    不算关联。真正能让持票人“运行同一字段即指认同一人”的是：

    - 随机票号在不同范围重复出现（票号本应全局唯一、不可复现）；
    - 票体序列化文本里混进内柜合成编号等敏感标记。

    ``PublicTicket`` 是固定字段的不可变结构，物理上带不进额外键；这里再对
    序列化文本做一次标记扫描，作为深度防御。

    注意：展票不承诺消除公开讲话内容自带的线索（声线、措辞、内容本身）。
    """

    findings: List[Dict[str, str]] = field(default_factory=list)

    # 与全局 privacy 扫描一致的内柜敏感标记。
    SENSITIVE_MARKERS = ("IC-", "inner_person", "real_name", "composite_id")

    def audit(self, tickets_by_scope: Dict[str, List[PublicTicket]]) -> List[Dict[str, str]]:
        # 1) 票号全局唯一性：跨范围重复即可被同一字段指认。
        seen_ids: Dict[str, str] = {}
        for scope_id, tickets in tickets_by_scope.items():
            for ticket in tickets:
                if ticket.ticket_id in seen_ids and seen_ids[ticket.ticket_id] != scope_id:
                    self.findings.append(
                        {
                            "scopes": f"{seen_ids[ticket.ticket_id]} <-> {scope_id}",
                            "field": "ticket_id",
                            "shared": [ticket.ticket_id],
                            "reason": "票号跨范围重复，持票人可据此跨展指认同一人",
                        }
                    )
                seen_ids.setdefault(ticket.ticket_id, scope_id)

        # 2) 序列化文本的敏感标记深度防御扫描。
        for scope_id, tickets in tickets_by_scope.items():
            for ticket in tickets:
                blob = json.dumps(ticket.to_dict(), ensure_ascii=False)
                for marker in self.SENSITIVE_MARKERS:
                    if marker in blob:
                        self.findings.append(
                            {
                                "scopes": scope_id,
                                "field": marker,
                                "reason": "展票序列化文本出现内柜敏感标记",
                            }
                        )
        return self.findings

    def assert_unlinkable(self, tickets_by_scope: Dict[str, List[PublicTicket]]) -> None:
        findings = self.audit(tickets_by_scope)
        if findings:
            raise AssertionError(f"发现跨展可关联字段：{findings}")
