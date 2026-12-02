"""题目场景的可执行断言与一键演示。

场景（题面）：馆甲实收版有甲站 X 与乙站 Y；内柜确认两号同一人、两方均准
春展对照；馆甲为该人保留化名 M 且只许占一个代号。随后给定新版本换人、旧稿
改派 M 两个不得签的反例，并用两个展览范围验证对外凭据不能由代号互认。
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, List, Optional

from .cabinet import InnerCabinet
from .ledger import LedgerError
from .models import ExhibitionScope, Receipt, ReceiptClaim
from .service import AliasService
from .ticket import UnlinkabilityAuditor, verify_ticket

# 演示用范围秘密；真实部署应从密钥保管处注入，秘密轮换与历史核验分别留卷。
SPRING_SECRET = "spring-scope-secret"
AUTUMN_SECRET = "autumn-scope-secret"


@dataclass
class Scenario:
    cabinet: InnerCabinet
    service: AliasService
    receipt: Receipt
    fixed_alias_m: str = "M"
    checks: List[str] = field(default_factory=list)


def build_scenario() -> Scenario:
    cabinet = InnerCabinet()
    # 内柜另持真实说者与合成编号的获准对应。
    cabinet.register_person("p_host", "林某（真名，不出柜）", "IC-0001")
    cabinet.register_person("p_second", "陈某（真名，不出柜）", "IC-0002")
    cabinet.register_person("p_indie", "周某（真名，不出柜）", "IC-0003")
    # 两号同一人；新版本另一位主持人；一位独立说者。
    cabinet.register_seat("甲站", "X", "p_host")
    cabinet.register_seat("乙站", "Y", "p_host")
    cabinet.register_seat("甲站", "Z", "p_second")
    cabinet.register_seat("甲站", "W", "p_indie")
    # 两方凭据均准在春展对照。
    cabinet.grant_credential("甲站", "X", "spring")
    cabinet.grant_credential("乙站", "Y", "spring")
    cabinet.grant_credential("甲站", "Z", "spring")
    cabinet.grant_credential("甲站", "W", "spring")
    # 秋展：只许甲站 X、独立说者 W 单席对照（乙站 Y 未授权）。
    cabinet.grant_credential("甲站", "X", "autumn")
    cabinet.grant_credential("甲站", "W", "autumn")
    cabinet.name_scope("spring", "春展")
    cabinet.name_scope("autumn", "秋展")

    service = AliasService(cabinet)
    # 馆甲给该人保留化名 M 且只许占一个代号。
    spring = ExhibitionScope(
        scope_id="spring",
        label="春展",
        reserved_per_speaker=1,
        fixed_aliases={"p_host": "M"},
        # 馆甲本批只许占一个代号：换人后需两个不同代号即超上限。
        batch_cap=1,
    )
    autumn = ExhibitionScope(
        scope_id="autumn",
        label="秋展",
        reserved_per_speaker=2,
        fixed_aliases={},
        batch_cap=8,
    )
    service.register_scope(spring, SPRING_SECRET)
    service.register_scope(autumn, AUTUMN_SECRET)

    # 字幕台凭据：只有场馆真实收下的认领位置进入服务。
    receipt = Receipt(show_id="show-001")
    receipt.add(ReceiptClaim("甲站", "X", "A1#p1", "v1"))
    receipt.add(ReceiptClaim("乙站", "Y", "A1#p2", "v1"))
    # 实收新版本：后一段换成另一位获准主持人。
    receipt.add(ReceiptClaim("甲站", "X", "A1#p1", "v2"))
    receipt.add(ReceiptClaim("甲站", "Z", "A1#p3", "v2"))
    return Scenario(cabinet=cabinet, service=service, receipt=receipt)


def _check(checks: List[str], name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"断言失败：{name} {detail}".rstrip())
    checks.append(f"✓ {name}")


def _expect_ledger_error(fn: Callable[[], Any]) -> bool:
    try:
        fn()
    except LedgerError:
        return True
    return False


def run_demo(root: Optional[Path] = None) -> Scenario:
    scenario = build_scenario()
    service, receipt, cabinet, checks = (
        scenario.service,
        scenario.receipt,
        scenario.cabinet,
        scenario.checks,
    )

    # --- v1：两号同一人、两方均准春展对照、保留 M 且只占一个代号，可签 ---
    v1 = service.request_signing(
        scope_id="spring", receipt=receipt, version="v1", batch_id="B-v1"
    )
    _check(checks, "v1 整场可签", v1.accepted, str(v1.rejections))
    _check(checks, "v1 两席并到同一人同一化名 M", v1.alias_by_person["p_host"] == "M")
    _check(checks, "v1 该人只占一个代号", v1.usage_by_person["p_host"] == 1)
    _check(checks, "v1 仅出一张展票", len(v1.tickets) == 1)
    ticket = v1.tickets[0]
    _check(
        checks,
        "v1 展票仍带合稿后可查的两个位置",
        ticket.locations == ["A1#p1", "A1#p2"],
    )
    _check(checks, "v1 展票可用春展密钥验真",
           verify_ticket(ticket, [service.authority("spring")]))
    public_text = json.dumps(v1.ticket_dicts(), ensure_ascii=False)
    _check(checks, "v1 展票不含真名", cabinet.real_name("p_host") not in public_text)
    _check(checks, "v1 展票不含内柜合成编号", cabinet.composite_id("p_host") not in public_text)
    _check(
        checks,
        "v1 已签批次封存不可撤回",
        _expect_ledger_error(lambda: service.withdraw("spring", "B-v1")),
    )

    # --- v2：后一段换人，须占第二个号，每人一码限制下不得签 ---------------
    v2 = service.request_signing(
        scope_id="spring", receipt=receipt, version="v2", batch_id="B-v2"
    )
    _check(checks, "v2 换人后整场拒签", not v2.accepted)
    _check(
        checks,
        "v2 拒因是本批占用上限：换人须占第二个号",
        any(item["rule"] == "batch-cap" for item in v2.rejections),
        str(v2.rejections),
    )
    _check(
        checks,
        "v2 没有把两位说者并成一位（各需独立代号）",
        not any(item["rule"] == "distinct-speakers-merged" for item in v2.rejections),
    )
    _check(
        checks,
        "v2 拒签未在分配册留下任何占用",
        service.ledger("spring").owner_of_alias(
            service.candidate_alias("spring", 1)
        ) is None,
    )

    # --- 旧稿改派：M 的已有封存许可改给另一位独立说者，不得签 -------------
    alt = build_scenario()
    alt.service.ledger("spring").allocate(
        batch_id="B-sealed",
        show_id=alt.receipt.show_id,
        version="v1",
        inner_person="p_host",
        alias="M",
        seat_keys=[("甲站", "X"), ("乙站", "Y")],
        locations=["A1#p1", "A1#p2"],
        fixed=True,
    )
    alt.service.ledger("spring").sign_batch("B-sealed")
    # 旧稿时点把 M 的许可改指独立说者（其席号 W 也在实收凭据里）。
    alt.service._scopes["spring"].fixed_aliases = {"p_indie": "M"}
    alt.receipt.add(ReceiptClaim("甲站", "W", "A1#p9", "v1"))
    v3 = alt.service.request_signing(
        scope_id="spring", receipt=alt.receipt, version="v1", batch_id="B-reassign"
    )
    _check(checks, "旧稿把 M 改派独立说者整场拒签", not v3.accepted)
    _check(
        checks,
        "拒因是固定化名已被另一说者封存占用",
        any(item["rule"] == "fixed-alias-taken-by-other" for item in v3.rejections),
        str(v3.rejections),
    )

    # --- 两个展览范围：对外凭据不能由代号互相认出 ------------------------
    # 秋展只拿甲站 X 的单席实收凭据（乙站 Y 未获秋展对照许可，不并入）。
    autumn_receipt = Receipt(show_id="show-001")
    autumn_receipt.add(ReceiptClaim("甲站", "X", "A1#p1", "v1"))
    autumn = service.request_signing(
        scope_id="autumn", receipt=autumn_receipt, version="v1", batch_id="A-v1"
    )
    _check(checks, "秋展场景可签", autumn.accepted, str(autumn.rejections))
    tickets_by_scope = {"spring": v1.tickets, "autumn": autumn.tickets}
    auditor = UnlinkabilityAuditor()
    _check(
        checks,
        "跨展指认字段审计无发现",
        auditor.audit(tickets_by_scope) == [],
        str(auditor.findings),
    )
    _check(
        checks,
        "两展代号互不相通（春展 M，秋展本地号）",
        v1.tickets[0].alias == "M" and autumn.tickets[0].alias != "M",
    )
    _check(
        checks,
        "两展票号各自随机不重合",
        v1.tickets[0].ticket_id != autumn.tickets[0].ticket_id,
    )
    _check(
        checks,
        "春展密钥不能验秋展票",
        not verify_ticket(autumn.tickets[0], [service.authority("spring")]),
    )

    # --- 现场一：同一批同时申请（并发订号不重号、不并号） ----------------
    _check(checks, "并发同批申请只出一个批次且代号不重",
           _concurrency_check(service))

    # --- 现场二：别馆目录撞字，跨范围重名互不影响 ------------------------
    _check(checks, "别馆目录撞字仍各自独立、无跨展对应",
           _catalog_collision_check(service, v1))

    # --- 现场三：密钥/分配册换届后追查老签验证 --------------------------
    _check(checks, "换届封存开新卷后老签仍可追查验真",
           _rotation_check(service, receipt, v1))

    if root is not None:
        _write_report(root, scenario, v1, v2, v3, autumn, auditor)
    return scenario


def _concurrency_check(service: AliasService) -> bool:
    receipt = Receipt(show_id="show-conc")
    receipt.add(ReceiptClaim("甲站", "W", "A9#p1", "c1"))
    results: List[Any] = []
    errors: List[Exception] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        barrier.wait()
        try:
            results.append(
                service.request_signing(
                    scope_id="autumn", receipt=receipt, version="c1",
                    batch_id="B-conc",
                )
            )
        except Exception as exc:  # pragma: no cover - 仅用于暴露并发缺陷
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        return False
    # 同一批去重：四个线程拿到同一封存批次，代号集合只有一个。
    return (
        len({result.batch_id for result in results}) == 1
        and all(result.accepted for result in results)
        and len(
            {tuple(sorted(result.alias_by_person.items())) for result in results}
        ) == 1
        and len(service.ledger("autumn").batch_aliases("B-conc")["p_indie"]) == 1
    )


def _catalog_collision_check(service: AliasService, spring_v1: Any) -> bool:
    # 在秋展册里也占用字符串 M（别馆在用化名撞字），两本互不相通的册子
    # 各自持有同名代号，但对外票上没有任何字段能把两边对上。
    receipt = Receipt(show_id="show-collision")
    receipt.add(ReceiptClaim("甲站", "X", "AA#p1", "k1"))
    service.ledger("autumn").reserve("B-collision-resv", "p_host", "M", "R-1")
    result = service.request_signing(
        scope_id="autumn", receipt=receipt, version="k1",
        batch_id="B-collision-sign",
    )
    if not result.accepted:
        return False
    spring_owner = service.ledger("spring").owner_of_alias("M")
    autumn_owner = service.ledger("autumn").owner_of_alias("M")
    if spring_owner != "p_host" or autumn_owner != "p_host":
        return False
    # 跨展审计：春展 M 票与秋展 M 票仍无共同指认字段（票号随机、范围不同）。
    auditor = UnlinkabilityAuditor()
    findings = auditor.audit(
        {"spring": spring_v1.tickets, "autumn": result.tickets}
    )
    return findings == []


def _rotation_check(service: AliasService, receipt: Receipt, signed_v1: Any) -> bool:
    before = service.verify_history("spring")
    new_volume = service.rotate_volume("spring", "开幕换届，封存第一卷")
    if new_volume != "V2" or service.ledger("spring").volume_count != 2:
        return False
    # 新卷上继续预留登记，老哈希链仍逐卷可验。
    service.reserve_opening("spring", "B-next-term", "p_indie", "R-2")
    reports = service.verify_history("spring")
    if len(reports) != 2 or not reports[0]["sealed"]:
        return False
    # 老签展票用同一范围密钥仍验真。
    if not verify_ticket(signed_v1.tickets[0], [service.authority("spring")]):
        return False
    # 老批次事后复算结论保持可接受，且不改动封存记录。
    recomputed = service.recompute("spring", receipt, "v1", "B-v1")
    return recomputed.accepted and len(before) >= 1


def _write_report(
    root: Path,
    scenario: Scenario,
    v1: Any,
    v2: Any,
    v3: Any,
    autumn: Any,
    auditor: UnlinkabilityAuditor,
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "spring-tickets.json").write_text(
        json.dumps(v1.ticket_dicts(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "autumn-tickets.json").write_text(
        json.dumps(autumn.ticket_dicts(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "spring-ledger.json").write_text(
        json.dumps(
            scenario.service.ledger("spring").entries_snapshot(),
            ensure_ascii=False, indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    lines = ["# 化名服务教案演示报告", "", "## 断言结果", ""]
    lines.extend(f"- {item}" for item in scenario.checks)
    lines += [
        "",
        "## v2 拒签原因",
        "```json",
        json.dumps(v2.rejections, ensure_ascii=False, indent=2),
        "```",
        "## 旧稿改派 M 拒签原因",
        "```json",
        json.dumps(v3.rejections, ensure_ascii=False, indent=2),
        "```",
        "## 跨展不可关联审计",
        "```json",
        json.dumps(auditor.findings, ensure_ascii=False, indent=2),
        "```",
    ]
    (root / "ALIAS-REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
