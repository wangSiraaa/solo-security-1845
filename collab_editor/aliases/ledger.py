"""逐展封存的化名分配册。

每个展览范围一本独立册子，不同范围互不相通。册子只追加、不可改派，并以
SHA-256 哈希链逐条相扣；开幕前可预留用量，临近换届可分卷封存，老卷保留可
继续核验。结构性硬约束（代号一旦归属某人就永不能改派给另一人）在本册内
强制，业务性的上限与许可由服务层在调用前裁定。
"""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

GENESIS_HASH = "0" * 64


class LedgerError(PermissionError):
    """违反分配册结构性约束（占用冲突、批次状态错误、哈希链被破坏等）。"""


@dataclass
class LedgerEntry:
    index: int
    volume_id: str
    kind: str                       # reserve / allocate / sign / withdraw / seal
    payload: Dict[str, Any]
    prev_hash: str
    entry_hash: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "volume_id": self.volume_id,
            "kind": self.kind,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
        }


def _digest(prev_hash: str, kind: str, payload: Dict[str, Any]) -> str:
    body = json.dumps(
        {"kind": kind, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(prev_hash.encode("ascii") + body).hexdigest()


@dataclass
class _Volume:
    volume_id: str
    predecessor_seal: str
    entries: List[LedgerEntry] = field(default_factory=list)
    sealed: bool = False
    seal_entry: Optional[LedgerEntry] = None


class AllocationLedger:
    """某一展览范围的只追加化名分配册。"""

    def __init__(self, scope_id: str, volume_id: str = "V1") -> None:
        self.scope_id = scope_id
        self._lock = threading.RLock()
        self._volumes: List[_Volume] = [_Volume(volume_id, GENESIS_HASH)]
        self._next_index = 1
        # 批次生命周期：pending -> signed；pending 可 withdraw。
        self._batch_state: Dict[str, str] = {}

    # -- 追加与哈希链 -----------------------------------------------------

    def _append(self, kind: str, payload: Dict[str, Any]) -> LedgerEntry:
        volume = self._volumes[-1]
        if volume.sealed:
            raise LedgerError("当前卷已封存，须开新卷才能追加")
        prev_hash = (
            volume.entries[-1].entry_hash
            if volume.entries
            else volume.predecessor_seal
        )
        entry = LedgerEntry(
            index=self._next_index,
            volume_id=volume.volume_id,
            kind=kind,
            payload=payload,
            prev_hash=prev_hash,
            entry_hash=_digest(prev_hash, kind, payload),
        )
        volume.entries.append(entry)
        self._next_index += 1
        return entry

    # -- 状态查询（重放链上有效记录） -------------------------------------

    def _is_active_batch(self, batch_id: str) -> bool:
        return (
            batch_id in self._batch_state
            and self._batch_state[batch_id] != "withdrawn"
        )

    def is_signed(self, batch_id: str) -> bool:
        return self._batch_state.get(batch_id) == "signed"

    def is_withdrawn(self, batch_id: str) -> bool:
        return self._batch_state.get(batch_id) == "withdrawn"

    def _iter_active_entries(self) -> List[LedgerEntry]:
        out: List[LedgerEntry] = []
        for volume in self._volumes:
            for entry in volume.entries:
                if entry.kind in ("reserve", "allocate"):
                    if self._is_active_batch(entry.payload["batch_id"]):
                        out.append(entry)
        return out

    def owner_of_alias(self, alias: str) -> Optional[str]:
        """代号在本范围的永久归属；改派他人即结构性违规。"""
        for entry in self._iter_active_entries():
            if entry.payload["alias"] == alias:
                return entry.payload["inner_person"]
        return None

    def active_aliases(self) -> Dict[str, str]:
        """本范围当前有效占用：代号 -> 归属人（含预留与待签批次）。"""
        result: Dict[str, str] = {}
        for entry in self._iter_active_entries():
            result[entry.payload["alias"]] = entry.payload["inner_person"]
        return result

    def batch_aliases(self, batch_id: str) -> Dict[str, List[str]]:
        """某有效批次内每人占用的代号。"""
        usage: Dict[str, set] = {}
        for entry in self._iter_active_entries():
            if entry.payload["batch_id"] != batch_id:
                continue
            usage.setdefault(entry.payload["inner_person"], set()).add(
                entry.payload["alias"]
            )
        return {person: sorted(aliases) for person, aliases in usage.items()}

    # -- 写操作 -----------------------------------------------------------

    def reserve(
        self, batch_id: str, inner_person: str, alias: str, reservation_id: str
    ) -> LedgerEntry:
        """临近开幕时预留用量；预留即占用，同样不许与他人撞代号。"""
        with self._lock:
            self._require_alias_free_for(alias, inner_person)
            self._touch_pending(batch_id)
            return self._append(
                "reserve",
                {
                    "batch_id": batch_id,
                    "reservation_id": reservation_id,
                    "inner_person": inner_person,
                    "alias": alias,
                },
            )

    def allocate(
        self,
        batch_id: str,
        show_id: str,
        version: str,
        inner_person: str,
        alias: str,
        seat_keys: List[Tuple[str, str]],
        locations: List[str],
        fixed: bool = False,
    ) -> LedgerEntry:
        """在待签批次里落一笔实际使用值；同批同人同代号幂等。"""
        with self._lock:
            self._require_alias_free_for(alias, inner_person)
            self._touch_pending(batch_id)
            payload = {
                "batch_id": batch_id,
                "show_id": show_id,
                "version": version,
                "inner_person": inner_person,
                "alias": alias,
                "seat_keys": [list(key) for key in seat_keys],
                "locations": locations,
                "fixed": fixed,
            }
            # 同批同人同代号重复订号：幂等返回既有条，不产生新占用。
            for volume in self._volumes:
                for entry in volume.entries:
                    if (
                        entry.kind == "allocate"
                        and entry.payload["batch_id"] == batch_id
                        and entry.payload["inner_person"] == inner_person
                        and entry.payload["alias"] == alias
                    ):
                        return entry
            return self._append("allocate", payload)

    def sign_batch(self, batch_id: str) -> LedgerEntry:
        """整场签印：封存该批次，此后不可撤回、不可改派。"""
        with self._lock:
            if batch_id not in self._batch_state:
                raise LedgerError(f"批次无任何记录，不能签印：{batch_id}")
            if self._batch_state[batch_id] != "pending":
                raise LedgerError(f"批次不在待签状态：{batch_id}")
            self._batch_state[batch_id] = "signed"
            return self._append("sign", {"batch_id": batch_id})

    def withdraw_pending(self, batch_id: str) -> LedgerEntry:
        """撤回尚可撤回的待签版，释放其占用；已签旧版不得撤回。"""
        with self._lock:
            state = self._batch_state.get(batch_id)
            if state is None:
                raise LedgerError(f"批次无记录，无法撤回：{batch_id}")
            if state == "signed":
                raise LedgerError(f"已签批次封存不可撤回：{batch_id}")
            if state == "withdrawn":
                raise LedgerError(f"批次已撤回：{batch_id}")
            self._batch_state[batch_id] = "withdrawn"
            return self._append("withdraw", {"batch_id": batch_id})

    def _touch_pending(self, batch_id: str) -> None:
        state = self._batch_state.get(batch_id)
        if state == "signed":
            raise LedgerError(f"批次已签印封存，不能再追加：{batch_id}")
        if state == "withdrawn":
            raise LedgerError(f"批次已撤回，不能再追加：{batch_id}")
        self._batch_state.setdefault(batch_id, "pending")

    def _require_alias_free_for(self, alias: str, inner_person: str) -> None:
        owner = self.owner_of_alias(alias)
        if owner is not None and owner != inner_person:
            # 硬约束：不能因代号被实际占用而把两位说者并成一位。
            raise LedgerError(
                f"代号 {alias!r} 在本范围已归属另一说者，禁止并号或改派"
            )

    # -- 分卷封存与链上核验（历史核验留卷） -------------------------------

    def seal_volume(self, reason: str) -> str:
        """换届封存当前卷并开新卷；哈希链跨卷相接，老卷保留可验。"""
        with self._lock:
            volume = self._volumes[-1]
            if volume.sealed:
                raise LedgerError("当前卷已封存")
            prev_hash = (
                volume.entries[-1].entry_hash
                if volume.entries
                else volume.predecessor_seal
            )
            seal = LedgerEntry(
                index=self._next_index,
                volume_id=volume.volume_id,
                kind="seal",
                payload={"reason": reason},
                prev_hash=prev_hash,
                entry_hash=_digest(prev_hash, "seal", {"reason": reason}),
            )
            volume.entries.append(seal)
            volume.sealed = True
            volume.seal_entry = seal
            self._next_index += 1
            new_id = f"V{len(self._volumes) + 1}"
            self._volumes.append(_Volume(new_id, seal.entry_hash))
            return new_id

    def verify_chain(self) -> List[Dict[str, Any]]:
        """重放全部卷的哈希链；任一被篡改即抛错，返回各卷封存信息。"""
        reports: List[Dict[str, Any]] = []
        for volume in self._volumes:
            expected_prev = volume.predecessor_seal
            for entry in volume.entries:
                if entry.prev_hash != expected_prev:
                    raise LedgerError(
                        f"哈希链断裂：卷 {volume.volume_id} 第 {entry.index} 条"
                    )
                if entry.entry_hash != _digest(
                    entry.prev_hash, entry.kind, entry.payload
                ):
                    raise LedgerError(
                        f"记录哈希不符，疑似被改写：卷 {volume.volume_id} "
                        f"第 {entry.index} 条"
                    )
                expected_prev = entry.entry_hash
            reports.append(
                {
                    "scope_id": self.scope_id,
                    "volume_id": volume.volume_id,
                    "entries": len(volume.entries),
                    "sealed": volume.sealed,
                    "head": expected_prev,
                }
            )
        return reports

    # -- 导出（仅柜内审计用，不含真名） -----------------------------------

    def entries_snapshot(self) -> List[Dict[str, Any]]:
        snapshot: List[Dict[str, Any]] = []
        for volume in self._volumes:
            snapshot.extend(entry.to_dict() for entry in volume.entries)
        return snapshot

    @property
    def volume_count(self) -> int:
        return len(self._volumes)
