from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from collab_editor.aliases import (
    AliasService,
    AllocationLedger,
    ExhibitionScope,
    InnerCabinet,
    LedgerError,
    PublicTicket,
    Receipt,
    ReceiptClaim,
)
from collab_editor.aliases.ticket import (
    TicketAuthority,
    UnlinkabilityAuditor,
    verify_ticket,
)


def make_cabinet() -> InnerCabinet:
    cabinet = InnerCabinet()
    cabinet.register_person("p_host", "真名-林", "IC-0001")
    cabinet.register_person("p_second", "真名-陈", "IC-0002")
    cabinet.register_person("p_indie", "真名-周", "IC-0003")
    cabinet.register_seat("甲站", "X", "p_host")
    cabinet.register_seat("乙站", "Y", "p_host")
    cabinet.register_seat("甲站", "Z", "p_second")
    cabinet.register_seat("甲站", "W", "p_indie")
    for seat in (("甲站", "X"), ("乙站", "Y"), ("甲站", "Z"), ("甲站", "W")):
        cabinet.grant_credential(seat[0], seat[1], "spring")
    cabinet.grant_credential("甲站", "X", "autumn")
    cabinet.grant_credential("甲站", "W", "autumn")
    cabinet.name_scope("spring", "春展")
    cabinet.name_scope("autumn", "秋展")
    return cabinet


def make_service(cabinet: InnerCabinet, **spring_kw) -> AliasService:
    service = AliasService(cabinet)
    spring = ExhibitionScope(
        scope_id="spring",
        label="春展",
        reserved_per_speaker=1,
        fixed_aliases={"p_host": "M"},
        batch_cap=1,
        **spring_kw,
    )
    autumn = ExhibitionScope(
        scope_id="autumn", label="秋展", reserved_per_speaker=2, batch_cap=8
    )
    service.register_scope(spring, "spring-secret")
    service.register_scope(autumn, "autumn-secret")
    return service


def v1_receipt() -> Receipt:
    receipt = Receipt(show_id="show-1")
    receipt.add(ReceiptClaim("甲站", "X", "A1#p1", "v1"))
    receipt.add(ReceiptClaim("乙站", "Y", "A1#p2", "v1"))
    return receipt


class AliasServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cabinet = make_cabinet()
        self.service = make_service(self.cabinet)
        self.receipt = v1_receipt()

    # -- 题面主路径 -------------------------------------------------------

    def test_v1_two_seats_same_person_fixed_alias_signs(self) -> None:
        result = self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="B1"
        )
        self.assertTrue(result.accepted, result.rejections)
        self.assertEqual(result.alias_by_person, {"p_host": "M"})
        self.assertEqual(result.usage_by_person["p_host"], 1)
        self.assertEqual(len(result.tickets), 1)
        self.assertEqual(result.tickets[0].alias, "M")
        self.assertEqual(result.tickets[0].locations, ["A1#p1", "A1#p2"])

    def test_ticket_carries_no_real_name_or_composite_id(self) -> None:
        result = self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="B1"
        )
        blob = json.dumps(result.ticket_dicts(), ensure_ascii=False)
        self.assertNotIn("真名-林", blob)
        self.assertNotIn("IC-0001", blob)
        # 票体字段白名单：没有 inner_person / seat 内部归属等字段。
        body = result.tickets[0].to_dict()
        self.assertEqual(
            set(body),
            {
                "schema", "scope_id", "exhibition_label", "alias",
                "locations", "ticket_id", "mac",
            },
        )

    def test_ticket_verifies_with_scope_key_only(self) -> None:
        result = self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="B1"
        )
        spring_auth = self.service.authority("spring")
        autumn_auth = self.service.authority("autumn")
        self.assertTrue(spring_auth.verify(result.tickets[0]))
        self.assertFalse(autumn_auth.verify(result.tickets[0]))
        self.assertTrue(verify_ticket(result.tickets[0], [spring_auth, autumn_auth]))

    def test_v2_new_host_needs_second_code_batch_cap_rejects(self) -> None:
        self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="B1"
        )
        receipt = Receipt(show_id="show-1")
        receipt.add(ReceiptClaim("甲站", "X", "A1#p1", "v2"))
        receipt.add(ReceiptClaim("甲站", "Z", "A1#p3", "v2"))
        result = self.service.request_signing(
            scope_id="spring", receipt=receipt, version="v2", batch_id="B2"
        )
        self.assertFalse(result.accepted)
        self.assertTrue(any(r["rule"] == "batch-cap" for r in result.rejections))
        self.assertFalse(
            any(r["rule"] == "distinct-speakers-merged" for r in result.rejections)
        )
        # 拒签不落册、不占号。
        self.assertEqual(self.service.ledger("spring").active_aliases(), {"M": "p_host"})

    def test_reassigning_sealed_alias_to_other_speaker_rejected(self) -> None:
        ledger = self.service.ledger("spring")
        ledger.allocate(
            batch_id="BS", show_id="show-1", version="v1", inner_person="p_host",
            alias="M", seat_keys=[("甲站", "X"), ("乙站", "Y")],
            locations=["A1#p1"], fixed=True,
        )
        ledger.sign_batch("BS")
        # 把 M 的固定许可改指独立说者。
        self.service._scopes["spring"].fixed_aliases = {"p_indie": "M"}
        self.receipt.add(ReceiptClaim("甲站", "W", "A1#p9", "v1"))
        result = self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="BR"
        )
        self.assertFalse(result.accepted)
        self.assertTrue(
            any(r["rule"] == "fixed-alias-taken-by-other" for r in result.rejections)
        )

    # -- 跨席对照许可 -----------------------------------------------------

    def test_crosscheck_requires_both_credentials_permit_scope(self) -> None:
        # 秋展只授权甲站 X，乙站 Y 未授权：两席不能在秋展并同一化名。
        receipt = Receipt(show_id="show-1")
        receipt.add(ReceiptClaim("甲站", "X", "A1#p1", "a"))
        receipt.add(ReceiptClaim("乙站", "Y", "A1#p2", "a"))
        result = self.service.request_signing(
            scope_id="autumn", receipt=receipt, version="a", batch_id="AX"
        )
        self.assertFalse(result.accepted)
        self.assertTrue(
            any(r["rule"] == "crosscheck-not-permitted" for r in result.rejections)
        )

    def test_single_seat_in_other_scope_signs_with_independent_alias(self) -> None:
        receipt = Receipt(show_id="show-1")
        receipt.add(ReceiptClaim("甲站", "X", "A1#p1", "a"))
        result = self.service.request_signing(
            scope_id="autumn", receipt=receipt, version="a", batch_id="AS"
        )
        self.assertTrue(result.accepted, result.rejections)
        self.assertNotEqual(result.tickets[0].alias, "M")

    def test_unknown_seat_claim_rejected(self) -> None:
        receipt = Receipt(show_id="show-1")
        receipt.add(ReceiptClaim("丙站", "Q", "A2#p1", "a"))
        result = self.service.request_signing(
            scope_id="spring", receipt=receipt, version="a", batch_id="BQ"
        )
        self.assertFalse(result.accepted)
        self.assertTrue(any(r["rule"] == "no-inner-owner" for r in result.rejections))

    # -- 跨展不可关联 -----------------------------------------------------

    def test_tickets_across_scopes_have_no_linkable_field(self) -> None:
        spring = self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="S1"
        )
        autumn_receipt = Receipt(show_id="show-1")
        autumn_receipt.add(ReceiptClaim("甲站", "X", "A1#p1", "v1"))
        autumn = self.service.request_signing(
            scope_id="autumn", receipt=autumn_receipt, version="v1", batch_id="A1"
        )
        auditor = UnlinkabilityAuditor()
        self.assertEqual(
            auditor.audit({"spring": spring.tickets, "autumn": autumn.tickets}), []
        )
        self.assertNotEqual(spring.tickets[0].ticket_id, autumn.tickets[0].ticket_id)

    def test_catalog_collision_same_alias_string_stays_unlinkable(self) -> None:
        spring = self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="S1"
        )
        # 秋展也占用字符串 M（撞字），两本册子互不影响。
        self.service.ledger("autumn").reserve("BC-r", "p_host", "M", "R1")
        receipt = Receipt(show_id="show-1")
        receipt.add(ReceiptClaim("甲站", "X", "AA#p1", "k"))
        autumn = self.service.request_signing(
            scope_id="autumn", receipt=receipt, version="k", batch_id="BC"
        )
        self.assertTrue(autumn.accepted, autumn.rejections)
        self.assertEqual(self.service.ledger("autumn").owner_of_alias("M"), "p_host")
        self.assertEqual(
            UnlinkabilityAuditor().audit(
                {"spring": spring.tickets, "autumn": autumn.tickets}
            ),
            [],
        )

    # -- 并号禁令、上限、预留、撤回、复算 ---------------------------------

    def test_distinct_speakers_never_share_alias(self) -> None:
        cabinet = make_cabinet()
        service = make_service(cabinet)
        # 放开上限以便两说者同场，验证他们仍各占一号。
        service._scopes["spring"].batch_cap = 8
        service._scopes["spring"].fixed_aliases = {}
        receipt = Receipt(show_id="show-1")
        receipt.add(ReceiptClaim("甲站", "X", "A1#p1", "a"))
        receipt.add(ReceiptClaim("甲站", "Z", "A1#p2", "a"))
        result = service.request_signing(
            scope_id="spring", receipt=receipt, version="a", batch_id="BD"
        )
        self.assertTrue(result.accepted, result.rejections)
        aliases = set(result.alias_by_person.values())
        self.assertEqual(len(aliases), 2)

    def test_per_speaker_cap_blocks_second_code_for_same_person(self) -> None:
        # 春展每人一码：同一说者在两个不同批次各要一个新码，第二批被拒。
        self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="C1"
        )
        # 新位置、同说者，但其已在春展持有 M，应沿用 M 而非触上限。
        receipt = Receipt(show_id="show-2")
        receipt.add(ReceiptClaim("甲站", "X", "A3#p1", "b"))
        ok = self.service.request_signing(
            scope_id="spring", receipt=receipt, version="b", batch_id="C2"
        )
        self.assertTrue(ok.accepted, ok.rejections)
        self.assertEqual(ok.alias_by_person["p_host"], "M")

    def test_pending_batch_can_withdraw_and_free_usage(self) -> None:
        ledger = self.service.ledger("spring")
        self.service.reserve_opening("spring", "BW", "p_indie", "R9")
        self.assertIn("p_indie", ledger.active_aliases().values())
        self.service.withdraw("spring", "BW")
        self.assertTrue(ledger.is_withdrawn("BW"))
        self.assertNotIn("p_indie", ledger.active_aliases().values())
        with self.assertRaises(LedgerError):
            self.service.withdraw("spring", "BW")

    def test_signed_batch_cannot_withdraw(self) -> None:
        self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="BZ"
        )
        with self.assertRaises(LedgerError):
            self.service.withdraw("spring", "BZ")

    def test_recompute_keeps_signed_verdict_and_is_nonmutating(self) -> None:
        signed = self.service.request_signing(
            scope_id="spring", receipt=self.receipt, version="v1", batch_id="BR1"
        )
        before = self.service.ledger("spring").entries_snapshot()
        recomputed = self.service.recompute(
            "spring", self.receipt, "v1", "BR1"
        )
        self.assertTrue(recomputed.accepted)
        self.assertEqual(recomputed.alias_by_person, signed.alias_by_person)
        self.assertEqual(before, self.service.ledger("spring").entries_snapshot())

    # -- 哈希链、分卷、并发 -----------------------------------------------

    def test_hash_chain_detects_tampering(self) -> None:
        ledger = AllocationLedger("spring")
        ledger.reserve("B", "p_host", "M", "R1")
        ledger.sign_batch("B")
        self.assertEqual(len(ledger.verify_chain()), 1)
        # 篡改一条封存记录的载荷。
        ledger._volumes[0].entries[0].payload["alias"] = "TAMPERED"
        with self.assertRaises(LedgerError):
            ledger.verify_chain()

    def test_volume_rotation_preserves_chain_and_old_entries(self) -> None:
        ledger = self.service.ledger("spring")
        ledger.reserve("B1", "p_host", "M", "R1")
        new_volume = self.service.rotate_volume("spring", "换届")
        self.assertEqual(new_volume, "V2")
        ledger.reserve("B2", "p_indie", "spring-A001", "R2")
        reports = ledger.verify_chain()
        self.assertEqual(len(reports), 2)
        self.assertTrue(reports[0]["sealed"])
        self.assertFalse(reports[1]["sealed"])
        # 跨卷链头相接。
        self.assertEqual(
            ledger._volumes[1].predecessor_seal,
            ledger._volumes[0].seal_entry.entry_hash,
        )

    def test_concurrent_same_batch_requests_dedup_to_one_allocation(self) -> None:
        receipt = Receipt(show_id="c")
        receipt.add(ReceiptClaim("甲站", "W", "A9#p1", "c1"))
        results = []
        barrier = threading.Barrier(5)

        def worker() -> None:
            barrier.wait()
            results.append(
                self.service.request_signing(
                    scope_id="autumn", receipt=receipt, version="c1",
                    batch_id="BCONC",
                )
            )

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len({r.batch_id for r in results}), 1)
        self.assertTrue(all(r.accepted for r in results))
        self.assertEqual(
            len(self.service.ledger("autumn").batch_aliases("BCONC")["p_indie"]), 1
        )

    def test_sealed_volume_keeps_old_entries_new_volume_still_writable(self) -> None:
        ledger = AllocationLedger("s")
        ledger.reserve("B0", "p0", "a0", "R0")
        ledger.seal_volume("first")
        # 封存即开新卷：新追加落在 V2，V1 仍封存且其记录可独立验。
        entry = ledger.reserve("B1", "p1", "a1", "R1")
        self.assertEqual(entry.volume_id, "V2")
        reports = ledger.verify_chain()
        self.assertEqual(len(reports), 2)
        self.assertTrue(reports[0]["sealed"])
        self.assertEqual(
            ledger._volumes[1].predecessor_seal,
            ledger._volumes[0].seal_entry.entry_hash,
        )


class TicketAuthorityTests(unittest.TestCase):
    def test_scope_keys_are_isolated_and_deterministic(self) -> None:
        a1 = TicketAuthority("spring", "root-secret")
        a2 = TicketAuthority("spring", "root-secret")
        b = TicketAuthority("autumn", "root-secret")
        ticket = a1.issue("春展", "M", ["A1#p1"])
        self.assertTrue(a2.verify(ticket))
        self.assertFalse(b.verify(ticket))

    def test_auditor_flags_repeated_ticket_id_but_tolerates_alias_collision(self) -> None:
        # 跨展字面撞同一个代号是合法的（范围本地命名空间），不应报警。
        t1 = TicketAuthority("spring", "k").issue("春展", "DUP", ["L1"])
        t2 = TicketAuthority("autumn", "k2").issue("秋展", "DUP", ["L2"])
        self.assertEqual(
            UnlinkabilityAuditor().audit({"g1": [t1], "g2": [t2]}), []
        )
        # 但若两张跨展票复用同一票号，即可被同一字段指认，必须报警。
        cloned = PublicTicket(
            schema=t2.schema,
            scope_id=t2.scope_id,
            exhibition_label=t2.exhibition_label,
            alias=t2.alias,
            locations=t2.locations,
            ticket_id=t1.ticket_id,  # 故意跨展重复
            mac=t2.mac,
        )
        findings = UnlinkabilityAuditor().audit({"g1": [t1], "g2": [cloned]})
        self.assertTrue(any(f["field"] == "ticket_id" for f in findings))

    def test_auditor_flags_internal_marker_in_serialized_ticket(self) -> None:
        # 固定字段结构不允许塞内部键；这里用一个带内柜编号特征的代号字符串，
        # 验证序列化文本的敏感标记扫描（深度防御）会报警。
        bad = TicketAuthority("spring", "k").issue("春展", "IC-0001", ["L"])
        findings = UnlinkabilityAuditor().audit({"g1": [bad]})
        self.assertTrue(any("IC-" in f["field"] for f in findings))
        # 正常票不含任何敏感标记。
        good = TicketAuthority("spring", "k").issue("春展", "M", ["L"])
        self.assertEqual(UnlinkabilityAuditor().audit({"g1": [good]}), [])


if __name__ == "__main__":
    unittest.main()
